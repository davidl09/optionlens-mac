"""An index day listed AM- and PM-settled (SPX + SPXW): both contracts are stored; prices come from the PM one, open
interest and dealer gamma from both, the AM one until it settles at that day's open. Real database, no network."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone

import pytest

from optionlens import db
from optionlens.analytics import chainmetrics, roots
from optionlens.analytics.calendar import NY
from optionlens.models import ChainSnapshot, OptionContract, Quote
from optionlens.repo import options, quotes, symbols
from optionlens.services import context as ctx
from optionlens.services import symbol_gex, symbol_options

NOW = datetime(2026, 12, 14, 11, 0, tzinfo=NY)
SHARED, AM_ONLY = date(2026, 12, 18), date(2027, 1, 15)
OI = {("SPXW", SHARED): 10, ("SPX", SHARED): 1000, ("SPX", AM_ONLY): 300}


def _contract(root: str, exp: date, right: str, oi: int) -> OptionContract:
    return OptionContract(
        osi=f"{root}{exp:%y%m%d}{right}06000000", symbol="SPX", expiry=exp, strike=6000.0, right=right, bid=50.0,
        ask=51.0, last=50.5, change=None, volume=oi // 10, oi=oi, iv=0.15, delta=None, gamma=None, theta=None,
        vega=None, rho=None, theo=None, iv_source="questrade")


def _snap(at: datetime = NOW, rows=None) -> ChainSnapshot:
    at = at.astimezone(timezone.utc)
    q = Quote(symbol="SPX", ts=at, price=6000.0, change=None, change_pct=None, open=None, high=None, low=None,
              prev_close=None, volume=None, bid=None, ask=None, iv30=None)
    rows = rows if rows is not None else [_contract(r, e, s, oi) for (r, e), oi in OI.items() for s in "CP"]
    return ChainSnapshot(q, tuple(rows), at, False)


@pytest.fixture
def spx(tmp_path, monkeypatch):
    db.close()
    db.connect(tmp_path / "t.duckdb")
    ctx.invalidate()
    symbols.upsert_symbols([{"symbol": "SPX", "name": "S&P 500", "kind": "index"}])
    snap = _snap()
    quotes.upsert_quotes([snap.quote], "questrade")
    options.replace_option_latest(snap, "questrade")
    monkeypatch.setattr(symbol_gex, "now_ny", lambda: NOW)
    monkeypatch.setattr(symbol_gex, "require_chain", lambda s: ctx.load_chain_arrays(s, ensure_fresh=False))
    monkeypatch.setattr(symbol_options, "require_chain", lambda s: ctx.load_chain_arrays(s, ensure_fresh=False))
    yield monkeypatch
    db.close()
    ctx.invalidate()


def _call_oi(g: dict) -> float:
    return sum(r["call_oi"] for r in g["strikes"])


def test_prices_from_the_pm_contract_open_interest_from_both(spx):
    ca = ctx.load_chain_arrays("SPX", ensure_fresh=False)
    assert sorted(o[:-15] for o in ca.osi) == ["SPX", "SPX", "SPXW", "SPXW"]     # the shared day: SPXW alone
    assert ctx.all_roots(ca).oi.sum() == 2 * 1310
    g = symbol_gex.exposure("SPX")
    assert _call_oi(g) == 1310
    assert _call_oi(symbol_gex.exposure("SPX", SHARED.isoformat())) == 1010
    by = {e["expiry"]: e["call_oi"] for e in g["expiries"]}
    assert by == {SHARED: 1010, AM_ONLY: 300}
    oi = symbol_options.open_interest("SPX", "all")
    assert sum(r["call_oi"] for r in oi["by_strike"]) == 1310
    assert symbol_options.activity("SPX")["totals"]["call_oi"] == 1310


def test_am_contracts_stop_counting_once_settled_at_the_open(spx):
    for hour, minute, want in ((9, 0, 1010), (9, 30, 10)):
        spx.setattr(symbol_gex, "now_ny", lambda: datetime(2026, 12, 18, hour, minute, tzinfo=NY))
        assert _call_oi(symbol_gex.exposure("SPX", SHARED.isoformat())) == want


def test_flow_stored_under_the_pm_code_is_the_am_contracts_only_where_no_pm_one_exists(spx):
    with db.write() as cur:
        cur.execute("DELETE FROM option_flow")          # what storing the chain itself recorded
        for d in (SHARED, AM_ONLY):
            cur.execute("INSERT INTO option_flow VALUES (?, 'SPX', ?, 100, 0)",
                        [date(2026, 12, 10), f"SPXW{d:%y%m%d}C06000000"])
    ca, _ = symbol_gex._load("SPX", None, NOW)
    buys = {o: b for o, b in zip(ca.osi, ca.flow_buy) if b == b}
    assert buys == {"SPXW261218C06000000": 100, "SPX270115C06000000": 100}


def test_no_open_interest_change_is_made_up_against_an_archive_with_the_old_codes(spx):
    old = [_contract("SPXW", SHARED, "C", 8), _contract("SPXW", AM_ONLY, "C", 250)]
    options.write_eod_chain(date(2026, 12, 11), _snap(datetime(2026, 12, 11, 16, 30, tzinfo=NY), old), "questrade")
    inc = {r["osi"]: r["oi_change"] for r in symbol_options.open_interest("SPX", "all")["top_increases"] if r["right"] == "C"}
    assert inc == {"SPX270115C06000000": 50, "SPXW261218C06000000": 2}      # the shared day's AM contract: unknown


def test_metrics_price_the_pm_contract_and_total_both():
    rows = [_contract(r, e, s, oi) for (r, e), oi in OI.items() for s in "CP"]
    dear = [replace(c, bid=90.0, ask=91.0) if c.osi.startswith("SPX2") and c.expiry == SHARED else c for c in rows]
    m = chainmetrics.compute_chain_metrics(_snap(rows=dear), NOW)
    alone = chainmetrics.compute_chain_metrics(_snap(rows=roots.pm_only(rows)), NOW)
    assert m["call_oi"] == 1310 and alone["call_oi"] == 310
    assert m["straddle30_pct"] == alone["straddle30_pct"] and m["atm_iv_front"] == alone["atm_iv_front"]
