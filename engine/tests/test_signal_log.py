"""The signal log (services/signal_log.py, services/signal_score.py, jobs/signals.py): schedule, symbol set, one write
per slot, sessions, backfill labels, judging walls, hold rates, the scorecard on synthetic series and the cash-out basis
switch. Clocks pinned."""
import asyncio
import json
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from optionlens import db
from optionlens.analytics.calendar import NY
from optionlens.jobs import chains, scheduler, signals
from optionlens.models import Bar, IntradayBar
from optionlens.repo import bars as bars_repo
from optionlens.repo import gex_log, market, options, symbols
from optionlens.repo import intraday as intraday_repo
from optionlens.repo import user as user_repo
from optionlens.services import context, gex_heatmap, signal_log, signal_score, symbol_gex
from optionlens.services.errors import BadRequest
from optionlens.sources import cboe

FIX = Path(__file__).resolve().parent / "fixtures"
FETCHED = datetime(2026, 11, 19, 19, 3, tzinfo=timezone.utc)     # 14:03 ET; the stored quote is from 13:08 ET


def ny(*a):
    return datetime(*a, tzinfo=NY)


@pytest.fixture
def chain_db(tmp_path):
    db.close()
    db.connect(tmp_path / "t.duckdb")
    context.invalidate()
    signal_log._used.clear()
    signal_score._hold_cache.clear()
    symbols.upsert_symbols([{"symbol": "AAPL", "name": "Apple", "kind": "stock"},
                            {"symbol": "SPY", "name": "SPDR", "kind": "etf"}])
    snap = cboe.parse_chain(json.loads((FIX / "cboe_chain_AAPL.json").read_text()), "AAPL", fetched_at=FETCHED)
    chains.store_chain(snap, FETCHED)
    options.write_option_eod(date(2026, 11, 18), FETCHED)          # an archive for the backfill / prev-close basis
    market.upsert_rates([(date(2026, 11, 18), 0.0426)])
    yield
    db.close()
    context.invalidate()


@pytest.fixture
def empty_db(tmp_path):
    db.close()
    db.connect(tmp_path / "t.duckdb")
    signal_score._hold_cache.clear()
    yield
    db.close()


def minute_bars(symbol, start, prices):
    rows = [IntradayBar(start + timedelta(minutes=i), p, p + 0.05, p - 0.05, p, 100) for i, p in enumerate(prices)]
    intraday_repo.store(symbol, "1m", rows, [(start, start + timedelta(minutes=len(prices)))], "questrade", False,
                        start, start - timedelta(days=1))


# ----------------------------------------------------------------------------- schedule
def test_slots_run_every_five_minutes_in_every_us_session():
    s = scheduler.us_slots(5, signals.LAG)
    tue = s.times_on(date(2026, 12, 8))           # 23/5: the slot ending 20:00 is the last of the post session; the
    assert len(tue) == 24 * 12 - 12               # 20:00-21:00 pause has none; 21:05 starts Wednesday's overnight
    assert tue[0] == time(0, 0, 20) and time(20, 0, 20) in tue and time(20, 5, 20) not in tue
    assert time(21, 0, 20) not in tue and time(21, 5, 20) in tue
    assert s.times_on(date(2026, 12, 12)) == []                                  # Saturday
    assert s.times_on(date(2026, 12, 13))[0] == time(21, 5, 20)                  # Sunday evening: Monday's overnight
    before = s.times_on(date(2026, 11, 19))                                      # before 23/5: 04:00-20:00
    assert before[0] == time(4, 5, 20) and before[-1] == time(20, 0, 20) and len(before) == 16 * 12
    assert scheduler.next_run_at("signal_log", ny(2026, 12, 8, 10, 2)) == ny(2026, 12, 8, 10, 5, 20)
    assert not scheduler.JOBS["signal_log"].catch_up and scheduler.JOBS["signal_nightly"].catch_up
    assert scheduler.next_run_at("signal_nightly", ny(2026, 12, 8, 12, 0)) == ny(2026, 12, 8, 20, 20)
    assert signal_log.slot_of(ny(2026, 12, 8, 10, 4, 59)) == ny(2026, 12, 8, 10, 0)


# ----------------------------------------------------------------------------- symbol set and GEX use
def test_symbol_set_core_then_recent_gex_use_then_watchlists_with_a_chain_capped(chain_db, monkeypatch):
    now = datetime.now(timezone.utc)
    assert signal_log.symbol_set(now) == ["SPY", "QQQ", "IWM"]
    user_repo.create_watchlist("W", ["MSFT", "AAPL"])            # MSFT: no stored chain
    assert signal_log.symbol_set(now) == ["SPY", "QQQ", "IWM", "AAPL"]
    gex_log.record_view("AAPL", "naive", now - signal_log.GEX_USE_WINDOW - timedelta(hours=1))
    monkeypatch.setattr(options, "served_symbols", lambda: ["AAPL", *(f"S{i:02d}" for i in range(50))])
    for i in range(50):
        gex_log.record_view(f"S{i:02d}", "naive", now - timedelta(minutes=i))
    out = signal_log.symbol_set(now)
    assert len(out) == signal_log.MAX_SYMBOLS and out[:5] == ["SPY", "QQQ", "IWM", "S00", "S01"]


def test_gex_use_is_throttled_and_sets_the_logged_sign_models(chain_db):
    t = datetime(2026, 11, 19, 15, 0, tzinfo=timezone.utc)
    assert signal_log.sign_models() == ("naive",)
    signal_log.note_use("AAPL", "otm_customer", t)
    assert signal_log.sign_models() == ("naive", "otm_customer")
    signal_log.note_use("AAPL", "naive", t + timedelta(minutes=1))
    signal_log.note_use("AAPL", "otm_customer", t + timedelta(minutes=2))     # throttled: not written again
    assert signal_log.sign_models() == ("naive",)
    assert gex_log.viewed_since(t) == ["AAPL"]


# ----------------------------------------------------------------------------- one slot
def test_a_regular_slot_logs_levels_per_sign_model_and_expiry_set_once(chain_db):
    signal_log.note_use("AAPL", "covered_call", FETCHED)
    slot = ny(2026, 11, 19, 13, 10)
    assert signal_log.log_slot("AAPL", slot) == "levels"
    assert signal_log.log_slot("AAPL", slot) == "logged"                         # one write per slot
    rows = gex_log.session_levels("AAPL", "live", slot, slot)
    assert sorted((r["sign_model"], r["filter"]) for r in rows) == sorted(
        (m, f) for m in ("naive", "covered_call") for f in ("near", "week", "all"))
    r = next(r for r in rows if r["sign_model"] == "naive" and r["filter"] == "all")
    assert r["session"] == "regular" and r["origin"] == "live" and r["spot"] == pytest.approx(348.515)
    assert r["bars"] == 0 and r["open"] is None                                  # spot from the stored quote
    assert r["chain_asof"] == FETCHED and r["strike_step"] == 2.5 and 0 < r["atm_iv"] < 1
    # the same figures as the live GEX payload evaluated at that time and spot
    ca = symbol_gex.at_spot(context.load_chain_arrays("AAPL", ensure_fresh=False), r["spot"], slot)
    want = symbol_gex.snapshot(ca, slot, "all", "naive", symbol_gex.gex.Profiles.of(ca), [])
    assert r["flip"] == pytest.approx(want["flip"]) and r["call_wall"] == want["call_wall"]
    assert r["charm_to_close"] == pytest.approx(want["charm_to_close"])
    assert r["oi_age_hours"] == pytest.approx(21 + 10 / 60)                     # OI of the 11-18 close
    assert gex_log.has_basis(date(2026, 11, 19), "AAPL")


def test_sessions_decide_what_is_logged(chain_db):
    assert signal_log.log_slot("AAPL", ny(2026, 11, 21, 10, 0)) == "closed"      # Saturday
    assert signal_log.log_slot("AAPL", ny(2026, 11, 19, 8, 0)) == "no price"     # pre-market, nothing stored
    minute_bars("AAPL", ny(2026, 11, 19, 7, 55), [347.0, 347.2, 347.1, 347.4, 347.3])
    assert signal_log.log_slot("AAPL", ny(2026, 11, 19, 8, 0)) == "spot"         # pre-market: the underlying only
    r = gex_log.slots("AAPL", "live", ny(2026, 11, 19, 7, 0), ny(2026, 11, 19, 9, 0))[0]
    assert (r["session"], r["spot"], r["open"], r["high"], r["low"], r["bars"]) == ("pre", 347.3, 347.0, 347.45,
                                                                                      346.95, 5)
    assert r["chain_asof"] is None and not gex_log.session_levels("AAPL", "live", r["ts"], r["ts"])
    minute_bars("AAPL", ny(2026, 11, 20, 13, 5), [350.0] * 5)                    # next day: the chain is 23 h old
    assert signal_log.log_slot("AAPL", ny(2026, 11, 20, 13, 10)) == "spot"
    assert not gex_log.has_basis(date(2026, 11, 20), "AAPL")


def test_the_job_logs_the_slot_that_just_ended(chain_db, monkeypatch):
    user_repo.create_watchlist("W", ["AAPL"])
    monkeypatch.setattr(signals, "now_ny", lambda: ny(2026, 11, 19, 13, 10, 20))
    assert asyncio.run(signals.log()) == "slot 2026-11-19 13:10: levels 1, no price 3"
    assert asyncio.run(signals.log()) == "slot 2026-11-19 13:10: logged 1, no price 3"


# ----------------------------------------------------------------------------- backfill
def test_backfill_rebuilds_session_closes_from_archives_labelled(chain_db):
    assert signal_log.backfill_symbol("AAPL", date(2026, 11, 19)) == 1
    assert signal_log.backfill_symbol("AAPL", date(2026, 11, 19)) == 0             # once per archive
    (r,) = gex_log.slots("AAPL", "backfill", ny(2026, 11, 18), ny(2026, 11, 19))
    assert (r["ts"], r["session"], r["bars"]) == (ny(2026, 11, 18, 16, 0), "close", 0)
    lv = gex_log.session_levels("AAPL", "backfill", r["ts"], r["ts"])
    assert len(lv) == 3 and all(x["call_wall_status"] is None and x["put_wall_status"] is None for x in lv)
    assert next(x for x in lv if x["filter"] == "all")["call_wall"] is not None
    assert signal_log.backfill_symbol("AAPL", date(2026, 11, 18) + timedelta(days=400)) == 0   # past retention


# ----------------------------------------------------------------------------- judging walls
def write(symbol, ts, origin, spot, call=None, put=None, ohlc=None, strength=0.2, step=1.0, flip=None, charm=0.0,
          iv=0.2, vanna=(1.0, -1.0), sign_model="naive", filter_="all"):
    o, h, lo, c = ohlc or (None,) * 4
    slot = {"symbol": symbol, "ts": ts, "origin": origin, "session": "regular" if origin == "live" else "close",
            "spot": spot, "open": o, "high": h, "low": lo, "close": c, "bars": 5 if ohlc else 0,
            "chain_asof": ts, "oi_age_hours": 20.0, "strike_step": step, "atm_iv": iv, "logged_at": ts}
    lv = {"sign_model": sign_model, "filter": filter_, "total_net_gex": 1e9, "flip": flip,
          "call_wall": call, "call_wall_gex": 1e8, "call_wall_strength": strength, "call_wall_status": "away",
          "put_wall": put, "put_wall_gex": -1e8, "put_wall_strength": strength, "put_wall_status": "away",
          "vanna_total": 0.0, "charm_per_hour": 0.0, "charm_to_close": charm, "vanna_down5": vanna[0],
          "vanna_up5": vanna[1]}
    gex_log.write_slot(slot, [lv])


def test_live_walls_are_judged_on_the_logged_slots_after_the_close(empty_db):
    d = date(2026, 11, 17)
    write("XYZ", ny(2026, 11, 17, 10, 0), "live", 99.0, call=100, put=97, ohlc=(99, 99.1, 98.9, 99.0))
    write("XYZ", ny(2026, 11, 17, 10, 5), "live", 99.6, call=101, put=97, ohlc=(99, 99.95, 99, 99.6))  # tests 100
    write("XYZ", ny(2026, 11, 17, 10, 10), "live", 99.5, call=101, put=97, ohlc=(99.6, 99.7, 99.4, 99.5))  # held
    assert signal_log.score(ny(2026, 11, 17, 15, 0)) == 0                       # the session is not over
    assert signal_log.score(ny(2026, 11, 17, 16, 0)) == 1
    assert signal_log.score(ny(2026, 11, 17, 16, 5)) == 0                       # judged once
    ev = gex_log.query("SELECT * FROM gex_wall_events WHERE NOT control ORDER BY side, strike")
    got = {(e["side"], e["strike"]): (e["outcome"], e["resolution"], e["day"]) for e in ev}
    # 100 was logged at 10:00 and tested by the 10:05 slot's bar: judged even though 10:05 re-chose 101
    assert got == {("call", 100.0): ("held", "5m", d), ("call", 101.0): ("untested", "5m", d),
                   ("put", 97.0): ("untested", "5m", d)}


def test_backfilled_walls_are_judged_on_the_next_sessions_finest_bars(empty_db):
    write("XYZ", ny(2026, 11, 17, 16, 0), "backfill", 100.0, call=105, put=95)
    bars_repo.upsert_bars([Bar("XYZ", date(2026, 11, 18), 101, 105.0, 99, 104.0, 1000)])
    assert signal_log.score(ny(2026, 11, 18, 15, 0)) == 0                        # next session not over
    assert signal_log.score(ny(2026, 11, 18, 20, 0)) == 1
    ev = {(e["side"], e["strike"]): e for e in gex_log.query("SELECT * FROM gex_wall_events WHERE NOT control")}
    assert ev[("call", 105.0)]["outcome"] == "held" and ev[("call", 105.0)]["resolution"] == "1d"
    assert ev[("put", 95.0)]["outcome"] == "untested"
    # 5-minute bars of the next session win over the daily bar
    write("XYZ", ny(2026, 11, 18, 16, 0), "backfill", 104.0, call=105, put=95)
    w = ny(2026, 11, 19, 9, 30)
    five = [IntradayBar(w + timedelta(minutes=5 * i), 104, 104.2, 103.9, 104.1, 10) for i in range(78)]
    five[40] = IntradayBar(five[40].ts, 104.5, 105.4, 104.4, 105.3, 10)          # closes 0.29% above: broken
    intraday_repo.store("XYZ", "5m", five, [(w, w + timedelta(hours=7))], "questrade", False, w, w - timedelta(days=1))
    assert signal_log.score(ny(2026, 11, 19, 17, 0)) == 1
    e = gex_log.query("SELECT * FROM gex_wall_events WHERE day = DATE '2026-11-18' AND side = 'call' AND NOT control")
    assert (e[0]["outcome"], e[0]["resolution"]) == ("broken", "5m")


def events(symbol, n, held, bucket_strength=0.2, control=False, day=date(2026, 11, 17)):
    t = ny(2026, 11, 17, 10, 0)
    rows = [{"sign_model": "naive", "filter": "all", "side": "call", "strike": 100.0 + i, "control": control,
             "strength": bucket_strength, "strength_bucket": "strong" if bucket_strength >= 0.15 else "weak",
             "registered_at": t, "tested_at": t, "outcome": "held" if i < held else "broken", "resolution": "5m"}
            for i in range(n)]
    return rows


def test_hold_rate_needs_min_n_and_falls_back_to_the_pooled_rate(empty_db):
    assert signal_score.hold_rate("AAA", None, "naive", "all") is None
    assert signal_score.hold_rate("AAA", "strong", "naive", "all") == {
        "rate": None, "n": 0, "min_n": 20, "strength_bucket": "strong", "scope": "pooled"}
    gex_log.write_events("AAA", date(2026, 11, 17), "live", events("AAA", 25, 20), ny(2026, 11, 17, 17))
    assert signal_score.hold_rate("AAA", "strong", "naive", "all") == {
        "rate": 0.8, "n": 25, "min_n": 20, "strength_bucket": "strong", "scope": "symbol"}
    gex_log.write_events("BBB", date(2026, 11, 17), "live", events("BBB", 5, 1), ny(2026, 11, 17, 17))
    hr = signal_score.hold_rate("BBB", "strong", "naive", "all")                 # 5 own tests: pooled 21 / 30
    assert hr["scope"] == "pooled" and hr["n"] == 30 and hr["rate"] == pytest.approx(0.7)
    assert signal_score.hold_rate("BBB", "strong", "otm_customer", "all")["rate"] is None
    assert symbol_gex.hold_filter("30d") == "all" and symbol_gex.hold_filter("near") == "near"


# ----------------------------------------------------------------------------- scorecard
def synthetic_sessions(symbol, days, flip=100.0, flow_sign=1.0):
    """Regular sessions 13:00-16:00 every 5 minutes: spot alternates around the flip with 0.2% moves below it and
    0.1% above; from 14:30 it drifts the way the charm flow (sign flow_sign) points."""
    rng = np.random.default_rng(1)
    for d in days:
        p = 99.5
        t = ny(d.year, d.month, d.day, 13, 0)
        while t <= ny(d.year, d.month, d.day, 16, 0):
            write(symbol, t, "live", p, call=101, put=98, flip=flip, charm=flow_sign * 1e6, iv=0.2)
            below = p < flip
            step = (0.002 if below else 0.001) * rng.choice([-1, 1])
            if t.time() >= time(14, 30):
                step = abs(step) * flow_sign
            p = float(np.clip(p * (1 + step), 99.0, 101.0)) if t.time() < time(14, 30) else p * (1 + step)
            t += timedelta(minutes=5)


def test_scorecard_on_synthetic_series_has_the_known_answers(empty_db):
    days = [date(2026, 11, 2) + timedelta(days=i) for i in range(30)]
    days = [d for d in days if d.weekday() < 5 and d != date(2026, 11, 27) and d != date(2026, 11, 26)][:12]
    synthetic_sessions("AAA", days, flow_sign=1.0)
    synthetic_sessions("BBB", days, flow_sign=-1.0)
    gex_log.write_events("AAA", date(2026, 11, 17), "live", events("AAA", 40, 32) + events("AAA", 40, 16, control=True),
                         ny(2026, 11, 30, 17))
    sc = signal_score.scorecard()
    assert sc["available"] and sc["snapshots"]["backfill"] == 0 and sc["period"]["from"] == days[0]
    by = {(s["signal"], s["symbol"], s["strength_bucket"], s["resolution"]): s for s in sc["signals"]}
    w = by[("wall_hold", None, "strong", "5m")]
    assert (w["value"], w["baseline"], w["n"], w["verdict"]) == (0.8, 0.4, 40, "useful") and w["hit_rate"] == 0.8
    assert by[("wall_hold", None, "weak", "mixed")]["verdict"] == "insufficient data"
    f = by[("flip_regime", None, None, "5m")]
    assert f["metric"] == "vol_ratio" and f["value"] > 1.3 and f["ci"][0] > 1 and f["verdict"] == "useful"
    assert f["horizon_minutes"] == 5 and f["avg_move"] > 0
    c = by[("charm_drift", None, None, "5m")]
    assert (c["value"], c["n"], c["verdict"]) == (1.0, 24, "useful") and "ρ" in c["note"]
    assert by[("charm_drift", "AAA", None, "5m")]["verdict"] == "insufficient data"   # 12 sessions
    v = by[("vanna_iv", None, None, "5m")]
    assert v["n"] == 0 and v["verdict"] == "insufficient data"                # the ATM IV never moved
    assert signal_score.scorecard("near")["available"] is False


# ----------------------------------------------------------------------------- cash-out basis
def test_cashout_basis_switches_to_the_sessions_first_logged_chain(chain_db, monkeypatch):
    monkeypatch.setattr(symbol_gex, "now_ny", lambda: ny(2026, 11, 19, 15, 0))
    monkeypatch.setattr(symbol_gex, "require_chain", lambda s: context.load_chain_arrays(s, ensure_fresh=False))
    before = symbol_gex.cashout("AAPL", n=5)                     # (the stored chain: no on-demand refresh)
    assert before["basis"] == {"kind": "prev_close", "date": date(2026, 11, 18), "at": None}
    assert signal_log.log_slot("AAPL", ny(2026, 11, 19, 13, 10)) == "levels"
    after = symbol_gex.cashout("AAPL", n=5)
    assert after["basis"] == {"kind": "session_snapshot", "date": date(2026, 11, 19), "at": FETCHED}
    assert all(i["profit_pct"] in (None, pytest.approx(0.0, abs=1e-12)) for i in after["items"])   # same chain


# ----------------------------------------------------------------------------- schema and retention
def test_migration_adds_the_signal_tables_to_an_existing_database(tmp_path):
    import duckdb
    p = tmp_path / "old.duckdb"
    con = duckdb.connect(str(p))                         # the schema before the signal log, with data
    con.execute(db.SCHEMA.read_text().split("-- Signal log")[0])
    con.execute("INSERT INTO symbols (symbol, name, kind) VALUES ('AAPL', 'Apple', 'stock')")
    assert not con.execute("SELECT count(*) FROM information_schema.tables WHERE table_name = 'gex_slots'").fetchone()[0]
    con.close()
    db.close()
    db.connect(p)
    tables = {r[0] for r in db.cursor().execute("SELECT table_name FROM information_schema.tables").fetchall()}
    assert {"gex_slots", "gex_levels", "gex_wall_events", "gex_scored", "gex_views", "gex_basis"} <= tables
    assert db.cursor().execute("SELECT name FROM symbols").fetchall() == [("Apple",)]
    db.close()
    db.connect(p)                                                                 # idempotent
    db.close()


def test_retention_prunes_the_log(empty_db):
    write("XYZ", ny(2025, 11, 1, 10, 0), "live", 99.0, call=100)
    write("XYZ", ny(2026, 11, 17, 10, 0), "live", 99.0, call=100)
    gex_log.write_basis(date(2026, 11, 1), "XYZ", {"X": 1.0}, ny(2026, 11, 1, 10))
    n = gex_log.prune(ny(2025, 12, 9), date(2026, 12, 2), ny(2026, 11, 9), ny(2026, 9, 10))
    assert n == 3 and len(gex_log.levels("XYZ", "naive", "all")) == 1


def test_scorecard_daily_resolution_from_backfilled_closes(empty_db):
    """Backfilled closes: next-session moves, consecutive trading days only (a holiday gap is one step)."""
    from optionlens.analytics.calendar import CALENDARS
    cal = CALENDARS[0]
    d, days = date(2026, 6, 1), []
    while len(days) < 42:
        if cal.is_trading_day(d):
            days.append(d)
        d += timedelta(days=1)
    p = 100.0
    for i, d in enumerate(days):
        below = i % 2 == 0                                   # flip above spot on even days: the next move is 2%
        write("XYZ", ny(d.year, d.month, d.day, 16, 0), "backfill", p, call=p * 1.02, put=p * 0.98,
              flip=p * (1.01 if below else 0.99), iv=0.20 + 0.02 * (i % 2), vanna=(1e6, -1e6))
        p *= 1 + (0.02 if below else 0.01) * (1 if i % 3 else -1)
    sc = signal_score.scorecard()
    assert sc["snapshots"] == {"live": 0, "backfill": 42}
    f = next(s for s in sc["signals"] if s["signal"] == "flip_regime" and s["symbol"] is None)
    assert f["resolution"] == "1d" and f["horizon_minutes"] == 1440 and f["n"] == 41   # 21 below, 20 above
    assert f["value"] == pytest.approx(2.0, rel=0.01) and f["verdict"] == "useful"     # 2% vs 1% (log returns)
    v = next(s for s in sc["signals"] if s["signal"] == "vanna_iv" and s["symbol"] is None)
    assert v["resolution"] == "1d" and v["n"] == 40                     # every step moved the ATM IV by 2 points


# ----------------------------------------------------------------------------- the gamma heatmap
def test_a_slot_logs_gex_by_strike_that_adds_up_to_its_levels(chain_db):
    slot = ny(2026, 11, 19, 13, 10)
    assert signal_log.log_slot("AAPL", slot) == "levels"
    rows = {f: gex_log.strike_rows("AAPL", f, slot - timedelta(minutes=5), slot) for f in ("near", "week", "all")}
    assert all(len(r) == 1 for r in rows.values())
    r = rows["all"][0]
    lv = gex_log.levels("AAPL", "naive", "all")[0]
    assert r["totals"][0] == pytest.approx(lv["total_net_gex"])
    assert r["strikes"] == sorted(r["strikes"]) and min(r["call_gex"] + r["put_gex"]) >= 0
    i = r["strikes"].index(lv["call_wall"])
    assert r["call_gex"][i] == pytest.approx(lv["call_wall_gex"], rel=1e-5)
    j = r["strikes"].index(lv["put_wall"])
    assert -r["put_gex"][j] == pytest.approx(lv["put_wall_gex"], rel=1e-5)
    assert all(abs(f) <= g + 1 for f, g in zip(r["call_flow"], r["call_gex"])) and r["totals"][3] != r["totals"][0]     # measured flow re-signs


def test_gex_by_strike_without_measured_flow_has_no_flow_total(chain_db):
    at = ny(2026, 11, 19, 13, 10)
    ca = symbol_gex.at_spot(context.load_chain_arrays("AAPL", ensure_fresh=False), 348.0, at)
    none = np.full(len(ca), np.nan)
    s = gex_heatmap.strike_gex(replace(ca, flow_buy=none, flow_sell=none), at, "all")
    assert s["totals"][3] is None and s["totals"][0] is not None
    assert np.array_equal(s["call_flow"], s["call_gex"]) and np.array_equal(s["put_flow"], -s["put_gex"])       # naive


def test_heatmap_uses_logged_columns_rebuilds_priced_ones_and_leaves_the_rest_empty(chain_db, monkeypatch):
    day = date(2026, 11, 19)
    monkeypatch.setattr(symbol_gex, "now_ny", lambda: ny(2026, 11, 19, 13, 32))
    monkeypatch.setattr(gex_heatmap, "require_chain", lambda s: context.load_chain_arrays(s, ensure_fresh=False))
    signal_log.log_slot("AAPL", ny(2026, 11, 19, 13, 10))
    minute_bars("AAPL", ny(2026, 11, 19, 13, 10), [348.0 + 0.1 * i for i in range(10)])          # 13:15 and 13:20
    h = gex_heatmap.heatmap("AAPL", None, "week", "naive", "2")
    assert h["day"] == day and h["days"] == [day, date(2026, 11, 18)] and h["reason"] is None
    by = {c["at"].strftime("%H:%M"): (c, n) for c, n in zip(h["columns"], h["net_gex"])}
    assert list(by)[0] == "09:35" and list(by)[-1] == "13:30" and len(by) == 48
    assert {k: c["source"] for k, (c, _) in by.items() if c["source"]} == {
        "13:10": "logged", "13:15": "rebuilt", "13:20": "rebuilt"}
    assert by["13:15"][0]["spot"] == pytest.approx(348.4) and by["13:20"][0]["spot"] == pytest.approx(348.9)
    assert by["13:25"][0]["spot"] is None and set(by["13:25"][1]) == {None}
    # logged and rebuilt come from the same chain here: at the logged price and time they are the same figures
    base = gex_heatmap._day_chain("AAPL", day, context.load_chain_arrays("AAPL", ensure_fresh=False), True)
    c, net = by["13:10"]
    again = gex_heatmap.strike_gex(symbol_gex.at_spot(base, c["spot"], c["at"]), c["at"], "week")
    assert c["total_naive"] == pytest.approx(again["totals"][0], rel=1e-6)
    k = h["strikes"].index(350.0)
    a = list(again["strikes"]).index(350.0)
    assert net[k] == pytest.approx(again["call_gex"][a] - again["put_gex"][a], abs=100, rel=1e-5)
    # another sign model re-signs the logged column too; a single expiry is always rebuilt
    otm = gex_heatmap.heatmap("AAPL", day, "week", "otm_customer")
    assert [x["source"] for x in otm["columns"]].count("logged") == 1 and otm["net_gex"] != h["net_gex"]
    one = gex_heatmap.heatmap("AAPL", day, "2026-11-20", "naive")
    assert [x["source"] for x in one["columns"]].count("rebuilt") == 3


def test_heatmap_day_without_a_chain_or_price_says_why_and_bad_input_is_refused(chain_db, monkeypatch):
    monkeypatch.setattr(symbol_gex, "now_ny", lambda: ny(2026, 11, 19, 13, 32))
    monkeypatch.setattr(gex_heatmap, "require_chain", lambda s: context.load_chain_arrays(s, ensure_fresh=False))
    h = gex_heatmap.heatmap("AAPL", date(2026, 11, 18))
    assert h["strikes"] == [] and h["reason"] == "no price of this session is stored" and len(h["columns"]) == 77
    minute_bars("AAPL", ny(2026, 11, 17, 9, 30), [348.0] * 10)
    assert gex_heatmap.heatmap("AAPL", date(2026, 11, 17))["reason"] == "no option chain of this day is stored"
    for kw in ({"day": date(2026, 11, 20)}, {"day": date(2026, 11, 14)}, {"range_": "9"}, {"expiries": "nope"}):
        with pytest.raises(BadRequest):
            gex_heatmap.heatmap("AAPL", **kw)


def test_heatmap_fetches_bars_only_when_an_older_slot_lacks_a_price(chain_db, monkeypatch):
    asked = []

    async def ensure(sym, interval, want, now):
        asked.append((sym, interval, want))
        return [], None
    monkeypatch.setattr(gex_heatmap.intraday_svc, "ensure", ensure)
    monkeypatch.setattr(symbol_gex, "now_ny", lambda: ny(2026, 11, 19, 9, 58))
    minute_bars("AAPL", ny(2026, 11, 19, 9, 30), [348.0] * 5)
    asyncio.run(gex_heatmap.fill_bars("AAPL", None))           # 09:35 has its price; later slots are too recent to ask
    assert asked == []
    monkeypatch.setattr(symbol_gex, "now_ny", lambda: ny(2026, 11, 19, 10, 5))
    asyncio.run(gex_heatmap.fill_bars("AAPL", None))
    asyncio.run(gex_heatmap.fill_bars("AAPL", date(2026, 11, 2)))
    assert [(s, i) for s, i, _ in asked] == [("AAPL", "1m"), ("AAPL", "5m")]
