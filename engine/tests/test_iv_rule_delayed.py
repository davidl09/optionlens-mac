"""The IV rule with delayed option quotes (SPY 0DTE): Questrade's option quotes are 15 minutes old while its stock
quotes are real-time. A 735 call quoted 0.53 at 13:00 ET, when SPY was 734.48 (its 1-minute bar), is a 14% IV; paired
with the 735.28 of 13:15 it reads 7% (the 6.7%-style bug). The stored chain, the calculator (stored and live delayed
prices) and the live hub all solve it at the underlying of 13:00. Clocks pinned."""
from __future__ import annotations

from datetime import date, datetime, timedelta

import numpy as np
import pytest
from scipy.optimize import brentq

from optionlens import db
from optionlens.analytics import bs
from optionlens.analytics.calendar import NY, year_fraction_to_expiry
from optionlens.analytics.chain import option_row
from optionlens.jobs import chains
from optionlens.models import ChainSnapshot, IntradayBar, OptionContract, Quote
from optionlens.repo import intraday as intraday_repo
from optionlens.repo import symbols as symbols_repo
from optionlens.services import calc as calc_service
from optionlens.services import context, ingest, live_iv
from optionlens.sources.osi import format_osi

DAY = date(2026, 12, 3)
QUOTED, NOW = datetime(2026, 12, 3, 13, 0, tzinfo=NY), datetime(2026, 12, 3, 13, 15, tzinfo=NY)
SPOT_NOW, IV, FEED_IV = 735.276, 0.14, 0.067
OSI = format_osi("SPY", DAY, "C", 735.0)


@pytest.fixture
def spy(tmp_path, monkeypatch):
    db.close()
    db.connect(tmp_path / "t.duckdb")
    symbols_repo.upsert_symbols([{"symbol": "SPY", "kind": "etf"}])
    context.invalidate()
    live_iv._rates.clear()
    live_iv._spots.clear()
    r = context.rate_for("SPY", DAY)
    T = year_fraction_to_expiry(DAY, QUOTED)
    s_q = brentq(lambda s: bs.price(s, 735.0, T, r, 0.0, IV, "C") - 0.53, 700.0, 760.0)   # SPY at 13:00
    rows = []
    for k in np.arange(725.0, 746.0, 1.0):
        for right in "CP":
            p = 0.53 if (k, right) == (735.0, "C") else float(bs.price(s_q, k, T, r, 0.0, IV, right))
            rows.append(OptionContract(
                osi=format_osi("SPY", DAY, right, float(k)), symbol="SPY", expiry=DAY, strike=float(k), right=right,
                bid=round(p - 0.01, 4), ask=round(p + 0.01, 4), last=None, change=None, volume=100, oi=1000,
                iv=FEED_IV, delta=None, gamma=None, theta=None, vega=None, rho=None, theo=None,
                quote_ts=QUOTED))                                   # 15-minute-delayed option quotes
    quote = Quote("SPY", NOW, SPOT_NOW, None, None, None, None, None, None, None, None, None, None, delayed=False)
    snap = ChainSnapshot(quote, tuple(rows), NOW, delayed=True)
    bar = IntradayBar(QUOTED, s_q + 0.05, s_q + 0.1, s_q - 0.1, s_q, 1000)
    intraday_repo.store("SPY", "1m", [bar], [(QUOTED, QUOTED + timedelta(minutes=1))], "questrade", False, NOW,
                        NOW - timedelta(days=1))
    monkeypatch.setattr(calc_service, "now_ny", lambda: NOW)
    yield {"snap": snap, "s_q": s_q, "r": r}
    db.close()
    context.invalidate()


def _row(ca, k=735.0, right="C"):
    return int(np.nonzero((ca.strike == k) & (ca.is_call == (right == "C")))[0][0])


def test_the_stored_chain_solves_a_delayed_quote_at_the_underlying_of_its_minute(spy):
    done = ingest.complete_chain(spy["snap"], "questrade")
    c = next(x for x in done.contracts if x.osi == OSI)
    assert c.iv == pytest.approx(IV, abs=2e-3) and c.iv_source == "computed_mid"     # not the feed's 6.7%
    assert (c.quote_ts, c.quote_underlying) == (QUOTED, pytest.approx(spy["s_q"]))
    chains.store_chain(done, NOW, source="questrade")
    context.invalidate()
    ca = context.load_chain_arrays("SPY", ensure_fresh=False)
    i = _row(ca)
    assert ca.spot == SPOT_NOW and ca.iv[i] == pytest.approx(c.iv) and ca.iv_spot[i] == pytest.approx(spy["s_q"])
    assert option_row(ca.src[i], ca.spot)["iv"] == pytest.approx(ca.iv[i])        # the chain's IV column
    wrong = bs.implied_vol(0.53, SPOT_NOW, 735.0, year_fraction_to_expiry(DAY, NOW), spy["r"], ca.q, "C")
    assert wrong == pytest.approx(0.07, abs=0.01)                                   # what pairing with now gives


def test_the_calculator_pairs_stored_and_live_delayed_prices_with_the_underlying_then(spy):
    chains.store_chain(ingest.complete_chain(spy["snap"], "questrade"), NOW, source="questrade")
    context.invalidate()
    leg = {"kind": "option", "right": "C", "strike": 735.0, "expiry": DAY, "qty": 1}
    calc = lambda *legs: calc_service.calculate({"symbol": "SPY", "legs": list(legs), "spot": SPOT_NOW})  # noqa: E731
    stored = calc(leg)["legs"][0]
    assert stored["price"] == pytest.approx(0.53) and stored["iv"] == pytest.approx(IV, abs=2e-3)
    assert stored["iv_from"] == "price" and stored["iv_spot"] == pytest.approx(spy["s_q"])
    delayed = calc({**leg, "price": 0.53, "price_at": QUOTED})["legs"][0]      # a live quote 15 minutes old
    assert delayed["iv"] == pytest.approx(stored["iv"], abs=1e-9) and delayed["iv_spot"] == pytest.approx(spy["s_q"])
    current = calc({**leg, "price": 0.53})["legs"][0]                          # a price said to be current
    assert current["iv"] == pytest.approx(0.07, abs=0.01) and current["iv_spot"] == SPOT_NOW


def test_the_live_hub_solves_a_delayed_patch_at_the_underlying_then(spy):
    chains.store_chain(ingest.complete_chain(spy["snap"], "questrade"), NOW, source="questrade")
    context.invalidate()
    f = {"bid": 0.52, "ask": 0.54, "iv": FEED_IV, "volume": 100, "underlying": "SPY", "delay_min": 15.0}
    out = live_iv.rule_fields(OSI, f, "questrade", NOW.timestamp(), SPOT_NOW)
    assert out["iv"] == pytest.approx(IV, abs=2e-3) and out["iv_source"] == "computed_mid"
    assert out["quote_underlying"] == pytest.approx(spy["s_q"]) and out["quote_ts"].startswith("2026-12-03T18:00")
    assert out["greeks_source"] == "computed" and 0 < out["delta"] < 1
    rt = live_iv.rule_fields(OSI, {**f, "delay_min": 0.0}, "questrade", NOW.timestamp(), SPOT_NOW)   # real-time
    assert rt["quote_underlying"] == SPOT_NOW and rt["iv"] == pytest.approx(0.07, abs=0.01)
    none = live_iv.rule_fields(OSI, {**f, "bid": 0.0}, "questrade", NOW.timestamp(), SPOT_NOW)
    assert none["iv"] is None and none["iv_reason"] == "zero bid: no market price to solve an IV from"
    unpriced = live_iv.rule_fields(OSI, {**f, "bid": None, "ask": None}, "questrade", NOW.timestamp(), SPOT_NOW)
    assert (unpriced["iv"], unpriced["iv_source"]) == (FEED_IV, "questrade")      # no price: the feed's IV


def test_a_persisted_live_patch_keeps_the_quote_its_iv_was_solved_at(spy):
    from optionlens.repo import options as options_repo
    chains.store_chain(ingest.complete_chain(spy["snap"], "questrade"), NOW, source="questrade")
    f = {"bid": 0.60, "ask": 0.62, "iv": FEED_IV, "volume": 100, "underlying": "SPY", "delay_min": 15.0}
    out = live_iv.rule_fields(OSI, f, "questrade", NOW.timestamp(), SPOT_NOW)
    options_repo.patch_latest([{"osi": OSI, "source": "questrade", **f, **out}])
    context.invalidate()
    ca = context.load_chain_arrays("SPY", ensure_fresh=False)
    i = _row(ca)
    assert ca.mid[i] == pytest.approx(0.61) and ca.iv[i] == pytest.approx(out["iv"]) and out["iv"] > IV
    assert ca.iv_spot[i] == pytest.approx(spy["s_q"]) and ca.src[i].iv_source == "computed_mid"
    gone = live_iv.rule_fields(OSI, {**f, "bid": 0.0}, "questrade", NOW.timestamp(), SPOT_NOW)   # no IV now
    options_repo.patch_latest([{"osi": OSI, "source": "questrade", **f, "bid": 0.0, **gone}])
    context.invalidate()
    ca = context.load_chain_arrays("SPY", ensure_fresh=False)
    assert np.isnan(ca.iv[_row(ca)]) and ca.iv_reason[_row(ca)] == "zero bid: no market price to solve an IV from"
