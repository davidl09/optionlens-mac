"""US 23/5 review findings (docs/sessions-23x5-audit.md "Review"): each test pins one scenario the first version got
wrong. Times are New York; Monday 2026-12-14 is after the switch, Friday 2026-11-27 and Thursday 2026-12-24 are
early-close days (13:00)."""
from __future__ import annotations

import asyncio
import dataclasses
from datetime import date, datetime, time, timedelta, timezone

import numpy as np
import pytest

from optionlens import db
from optionlens.analytics import intraday, sessions
from optionlens.analytics.calendar import NY, NYSE
from optionlens.jobs import chains
from optionlens.jobs.scheduler import extended_hours
from optionlens.live.hub import LiveHub
from optionlens.live.session import next_live_start, session_at
from optionlens.live.subscriptions import Wanted
from optionlens.models import Bar, ExtendedQuote, Quote
from optionlens.repo import bars as bars_repo
from optionlens.repo import extended as extended_repo
from optionlens.repo import metrics as metrics_repo
from optionlens.repo import quotes as quotes_repo
from optionlens.repo import regular_closes
from optionlens.repo._sql import query as db_query
from optionlens.repo import symbols as symbols_repo
from optionlens.services import ingest, system
from optionlens.services.reports import stocks
from optionlens.services.reports.universe import with_live_bar

from .test_live import Bridge, Clock, FakeDriver

FRI, MON = date(2026, 12, 11), date(2026, 12, 14)


def ny(*a) -> datetime:
    return datetime(*a, tzinfo=NY)


def utc(*a) -> datetime:
    return ny(*a).astimezone(timezone.utc)


def quote(sym: str, ts: datetime, price: float, **kw) -> Quote:
    base = dict(change=None, change_pct=None, open=None, high=None, low=None, prev_close=None, volume=None, bid=None,
                ask=None, iv30=None)
    return Quote(symbol=sym, ts=ts.astimezone(timezone.utc), price=price, **{**base, **kw})


@pytest.fixture
def tmpdb(tmp_path):
    db.close()
    db.connect(tmp_path / "t.duckdb")
    regular_closes.CLOSES.clear()
    symbols_repo.upsert_symbols([{"symbol": s, "kind": "stock"} for s in ("AAPL", "MSFT", "RY.TO")])
    bars_repo.upsert_bars([Bar("AAPL", FRI, 190, 196, 189, 195.0, 1000), Bar("AAPL", MON, 196, 201, 195, 200.0, 1000),
                           Bar("MSFT", FRI, 400, 401, 399, 400.0, 1000)])
    yield
    regular_closes.CLOSES.clear()
    db.close()


# ----------------------------------------------------------------------------- 1. universe live bar
def test_1_universe_reports_never_take_an_overnight_quote_as_the_days_bar():
    b = {"date": np.array([np.datetime64(FRI)]), "open": [400.0], "high": [401.0], "low": [399.0], "close": [400.0],
         "volume": [1000.0]}
    dates, *_, c, _v, live = with_live_bar(b, quote("MSFT", ny(2026, 12, 14, 22, 0), 410.0))
    assert dates == [FRI] and list(c) == [400.0] and live is False
    dates, *_, c, _v, live = with_live_bar(b, quote("MSFT", ny(2026, 12, 14, 15, 0), 405.0))   # regular: as before
    assert dates == [FRI, MON] and c[-1] == 405.0 and live is True


# ----------------------------------------------------------------------------- 2. the overnight change basis (hub)
def hub_at(ts: datetime, closes):
    clock = Clock(ts.timestamp())
    h = LiveHub(lambda: FakeDriver(), Bridge(), None, clock=clock, closes=closes)
    h.subscribe("w", Wanted(frozenset({"AAPL", "MSFT"})))
    return h, clock


def test_2_overnight_change_never_uses_the_sources_previous_close():
    reads: list = []
    closes = regular_closes.RegularCloses(read=lambda day: reads.append(day) or {"AAPL": 200.0})
    h, clock = hub_at(ny(2026, 12, 14, 22, 0), closes)
    # MSFT: no stored Monday close; Questrade's prevDayClosePrice is still Friday's (400): never used
    h.publish("questrade", {"MSFT": {"price": 410.0, "change": 10.0, "change_pct": 0.025, "prev_close": 400.0}}, {})
    p = h._pending_q["MSFT"]
    assert "change" in p and p["change"] is None and p["change_pct"] is None and p["prev_close"] is None
    # the regular-hours last price (Questrade lastTradePriceTrHrs) is the fallback basis
    h.publish("questrade", {"MSFT": {"price": 410.0, "change": 10.0, "regular_price": 405.0}}, {})
    p = h._pending_q["MSFT"]
    assert p["change"] == 5.0 and p["change_pct"] == pytest.approx(5 / 405) and p["prev_close"] == 405.0
    assert "regular_price" not in p
    # a stored close is not cached as missing all night: read again once stale
    closes.load(MON)
    assert closes.lookup(MON, "AAPL", read=False) == 200.0
    closes._read = lambda day: reads.append(day) or {"AAPL": 200.0, "MSFT": 405.5}
    closes._clock = lambda: 1e12                                         # far later: stale
    assert closes.stale(MON) and closes.lookup(MON, "MSFT") == 405.5


def test_2_stored_quotes_are_rebased_where_every_write_passes(tmpdb):
    """quotes_repo.upsert_quotes: the store_chain path (a sweep fill at 22:35 with Friday's prevDayClose) and the
    merge path (IBKR pushes) store the change against the close that just closed."""
    quotes_repo.upsert_quotes([quote("AAPL", ny(2026, 12, 14, 22, 35), 210.0, change=15.0, change_pct=0.077,
                                     prev_close=195.0)], "questrade")
    a = quotes_repo.get_quote("AAPL")
    assert (a.change, a.prev_close) == (10.0, 200.0) and a.change_pct == pytest.approx(0.05)
    ingest.quotes({"source": "ibkr", "delayed": False, "quotes": [
        {"symbol": "MSFT", "price": 410.0, "change": 10.0, "change_pct": 0.025, "prev_close": 400.0,
         "ts": utc(2026, 12, 14, 22, 0)}]}, now=ny(2026, 12, 14, 22, 0))
    m = quotes_repo.get_quote("MSFT")
    assert m.price == 410.0 and (m.change, m.change_pct, m.prev_close) == (None, None, None)   # basis unknown
    quotes_repo.upsert_quotes([quote("AAPL", ny(2026, 12, 14, 15, 0), 205.0, change=10.0, prev_close=195.0)], "x")
    assert quotes_repo.get_quote("AAPL").change == 10.0                  # the regular session: as the source says


def test_10_the_basis_is_read_once_per_basis_date(tmpdb, monkeypatch):
    calls = []
    real = bars_repo.bars_on
    monkeypatch.setattr(bars_repo, "bars_on", lambda day: calls.append(day) or real(day))
    for i in range(5):
        ingest.quotes({"source": "ibkr", "delayed": False, "quotes": [
            {"symbol": "AAPL", "price": 210.0 + i, "ts": utc(2026, 12, 14, 22, i)}]}, now=ny(2026, 12, 14, 22, i))
    assert calls == [MON]


# ----------------------------------------------------------------------------- 3. late EOD
def test_3_a_late_eod_builds_the_bar_from_the_closing_snapshot_not_an_overnight_quote(tmpdb, monkeypatch):
    sym = "XYZ"
    symbols_repo.upsert_symbols([{"symbol": sym, "kind": "stock"}])
    metrics_repo.upsert_metrics(MON, sym, {"close": 50.0, "after_hours": False, "chain_final": True}, "questrade")   # the closing snapshot
    quotes_repo.upsert_quotes([quote(sym, ny(2026, 12, 14, 22, 29), 53.0, open=49.0, high=53.5, low=48.0)], "q")
    monkeypatch.setattr(chains.options_repo, "fetched_since", lambda since, symbols=None: {sym})
    bars = chains.store_quote_bars(MON, None)
    assert [(b.symbol, b.date, b.close) for b in bars] == [(sym, MON, 50.0)]
    assert bars[0].open is None and bars[0].high is None                # the overnight quote's OHLC is not Monday's


# ----------------------------------------------------------------------------- 4. after-hours fills
def test_4_an_after_hours_fill_never_takes_an_overnight_price_as_the_close(tmpdb):
    from optionlens.models import ChainSnapshot
    q = quote("MSFT", ny(2026, 12, 14, 22, 35), 410.0, change=10.0, change_pct=0.025)
    snap = ChainSnapshot(q, [], ny(2026, 12, 14, 22, 35).astimezone(timezone.utc), "questrade", False)
    row = chains.chain_metrics_row(snap, MON, ny(2026, 12, 14, 22, 35), after_hours=True)
    assert row["close"] is None and row["change_pct"] is None            # no Monday bar stored yet
    st = chains.stats_row({"symbol": "MSFT", "price": 410.0, "change_pct": 0.025, "volume": 5},
                          MON, bars_repo.get_bars("MSFT"), after_hours=True)
    assert "close" not in st and "change_pct" not in st


# ----------------------------------------------------------------------------- 5. Canada keeps its data hours
def test_5_canadian_bars_keep_the_04_to_20_window_and_the_live_session_stays_regular():
    tue = date(2026, 12, 15)
    assert intraday.session_windows((ny(2026, 12, 15, 0, 0), ny(2026, 12, 16, 0, 0)), "CA") == [
        (ny(2026, 12, 15, 4, 0), ny(2026, 12, 15, 20, 0))]
    assert intraday.window("1d", ny(2026, 12, 15, 12, 0), True, "CA")[0] == ny(2026, 12, 15, 4, 0)
    assert intraday.in_sessions(ny(2026, 12, 15, 16, 30), "CA") and not intraday.is_regular(ny(2026, 12, 15, 16, 30), "CA")
    assert session_at(ny(2026, 12, 15, 16, 30), "CA") == "closed" and session_at(ny(2026, 12, 15, 8, 0), "CA") == "closed"
    assert next_live_start(ny(2026, 12, 15, 17, 0), "CA") == ny(2026, 12, 16, 9, 30)
    assert sessions.kind_at(ny(2026, 12, 15, 22, 0), "CA") is None and tue


# ----------------------------------------------------------------------------- 6. early closes
@pytest.mark.parametrize("day", [date(2026, 11, 27), date(2026, 12, 24)])
def test_6_after_an_early_close_post_market_ends_at_17(day):
    assert sessions.kind_at(datetime.combine(day, time(16, 59), NY)) == "post"
    assert sessions.kind_at(datetime.combine(day, time(17, 0), NY)) is None
    assert session_at(datetime.combine(day, time(17, 30), NY)) == "closed"
    assert extended_hours(5).times_on(day)[-1] == time(16, 55)
    assert intraday.session_windows((datetime.combine(day, time(12), NY), datetime.combine(day, time(23), NY))) == [
        (datetime.combine(day, time(12), NY), datetime.combine(day, time(17), NY))]


def test_6_no_overnight_session_follows_an_early_close():
    for year in range(2026, 2041):
        for d in sorted(NYSE.early_closes(year)):
            nxt = d + timedelta(days=1)
            assert not NYSE.is_trading_day(nxt), d
            assert sessions.window(nxt, "overnight") is None


# ----------------------------------------------------------------------------- 7. status session
def test_7_status_says_the_session_as_the_pill_does(tmpdb, monkeypatch):
    for ts, s in [(ny(2026, 12, 14, 22, 0), "overnight"), (ny(2026, 12, 14, 5, 0), "extended"),
                  (ny(2026, 12, 14, 10, 0), "regular"), (ny(2026, 12, 14, 20, 30), "closed")]:
        monkeypatch.setattr(system, "now_ny", lambda ts=ts: ts)
        st = system.status()
        assert st["market_session"] == s and st["market_open"] == (s == "regular")


# ----------------------------------------------------------------------------- 8. VWAP boundary for live candles
def test_8_bars_say_where_their_trade_date_ends():
    assert intraday.trade_date_end(ny(2026, 12, 14, 19, 45)) == ny(2026, 12, 14, 20, 0)
    assert intraday.trade_date_end(ny(2026, 12, 14, 21, 0)) == ny(2026, 12, 15, 20, 0)
    assert intraday.trade_date_end(ny(2026, 11, 27, 16, 0)) == ny(2026, 11, 27, 17, 0)


# ----------------------------------------------------------------------------- 9. 1D extended in the overnight session
def test_9_the_1d_extended_view_keeps_the_previous_trade_date_overnight():
    assert intraday.window("1d", ny(2026, 12, 14, 22, 0), True)[0] == ny(2026, 12, 13, 21, 0)   # Monday + Tuesday's night
    assert intraday.window("1d", ny(2026, 12, 15, 3, 0), True)[0] == ny(2026, 12, 13, 21, 0)
    assert intraday.window("1d", ny(2026, 12, 15, 5, 0), True)[0] == ny(2026, 12, 14, 21, 0)    # pre-market: Tuesday
    assert intraday.window("1d", ny(2026, 12, 14, 22, 0), False)[0] == ny(2026, 12, 13, 21, 0)  # regular: Monday
    assert intraday.window("5d", ny(2026, 12, 14, 22, 0), True)[0] == ny(2026, 12, 7, 21, 0)    # Tue 8..Mon 14 + night


# ----------------------------------------------------------------------------- 11. the session of each tick
def test_11_a_tick_is_tagged_with_the_session_at_its_own_time():
    closes = regular_closes.RegularCloses(read=lambda day: {})
    h, clock = hub_at(ny(2026, 12, 14, 9, 29, 59), closes)
    h.reconcile()
    clock.t = ny(2026, 12, 14, 9, 30, 1).timestamp()                    # no reconcile since 09:29:59
    h.publish("questrade", {"AAPL": {"price": 201.0}}, {})
    assert h._pending_q["AAPL"]["session"] == "regular"


# ----------------------------------------------------------------------------- 12. overnight movers
def test_12_an_overnight_mover_needs_an_overnight_trade_time(tmpdb):
    at = utc(2026, 12, 15, 1, 0)
    extended_repo.upsert("overnight", date(2026, 12, 15), [
        ExtendedQuote("AAPL", at, 210.0, 199.0, 5000, None, False, False)], "questrade")   # no lastTradeTime
    assert stocks.questrade_extended("overnight") == {}


# ----------------------------------------------------------------------------- 14. stale last trades overnight
def test_14_a_quote_whose_last_trade_is_from_an_earlier_session_is_no_overnight_tick(tmpdb):
    closes = regular_closes.RegularCloses(read=lambda day: {"AAPL": 200.0})
    h, _ = hub_at(ny(2026, 12, 14, 22, 0), closes)
    h.publish("ibkr", {"AAPL": {"price": 203.0, "bid": 209.0, "last_trade_at": utc(2026, 12, 14, 19, 50)}}, {})
    p = h._pending_q["AAPL"]
    assert "price" not in p and p["bid"] == 209.0 and "last_trade_at" not in p
    quotes_repo.upsert_quotes([quote("AAPL", ny(2026, 12, 14, 21, 30), 208.0)], "ibkr")
    ingest.quotes({"source": "ibkr", "delayed": False, "quotes": [
        {"symbol": "AAPL", "price": 203.0, "ts": utc(2026, 12, 14, 22, 0),
         "last_trade_at": utc(2026, 12, 14, 19, 50)}]}, now=ny(2026, 12, 14, 22, 0))
    assert quotes_repo.get_quote("AAPL").price == 208.0                 # the frozen post-market print is not taken


# ----------------------------------------------------------------------------- A. late archive's underlying
def test_A_a_late_eod_archive_never_takes_an_overnight_underlying(tmpdb):
    """A chain pushed at 16:30 (after the closing data, not a closing snapshot: not archived then), archived by an EOD
    that runs at 22:30 while live persistence has stored an overnight quote: the archive's underlying is the session's
    regular close (stored bar, else the observed closing price), never the overnight price; without either, the chain's
    own quote only when it is not a later session's."""
    import json
    from pathlib import Path

    from optionlens.repo import options as options_repo
    from optionlens.sources import cboe
    payload = json.loads((Path(__file__).parent / "fixtures" / "cboe_chain_AAPL.json").read_text())

    def chain(sym):
        s = cboe.parse_chain(payload, "AAPL", fetched_at=utc(2026, 12, 14, 16, 30))
        q = dataclasses.replace(s.quote, symbol=sym, ts=utc(2026, 12, 14, 16, 30))
        return dataclasses.replace(s, quote=q, contracts=tuple(
            dataclasses.replace(c, symbol=sym, osi=sym + c.osi[4:]) for c in s.contracts))
    for sym in ("AAPL", "MSFT", "XYZ"):
        options_repo.replace_option_latest(chain(sym), "ibkr")
    regular_closes.CLOSES.note(MON, "MSFT", 405.0)                       # MSFT: no Monday bar, its closing price seen
    quotes_repo.upsert_quotes([quote(s, ny(2026, 12, 14, 22, 29), 999.0) for s in ("AAPL", "MSFT", "XYZ")], "q")
    assert chains.archive_unarchived(MON) > 0
    und = {r["symbol"]: r["u"] for r in db_query("SELECT symbol, any_value(underlying) AS u FROM option_eod "
                                                 "WHERE date = ? GROUP BY symbol", [MON])}
    assert und == {"AAPL": 200.0, "MSFT": 405.0, "XYZ": None}             # never the overnight 999


def test_A_a_late_archive_falls_back_to_the_chains_own_quote_of_the_session(tmpdb):
    import json
    from pathlib import Path

    from optionlens.repo import options as options_repo
    from optionlens.sources import cboe
    payload = json.loads((Path(__file__).parent / "fixtures" / "cboe_chain_AAPL.json").read_text())
    s = cboe.parse_chain(payload, "AAPL", fetched_at=utc(2026, 12, 14, 16, 30))
    s = dataclasses.replace(s, quote=dataclasses.replace(s.quote, symbol="ZZZ", ts=utc(2026, 12, 14, 16, 30), price=77.0),
                            contracts=tuple(dataclasses.replace(c, symbol="ZZZ", osi="ZZZ" + c.osi[4:]) for c in s.contracts))
    options_repo.replace_option_latest(s, "ibkr")
    quotes_repo.upsert_quotes([s.quote], "ibkr")                         # the chain's own quote, of Monday
    assert chains.archive_unarchived(MON) > 0
    assert {r["u"] for r in db_query("SELECT DISTINCT underlying AS u FROM option_eod WHERE symbol = 'ZZZ'", [])} == {77.0}


# ============================================================================= second review
def test_R2_1_a_stale_overnight_tick_still_moves_the_change_onto_the_overnight_basis():
    """Ported from the reviewer's scratch test: Monday 19:50 post-market patch +8 vs Friday 195; at 22:00 the next
    quote carries the same 19:50 last trade (stale, no trade fields) — the change must still move to +3 vs Monday's
    200 from the price the hub holds, else the renderer's field-wise merge keeps +8 / 195."""
    closes = regular_closes.RegularCloses(read=lambda d: {"AAPL": 200.0})
    clock = Clock(ny(2026, 12, 14, 19, 50).timestamp())
    h = LiveHub(lambda: FakeDriver(), Bridge(), None, clock=clock, closes=closes)
    h.subscribe("w", Wanted(frozenset({"AAPL"})))
    h.reconcile()
    h.publish("questrade", {"AAPL": {"price": 203.0, "change": 8.0, "change_pct": 0.041, "prev_close": 195.0,
                                     "regular_price": 200.0, "last_trade_at": utc(2026, 12, 14, 19, 50)}}, {})
    post = dict(h._pending_q["AAPL"])
    h._pending_q.clear()
    clock.t = ny(2026, 12, 14, 22, 0).timestamp()
    h.reconcile()
    h.publish("questrade", {"AAPL": {"price": 203.0, "change": 8.0, "change_pct": 0.041, "prev_close": 195.0,
                                     "bid": 203.5, "regular_price": 200.0, "last_trade_at": utc(2026, 12, 14, 19, 50)}}, {})
    p = h._pending_q.get("AAPL", {})
    merged = {**post, **p}
    assert "price" not in p and merged["price"] == 203.0
    assert (merged["change"], merged["prev_close"]) == (3.0, 200.0) and merged["change_pct"] == pytest.approx(0.015)
    assert h._latest_q["AAPL"]["change"] == 3.0


def test_R3_1_a_fresh_hub_keeps_the_change_of_a_stale_overnight_tick():
    """Third review: the engine (re)started Sunday 22:00 and the symbol has not traded overnight. The hub holds no price
    yet, so a stale tick must take its change from the tick's own (last trade) price — not send nulls, which would show
    '—' for every illiquid symbol all night."""
    closes = regular_closes.RegularCloses(read=lambda d: {"AAPL": 195.0})
    clock = Clock(ny(2026, 12, 13, 22, 0).timestamp())
    h = LiveHub(lambda: FakeDriver(), Bridge(), None, clock=clock, closes=closes)
    h.subscribe("w", Wanted(frozenset({"AAPL"})))
    h.reconcile()
    h.publish("questrade", {"AAPL": {"price": 197.0, "change": 2.0, "prev_close": 195.0, "bid": 196.9,
                                     "regular_price": 195.0, "last_trade_at": utc(2026, 12, 11, 19, 50)}}, {})
    p = h._pending_q["AAPL"]
    assert "price" not in p                                                  # the stale trade stays out of the patch
    assert (p["change"], p["prev_close"]) == (2.0, 195.0) and p["change_pct"] == pytest.approx(2.0 / 195.0)


def test_R3_3_a_tick_without_any_price_leaves_the_change_alone():
    """A bid/ask-only overnight tick for a symbol the hub holds no price of: nothing to measure, so the patch carries
    no change fields (the value already on screen stays) rather than nulls that would blank it."""
    closes = regular_closes.RegularCloses(read=lambda d: {"AAPL": 195.0})
    clock = Clock(ny(2026, 12, 13, 22, 0).timestamp())
    h = LiveHub(lambda: FakeDriver(), Bridge(), None, clock=clock, closes=closes)
    h.subscribe("w", Wanted(frozenset({"AAPL"})))
    h.reconcile()
    h.publish("questrade", {"AAPL": {"bid": 196.9, "ask": 197.1}}, {})
    p = h._pending_q["AAPL"]
    assert p["bid"] == 196.9 and not {"change", "change_pct", "prev_close"} & set(p)


def test_R3_2_a_fill_prefers_the_sessions_regular_close_over_its_own_post_market_price(tmpdb, monkeypatch):
    """A fill taken after the close but still in the session's bar window (post-market / weekend) has a post-market
    lastTradePrice; the session's noted regular close wins, the fill's own volume is kept."""
    monkeypatch.setattr(chains, "bar_session", lambda sym, at: date(2026, 12, 11))
    monkeypatch.setattr(chains.CLOSES, "lookup", lambda day, sym, read=True: 195.0)
    bars = {"date": np.array(["2026-12-10"], dtype="datetime64[D]"), "close": np.array([190.0])}
    out = chains.fill_values("AAPL", date(2026, 12, 11), ny(2026, 12, 11, 18, 30), 197.0, 0.0368, 5e6, bars)
    assert out["close"] == 195.0 and out["change_pct"] == pytest.approx(195.0 / 190.0 - 1) and out["volume"] == 5e6
    monkeypatch.setattr(chains.CLOSES, "lookup", lambda day, sym, read=True: None)   # no regular close known: own price
    assert chains.fill_values("AAPL", date(2026, 12, 11), ny(2026, 12, 11, 18, 30), 197.0, 0.0368, 5e6, bars) == {
        "close": 197.0, "change_pct": 0.0368, "volume": 5e6}


def test_R2_3_eod_bar_close_prefers_the_closing_price_over_an_intraday_metrics_row(tmpdb, monkeypatch):
    sym = "XYZ"
    symbols_repo.upsert_symbols([{"symbol": sym, "kind": "stock"}])
    monkeypatch.setattr(chains.options_repo, "fetched_since", lambda since, symbols=None: {sym})
    metrics_repo.upsert_metrics(MON, sym, {"close": 150.0, "after_hours": False, "chain_final": False}, "questrade")
    quotes_repo.upsert_quotes([quote(sym, ny(2026, 12, 14, 16, 30), 152.0)], "ibkr")       # a later IBKR push
    assert [b.close for b in chains.store_quote_bars(MON, None)] == [152.0]                  # not the 15:45 sweep's 150
    metrics_repo.upsert_metrics(MON, sym, {"close": 149.0, "after_hours": False, "chain_final": True}, "questrade")
    assert [b.close for b in chains.store_quote_bars(MON, None)] == [149.0]                  # the closing snapshot
    regular_closes.CLOSES.note(MON, sym, 151.0)
    assert [b.close for b in chains.store_quote_bars(MON, None)] == [151.0]                  # the noted closing price


def test_R2_4_a_final_push_after_the_eod_deadline_is_rejected():
    from optionlens.services.errors import BadRequest
    assert ingest._check_final(MON, ny(2026, 12, 14, 19, 59), NYSE) == MON
    with pytest.raises(BadRequest):
        ingest._check_final(MON, ny(2026, 12, 14, 20, 0), NYSE)


def test_R2_6_a_fill_without_a_bar_takes_the_regular_hours_price_never_an_overnight_one(tmpdb):
    from optionlens.models import ChainSnapshot

    def row(ts, price):
        q = quote("NEW", ts, price, change_pct=0.01, volume=7)                  # no stored bars
        return chains.chain_metrics_row(ChainSnapshot(q, [], ts.astimezone(timezone.utc), "ibkr", False), FRI, ts, True)
    sat = row(ny(2026, 12, 12, 12, 0), 401.0)               # weekend fill: the quote is still Friday's
    assert (sat["close"], sat["change_pct"], sat["volume"]) == (401.0, 0.01, 7)
    mon = chains.chain_metrics_row(ChainSnapshot(quote("MSFT", ny(2026, 12, 14, 22, 35), 410.0, volume=5), [],
                                                 utc(2026, 12, 14, 22, 35), "ibkr", False), MON, ny(2026, 12, 14, 22, 35), True)
    assert mon["close"] is None and mon["volume"] is None   # an overnight price: nothing
    regular_closes.CLOSES.note(MON, "MSFT", 405.0)
    mon = chains.chain_metrics_row(ChainSnapshot(quote("MSFT", ny(2026, 12, 14, 22, 35), 410.0, volume=5), [],
                                                 utc(2026, 12, 14, 22, 35), "ibkr", False), MON, ny(2026, 12, 14, 22, 35), True)
    assert mon["close"] == 405.0 and mon["change_pct"] == pytest.approx(405 / 400 - 1) and mon["volume"] is None
    st = chains.stats_row({"symbol": "NEW", "price": 401.0, "change_pct": 0.01, "volume": 9}, FRI,
                          bars_repo.get_bars("NEW"), after_hours=True, taken_at=ny(2026, 12, 12, 12, 0))
    assert (st["close"], st["volume"]) == (401.0, 9)        # weekend stats fill for Friday: kept
    st = chains.stats_row({"symbol": "MSFT", "price": 410.0, "change_pct": 0.02, "volume": 9}, MON,
                          bars_repo.get_bars("MSFT"), after_hours=True, taken_at=ny(2026, 12, 14, 22, 35))
    assert st["close"] == 405.0 and "volume" not in st      # overnight: the noted close, no volume
