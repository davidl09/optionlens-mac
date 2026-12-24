"""Per-symbol endpoints: values against the seeded fixtures, error mapping and on-demand paths."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest

from optionlens.services import context as ctx

S = "/api/symbol/AAPL"


def get(client, url, status=200):
    r = client.get(url)
    assert r.status_code == status, r.text
    return r.json()


def test_summary_values(client):
    s = get(client, f"{S}/summary")
    assert s["symbol"] == "AAPL" and s["quote"]["price"] == pytest.approx(349.145, abs=5)
    assert 0.15 < s["iv30"] < 0.5 and 0.05 < s["hv20"] < 1 and s["iv_hv_ratio"] == pytest.approx(s["iv30"] / s["hv20"])
    assert s["iv_rank"] is None and s["iv_history_days"] == 1        # honest: < 20 stored days
    assert s["avg_option_volume_20d"] is None                        # no 20d option history yet
    assert s["next_earnings"]["date"] == "2027-01-28" and s["next_earnings"]["implied_move_pct"] > 0
    assert s["beta_1y"] == pytest.approx(1.0) and s["corr_spy_1y"] == pytest.approx(1.0)  # SPY seeded as 1.9×AAPL
    assert len(s["price_1y"]) == 252 and len(s["ideas"]) <= 3
    assert s["support"] == sorted(s["support"], reverse=True) and all(x < s["quote"]["price"] for x in s["support"])


def test_index_prefix_and_case_are_normalized(client, fixture_session):
    assert get(client, "/api/symbol/aapl/bars?range=1m")[-1]["date"] == "2026-11-19"   # live bar from the quote
    assert get(client, "/api/symbol/%5EAAPL/summary")["symbol"] == "AAPL"


def test_chain_and_expiry_validation(client):
    c = get(client, f"{S}/chain")
    assert c["expiry"] == "2026-11-20" and c["strikes"] == sorted(c["strikes"])
    assert [r["strike"] for r in c["calls"]] == sorted(r["strike"] for r in c["calls"])
    assert all(r["itm"] == (r["strike"] < c["underlying"]["price"]) for r in c["calls"])
    assert c["expiries"][0]["expiry"] == "2026-11-20"
    c2 = get(client, f"{S}/chain?expiry=2026-12-18")
    assert {r["expiry"] for r in c2["calls"] + c2["puts"]} == {"2026-12-18"}
    assert "not a listed expiry" in get(client, f"{S}/chain?expiry=2020-01-17", 422)["detail"]
    assert get(client, f"{S}/chain?expiry=garbage", 422)["detail"]


def test_activity_and_open_interest(client):
    a = get(client, f"{S}/activity?expiry=all")
    assert a["expiry"] is None
    assert sum(r["call_volume"] for r in a["by_strike"]) == a["totals"]["call_volume"]
    assert a["moneyness"]["call_otm"] + a["moneyness"]["call_atm"] + a["moneyness"]["call_itm"] == a["totals"]["call_volume"]
    assert len(a["top_contracts"]) == 20 and a["history"][-1]["call_volume"] == a["totals"]["call_volume"]
    oi = get(client, f"{S}/open-interest")
    assert oi["prior_date"] == "2026-11-18" and oi["expiry"] == "2026-11-20"
    assert all(r["call_oi_change"] == 0 for r in oi["by_strike"])      # prior EOD = same snapshot
    assert len(oi["max_pain"]) == len(oi["expiries"])


def test_contract_history(client):
    c = get(client, f"{S}/contract/AAPL261218C00350000")
    assert c["strike"] == 350 and c["right"] == "C" and c["expiry"] == "2026-12-18"
    assert c["latest"]["osi"] == "AAPL261218C00350000" and c["history"][0]["date"] == "2026-11-18"
    get(client, f"{S}/contract/AAPL261218C00351000", 404)
    get(client, f"{S}/contract/NOTANOSI", 422)


def test_volatility_skew_moves(client, monkeypatch):
    # term_1w looks 7 days back from today; pinned to the fixture day, no stored EOD chain is that old.
    monkeypatch.setattr(ctx, "today", lambda: date(2026, 11, 19))
    v = get(client, f"{S}/volatility")
    cm = {r["tenor"]: r for r in v["constant_maturity"]}
    assert cm[30]["iv"] == pytest.approx(v["iv30"]) and cm[30]["chg_1d"] is None
    assert [h["window"] for h in v["hv"]] == [10, 20, 30, 60, 90, 252] and v["term_1w"] is None
    assert len(v["history"]) > 2000 and v["history"][-1]["iv30"] == pytest.approx(v["iv30"])
    sk = get(client, f"{S}/skew")
    assert sk["dte"] == 29 and [p["delta"] for p in sk["by_delta"]][:2] == [-0.05, -0.1]
    assert sk["by_delta"][-1]["delta"] == 0.05
    put25 = next(p["iv"] for p in sk["by_delta"] if p["delta"] == -0.25)
    call25 = next(p["iv"] for p in sk["by_delta"] if p["delta"] == 0.25)
    assert put25 > call25                                               # equity skew
    im = get(client, f"{S}/implied-moves")
    row = next(r for r in im["rows"] if r["expiry"] == "2027-02-19")
    assert not next(r for r in im["rows"] if r["expiry"] == "2027-01-15")["earnings_in_window"]
    assert row["earnings_in_window"] and row["iv_move"] == pytest.approx(im["spot"] * row["iv_move_pct"])


def test_iv_surface(client):
    s = get(client, f"{S}/iv-surface")
    assert s["rows_by"] == "delta" and s["mode"] == "iv" and s["rows"][8] == 0.5 and s["prior_date"] is None
    assert len(s["cells"]) == len(s["rows"]) and {len(r) for r in s["cells"]} == {len(s["expiries"])}
    assert all(1 <= e["dte"] <= 366 for e in s["expiries"]) and s["thresholds"]["max_spread_of_mid"] == 0.4
    reliable = [c for r in s["cells"] for c in r if c["reliable"]]
    assert len(reliable) > 200 and all(c["osi"].startswith("AAPL") and c["bid"] > 0 for c in reliable)
    put25, call25 = s["cells"][s["rows"].index(-0.25)][5], s["cells"][s["rows"].index(0.25)][5]
    assert put25["right"] == "P" and call25["right"] == "C" and put25["iv"] > call25["iv"]   # equity skew
    flagged = [e for e in s["expiries"] if e["earnings_expiry"]]
    assert s["earnings"] == {"date": "2027-01-28", "reaction_date": "2027-01-29"}
    assert len(flagged) == 1 and flagged[0]["expiry"] == min(e["expiry"] for e in s["expiries"] if e["expiry"] >= "2027-01-29")
    vs = get(client, f"{S}/iv-surface?mode=vs_atm")
    assert {c["value"] for c in vs["cells"][8] if c["reliable"]} == {0.0}      # the ATM row: zero
    m = get(client, f"{S}/iv-surface?rows=moneyness&mode=chg_1d")             # the prior EOD archive holds the same chain
    assert m["prior_date"] == "2026-11-18" and m["rows"][0] == -0.2
    # the same quotes a session earlier: the IV rule solves them with a day more to expiry, so beyond the first
    # weeks the IVs barely move
    later = [j for j, e in enumerate(m["expiries"]) if e["dte"] >= 21]
    assert later and all(abs(r[j]["value"]) < 0.01 for r in m["cells"] for j in later if r[j]["reliable"])
    k = get(client, f"{S}/iv-surface?rows=strike")
    assert k["rows"] == sorted(k["rows"]) and all(abs(x / k["spot"] - 1) <= 0.2 for x in k["rows"])
    assert all(c["right"] == ("C" if c["strike"] >= k["spot"] else "P") for r in k["cells"] for c in r if c["osi"])
    get(client, f"{S}/iv-surface?rows=bogus", 422)
    get(client, f"{S}/iv-surface?mode=bogus", 422)


def test_earnings_moves_match_bars(client):
    e = get(client, f"{S}/earnings")
    assert len(e["events"]) == 3 and e["next"]["date"] == "2027-01-28"
    bars = {b["date"]: b for b in get(client, f"{S}/bars?range=1y")}
    ev = e["events"][0]                                                  # amc -> reaction next session
    react = bars[ev["reaction_date"]]
    assert ev["move_pct"] == pytest.approx(react["close"] / ev["pre_close"] - 1)
    assert ev["gap_pct"] == pytest.approx(react["open"] / ev["pre_close"] - 1)
    assert e["stats"]["count"] == 3 and e["next"]["implied_vs_hist_ratio"] == pytest.approx(
        e["next"]["implied_move_pct"] / e["stats"]["avg_abs_move"])


def test_earnings_strategies(client):
    r = get(client, f"{S}/earnings/strategies?lookback=3&entry=-2&exit=1")
    assert (r["lookback"], r["entry"], r["exit"]) == (3, -2, 1) and len(r["rows"]) == 30
    ls = next(x for x in r["rows"] if x["strategy"] == "long-straddle")
    assert ls["trades"] == 3 and ls["model_count"] == 3                  # no stored EOD then: model priced
    trades = get(client, f"{S}/earnings/strategies/long-straddle/trades?lookback=3&entry=-2&exit=1")
    assert len(trades) == 3 and all(t["pricing"] == "model" for t in trades)
    assert ls["avg_pnl"] == pytest.approx(sum(t["pnl"] for t in trades) / 3)
    get(client, f"{S}/earnings/strategies?lookback=99", 422)
    get(client, f"{S}/earnings/strategies/nope/trades", 404)


def test_stock_tabs(client):
    d = get(client, f"{S}/dividends")
    assert d["frequency"] == 4 and d["history"][0]["ex_date"] >= d["history"][-1]["ex_date"]
    se = get(client, f"{S}/seasonality")
    assert len(se["by_month"]) == 12 and se["current_month"] == ctx.today().month   # New York's date, not the machine's
    pa = get(client, f"{S}/price-action?range=3m")
    assert pa["rows"][0]["date"] > pa["rows"][-1]["date"] and pa["intraday_overnight"]["series"]
    ev = get(client, f"{S}/events")
    kinds = {i["kind"] for i in ev["items"]}
    assert kinds == {"earnings", "ex_dividend", "expiry"}
    vs = get(client, f"{S}/vol-seasonality")
    assert len(vs["months"]) == 12 and sum(m["iv_samples"] for m in vs["months"]) == 1
    get(client, f"{S}/bars?range=2y", 422)


def test_straddle_and_ideas(client):
    st = get(client, f"{S}/straddle")
    r = st["rows"][0]
    assert r["straddle"] == pytest.approx(r["call_mid"] + r["put_mid"]) and r["upper_be"] == pytest.approx(r["strike"] + r["straddle"])
    bt = st["backtest"]
    assert bt["summary"]["count"] == len(bt["trades"]) > 10 and bt["summary"]["model_count"] == bt["summary"]["count"]
    ideas = get(client, f"{S}/ideas")
    assert ideas["by_edge"] and all(i["edge"] is None or i["max_loss"] > 0 for i in ideas["by_edge"])


def test_company_tabs(client):
    f = get(client, f"{S}/fundamentals?period=annual")
    assert f["income"]["title"] == "Income statement" and f["fetched_at"]
    # FCF FY2026 = 145,097,000k − 9,041,000k; payback = market cap / FCF
    assert f["payback_years"] == pytest.approx(5.07e12 / ((145_097_000 - 9_041_000) * 1000))
    assert {"label": "P/E", "value": None} not in f["key_stats"] and f["key_stats"][0] == {"label": "Exchange", "value": "NASDAQ-GS"}
    get(client, f"{S}/fundamentals?period=weekly", 422)
    ins = get(client, f"{S}/insiders")
    t = ins["trades"][0]
    assert t["value"] == pytest.approx(t["shares"] * t["price"]) and ins["summary"][1]["m12"] == "45"
    assert get(client, f"{S}/news")[0]["source"] == "Barchart"
    p = get(client, f"{S}/profile")
    assert p["website"] == "https://www.apple.com" and p["exchange"] == "NASDAQ-GS" and [x["symbol"] for x in p["peers"]] == ["DELL"]
    peers = get(client, f"{S}/peers")
    assert [r["symbol"] for r in peers["rows"]] == ["AAPL", "DELL"] and peers["rows"][0]["iv30"] > 0


def test_errors(client):
    assert get(client, "/api/symbol/ZZZZZ/summary", 404) == {"detail": "unknown symbol ZZZZZ"}
    assert get(client, "/api/symbol/A$B/summary", 422)["detail"].startswith("malformed symbol")
    assert get(client, "/api/symbol/SPY/chain", 404)["detail"] == "no option chain for SPY"
    assert get(client, "/api/symbol/SPY/volatility")["term_today"] == []     # realized vol without options


def test_bars_carry_full_history_smas_on_short_ranges(client, monkeypatch):
    """A 1-month range still has the 50- and 200-day averages (computed over all stored bars, not the range)."""
    import numpy as np
    from optionlens.services import context
    last_bar = client.get("/api/symbol/AAPL/bars?range=max").json()[-1]["date"]
    monkeypatch.setattr(context, "today", lambda: date.fromisoformat(last_bar))   # the clock pinned to the fixture
    rows = client.get("/api/symbol/AAPL/bars?range=1m").json()
    assert 15 <= len(rows) <= 25
    closes = np.array([r["close"] for r in client.get("/api/symbol/AAPL/bars?range=max").json()])
    last = rows[-1]
    assert last["sma200"] == pytest.approx(float(np.mean(closes[-200:])))
    assert last["sma50"] == pytest.approx(float(np.mean(closes[-50:])))
    assert all(r["sma20"] is not None for r in rows)


def test_earnings_history_takes_the_implied_move_from_calendar_snapshots(client):
    """Without an archived pre-event chain, a past event's implied move comes from the earnings calendar's last
    daily snapshot before the reaction day (it showed '—' while the stats had one)."""
    from optionlens.repo import report_snapshots as snaps
    from optionlens.services import symbol_earnings
    ev = client.get("/api/symbol/AAPL/earnings").json()["events"][0]
    react = date.fromisoformat(ev["reaction_date"])
    day_before = react - timedelta(days=3)
    snaps.write_snapshots(day_before, symbol_earnings.CALENDAR_REPORT_ID,
                          [{"symbol": "AAPL", "date": ev["date"], "implied_move": 0.0331}])
    got = client.get("/api/symbol/AAPL/earnings").json()["events"][0]
    assert got["implied_move_pct"] == pytest.approx(0.0331) and got["timing_label"] == "AMC"


@pytest.fixture
def gex_now(monkeypatch):
    """GEX is evaluated at now: pinned to the fixture chain's session (Thursday 2026-11-19, 15:00 ET)."""
    from datetime import datetime
    from optionlens.analytics.calendar import NY
    from optionlens.services import symbol_gex
    now = datetime(2026, 11, 19, 15, 0, tzinfo=NY)
    monkeypatch.setattr(symbol_gex, "now_ny", lambda: now)
    return now


def test_gex_on_the_fixture_chain(client, gex_now):
    g = get(client, f"{S}/gex")
    assert g["symbol"] == "AAPL" and g["expiries_filter"] == "all" and g["range"] == "15"
    assert g["selected_expiries"] == [e["expiry"] for e in g["expiries"]]
    rows = g["strikes"]
    assert rows and all(abs(r["strike"] / g["spot"] - 1) <= 0.15 for r in rows)
    assert all(r["call_gex"] >= 0 >= r["put_gex"] for r in rows)                      # dealer signs
    assert all(r["net_gex"] == pytest.approx(r["call_gex"] + r["put_gex"]) for r in rows)
    assert g["walls"] == "sides"
    every = get(client, f"{S}/gex?range=all")["strikes"]
    above = [r for r in every if r["strike"] >= g["spot"]]
    below = [r for r in every if r["strike"] <= g["spot"]]
    assert g["call_wall"]["strike"] >= g["spot"] and g["call_wall"]["gex"] == max(r["call_gex"] for r in above)
    assert g["put_wall"]["strike"] <= g["spot"] and g["put_wall"]["gex"] == min(r["put_gex"] for r in below)
    largest = get(client, f"{S}/gex?range=all&walls=largest")
    assert largest["walls"] == "largest" and largest["call_wall"]["gex"] == max(r["call_gex"] for r in every)
    get(client, f"{S}/gex?walls=nearest", 422)
    assert g["total_net_gex"] == pytest.approx(g["total_call_gex"] + g["total_put_gex"])
    assert g["regime"] in ("long_gamma", "short_gamma")
    assert (g["flip"] is None) == (g["flip_reason"] is not None)
    near = get(client, f"{S}/gex?expiries=near&range=25")
    assert near["selected_expiries"] == ["2026-11-20"] and near["range"] == "25"      # as of Thursday 2026-11-19
    one = get(client, f"{S}/gex?expiries=2026-12-18")
    assert one["selected_expiries"] == ["2026-12-18"]
    assert "not a listed expiry" in get(client, f"{S}/gex?expiries=2020-01-17", 422)["detail"]
    get(client, f"{S}/gex?range=10", 422)
    from optionlens.repo import gex_log                 # a GEX request marks the symbol for the signal logger
    assert "AAPL" in gex_log.viewed_since(datetime(2026, 1, 1, tzinfo=timezone.utc))


def test_gex_at_a_live_spot_recomputes_gammas_and_the_flip(client, gex_now):
    """The page passes the live price: gammas (and the walls / flip that follow) are re-read at it and at now."""
    base = get(client, f"{S}/gex?range=all")
    up = get(client, f"{S}/gex?range=all&spot={base['spot'] * 1.03:.4f}")
    assert up["spot"] == pytest.approx(base["spot"] * 1.03, rel=1e-6)
    assert up["total_net_gex"] != pytest.approx(base["total_net_gex"])                  # gamma moved with spot
    assert [r["strike"] for r in up["strikes"]] == [r["strike"] for r in base["strikes"]]   # same contracts, same OI
    assert [r["call_oi"] for r in up["strikes"]] == [r["call_oi"] for r in base["strikes"]]
    same = get(client, f"{S}/gex?range=all&spot={base['spot']:.6f}")                 # the chain's own spot: ~unchanged
    assert same["total_net_gex"] == pytest.approx(base["total_net_gex"], rel=0.2)
    get(client, f"{S}/gex?spot=0", 422)


def test_gex_dealer_positioning_fields(client, gex_now):
    """The flip band, OI age and band, vanna / charm and flows, sign models and the event over HTTP (AAPL fixture,
    fetched 2026-11-19 14:03 ET, now 15:00 ET)."""
    g = get(client, f"{S}/gex?range=all")
    assert g["evaluated_at"].startswith("2026-11-19T15:00:00") and g["sign_model"] == "naive"
    assert set(g["flips"]) == {"near", "week", "all", "selected"} and g["flips"]["selected"] == g["flip"]
    lo, hi = g["transition_zone"]
    assert lo == min(f for f in g["flips"].values() if f is not None) and hi >= lo
    assert g["oi_asof"].startswith("2026-11-18T16:00:00") and g["oi_age_hours"] == pytest.approx(23)
    wg = g["without_gamma"]                                # the fixture's contracts without IV or gamma
    assert wg["itm"] + wg["otm"] == g["contracts_without_gamma"] and 0 <= wg["oi_share"] < 1
    assert g["oi_stale"] is False and g["oi_warning"].startswith("Open interest is from the 2026-11-18 close")
    band = g["oi_band"]
    assert band["volume_counted"] is True and band["flip_range"][0] <= g["flip"] <= band["flip_range"][1]
    assert all(r["call_oi_low"] <= r["call_oi"] <= r["call_oi_high"] for r in g["strikes"])
    assert g["vanna"]["total"] == pytest.approx(sum(r["net_vanna"] for r in g["strikes"]))
    assert g["charm"]["total_per_hour"] == pytest.approx(sum(r["net_charm"] for r in g["strikes"]))
    flows = {f["iv_change_pts"]: f["flow"] for f in g["flows"]["vanna"]}
    assert sorted(flows) == [-10, -5, -1, 1, 5, 10] and flows[-1] > 0 > flows[1]     # naive book: IV drop → buy
    ctc = g["flows"]["charm_to_close"]
    assert ctc["hours"] == pytest.approx(1) and ctc["until"].startswith("2026-11-19T16:00:00")
    assert [p["at"][11:16] for p in ctc["path"]] == ["15:00", "15:15", "15:30", "15:45", "16:00"]
    assert ctc["path"][-1]["flow"] == ctc["flow"] and ctc["path"][0]["flow"] == 0
    assert g["model_shift"] == {"flip": 0, "call_wall": 0, "put_wall": 0}
    wd = g["walls_detail"]
    assert wd["call"]["strike"] == g["call_wall"]["strike"] and 0 < wd["call"]["strength"] < 1
    hr = wd["call"]["hold_rate"]     # too few judged tests yet: n shown, no rate, pooled over symbols
    assert hr["rate"] is None and hr["n"] < hr["min_n"] == 20 and hr["scope"] == "pooled"
    assert hr["strength_bucket"] == wd["call"]["strength_bucket"] and wd["call"]["zone"].startswith(f"{g['call_wall']['strike']:g}: resistance")
    assert wd["put"]["zone"].startswith(f"{g['put_wall']['strike']:g}: support") and wd["bars"] == 0
    ev = g["event"]                                       # a stock: its next earnings
    assert ev["kind"] == "earnings" and ev["implied_move"] > 0 and ev["iv_drop"] and ev["vanna_flow"] is not None
    otm = get(client, f"{S}/gex?sign_model=otm_customer")
    assert otm["sign_model"] == "otm_customer" and otm["model_shift"]["flip"] != 0
    assert otm["total_net_gex"] < g["total_net_gex"]
    get(client, f"{S}/gex?sign_model=smart", 422)


def test_gex_event_mode_for_an_etf_and_wall_status_from_bars(client, gex_now, monkeypatch):
    from optionlens.analytics.calendar import NY
    from optionlens.models import IntradayBar
    from optionlens.repo import intraday as intraday_repo
    from optionlens.services import symbol_gex
    monkeypatch.setattr(symbol_gex.symbols_repo, "get_symbol", lambda s: {"symbol": s, "kind": "etf"})
    start = gex_now - timedelta(minutes=30)
    closes = np.linspace(347.0, 349.2, 30)
    bars = [IntradayBar(start + timedelta(minutes=i), c, c + 0.05, c - 0.05, c, 100) for i, c in enumerate(closes)]
    intraday_repo.store("AAPL", "1m", bars, [(start, gex_now)], "questrade", False, gex_now, start - timedelta(days=1))
    g = get(client, f"{S}/gex?spot=349.3")
    ev = g["event"]                                       # the next macro event in the chain's expiries
    assert ev["kind"] == "fomc" and ev["at"].startswith("2026-12-09T14:00:00") and ev["confirmed"] is True
    assert ev["source"].startswith("https://www.federalreserve.gov/")
    assert (ev["implied_move"] is None) == (ev["reason"] is not None)
    wd = g["walls_detail"]
    assert wd["bars"] == 30 and wd["call"]["strike"] == 350
    assert wd["call"]["status"] == "approaching"          # 0.2% below and rising over the last 15 minutes
    assert wd["put"]["status"] in ("away", "held")


def test_gex_cashout_clock_history_and_scorecard(client, gex_now):
    c = get(client, f"{S}/gex/cashout?n=5")
    # the seeded signal log holds the session's first chain fetched after the open: the profit basis
    assert len(c["items"]) == 5 and c["basis"] == {"kind": "session_snapshot", "date": "2026-11-19",
                                                   "at": "2026-11-19T19:03:00+00:00"}
    assert all(i["profit_pct"] == pytest.approx(0.0, abs=1e-12) or i["profit_pct"] is None for i in c["items"])
    scores = [i["score"] for i in c["items"]]
    assert scores == sorted(scores, reverse=True) and all(0 <= s <= 100 for s in scores)
    top = c["items"][0]
    assert top["text"].startswith(f"{top['strike']:g}{top['right']}:") and top["volume"] > 0
    get(client, f"{S}/gex/cashout?n=0", 422)
    k = get(client, f"{S}/gex/clock")
    assert k["selected_expiries"] == ["2026-11-20"] and len(k["prices"]) == 25
    assert [t[11:16] for t in k["times"]] == ["15:00", "15:15", "15:30", "15:45"]
    assert len(k["net_gex"]) == 4 and all(len(row) == 25 for row in k["net_gex"]) and len(k["flips"]) == 4
    assert k["prices"][12] == pytest.approx(k["spot"])
    h = get(client, f"{S}/gex/history?from=2026-11-18&to=2026-11-19")
    assert h["available"] and h["reason"] is None and h["expiries_filter"] == "all" and h["sign_model"] == "naive"
    assert [(x["at"], x["origin"]) for x in h["snapshots"]] == [("2026-11-18T21:00:00+00:00", "backfill"),
                                                                ("2026-11-19T18:10:00+00:00", "live")]
    live = h["snapshots"][1]
    assert live["spot"] == pytest.approx(348.515) and live["call_wall"] == 350 and live["call_wall_status"] == "away"
    assert live["bar"] is None and live["chain_asof"] == "2026-11-19T19:03:00+00:00" and live["atm_iv"] > 0
    assert live["vanna_down5"] > 0 > live["vanna_up5"]          # naive dealers: IV down -> they buy
    assert h["snapshots"][0]["call_wall_status"] is None          # backfilled closes have no intraday status
    assert get(client, f"{S}/gex/history?from=2026-11-18&to=2026-11-19&expiries=near")["snapshots"]
    assert get(client, f"{S}/gex/history?from=2026-11-18&to=2026-11-19&sign_model=otm_customer")["snapshots"] == []
    assert get(client, "/api/symbol/DELL/gex/history")["available"] is False
    get(client, f"{S}/gex/history?expiries=30d", 422)
    get(client, f"{S}/gex/history?from=2025-01-01&to=2026-11-19", 422)       # more than 366 days
    get(client, f"{S}/gex/history?from=2026-11-21&to=2026-11-19", 422)
    sc = get(client, "/api/signals/scorecard")
    assert sc["available"] and sc["snapshots"] == {"live": 1, "backfill": 1} and sc["min_n"] == 20
    assert sc["period"] == {"from": "2026-11-18", "to": "2026-11-19"}
    assert {x["signal"] for x in sc["signals"]} - {"vol_forecast"} == {"wall_hold", "flip_regime", "charm_drift", "vanna_iv"}
    assert all(x["verdict"] == "insufficient data" for x in sc["signals"] if x["signal"] != "vol_forecast")
    get(client, "/api/signals/scorecard?sign_model=smart", 422)


def test_market_events(client):
    e = get(client, "/api/market/events?from=2027-01-01&to=2027-12-31")
    assert [x["date"] for x in e["events"] if x["kind"] == "fomc"][:2] == ["2027-01-27", "2027-03-17"]
    assert e["coverage"]["fomc"] == "2027-12-31"
    get(client, "/api/market/events?from=2027-02-01&to=2027-01-01", 422)
    get(client, "/api/market/events?from=soon", 422)


def test_gex_flow_sign_model_uses_measured_customer_flow(client, gex_now):
    """The flow model: without recorded flow it is the naive book (no contract measured); a contract customers
    clearly net-bought gets the dealer-short side, and the response says how much open interest is measured."""
    from optionlens import db
    with db.write() as cur:     # the fixture's chain load recorded its day volume as flow: start from none
        cur.execute("DELETE FROM option_flow")
    naive = get(client, f"{S}/gex?range=all")
    none = get(client, f"{S}/gex?range=all&sign_model=flow")
    assert none["flow_coverage"] == {"oi_share": 0.0, "contracts": 0, "window_days": 14}
    assert none["total_net_gex"] == pytest.approx(naive["total_net_gex"]) and naive["flow_coverage"] is None
    rows = get(client, f"{S}/chain")["calls"]                   # the nearest expiry's calls
    top = max((c for c in rows if c.get("oi")), key=lambda c: c["oi"])
    with db.write() as cur:     # customers bought 900 of it, sold 100, the day before
        cur.execute("INSERT INTO option_flow VALUES ('2026-11-18', 'AAPL', ?, 900, 100)", [top["osi"]])
    g = get(client, f"{S}/gex?range=all&sign_model=flow")
    assert g["flow_coverage"]["contracts"] == 1 and 0 < g["flow_coverage"]["oi_share"] < 1
    assert g["total_net_gex"] < naive["total_net_gex"]          # a call flipped from dealer-long to dealer-short
    with db.write() as cur:
        cur.execute("DELETE FROM option_flow")
