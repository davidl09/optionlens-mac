"""The IV rule in the calculator (analytics/iv_rule.py, services/calc.py): a leg's IV is solved from its own price at
the underlying price and time of that price, never the source's IV field.

The CRM case (2026-12-03 ~10:00 ET, after its 2026-12-02 earnings gap, spot 171.68): the stored chain quotes the
Dec-11 195 call at 0.24 and the Dec-04 195 call at 0.03, while the feed's IV fields say 154.8% and 300.8%. Valued
with those, the calendar showed a max profit of $1,648 and a PoP of 98.6%; by the rule the legs are at 49.1% / 92.0%."""
from __future__ import annotations

from datetime import date, datetime

import numpy as np
import pytest

from optionlens.analytics import bs, iv_rule
from optionlens.analytics.calendar import NY, close_dt, year_fraction_to_expiry
from optionlens.analytics.chain import ChainArrays
from optionlens.services import calc as calc_service

NOW = datetime(2026, 12, 3, 10, 0, tzinfo=NY)
SPOT, R, BASE_IV = 171.68, 0.04, 0.45
DEC4, DEC11 = date(2026, 12, 4), date(2026, 12, 11)
# the two legs' stored quotes and the feed's IV fields next to them
LEGS = {(DEC11, 195.0): (0.22, 0.26, 1.548), (DEC4, 195.0): (0.02, 0.04, 3.008)}
CALENDAR = [{"kind": "option", "right": "C", "strike": 195, "expiry": "2026-12-11", "qty": 1},
            {"kind": "option", "right": "C", "strike": 195, "expiry": "2026-12-04", "qty": -1}]


def crm_chain() -> ChainArrays:
    """Quotes priced at a 45% IV around the money (the two legs as quoted above); every feed IV field is wrong."""
    cols = {k: [] for k in ("expiry", "strike", "right", "bid", "ask", "iv")}
    for e in (DEC4, DEC11):
        T = year_fraction_to_expiry(e, NOW)
        for k in np.arange(150.0, 205.0, 5.0):
            for right in "CP":
                p = float(bs.price(SPOT, k, T, R, 0.0, BASE_IV, right))
                bid, ask, feed = LEGS.get((e, float(k)), (max(p - 0.02, 0.01), p + 0.02, 1.5)) if right == "C" \
                    else (max(p - 0.02, 0.01), p + 0.02, 1.5)
                for key, v in zip(cols, (e, float(k), right, bid, ask, feed)):
                    cols[key].append(v)
    none = [None] * len(cols["strike"])
    return ChainArrays.from_columns(**cols, last=none, volume=none, oi=none, delta=none, gamma=none, theta=none,
                                    vega=none, spot=SPOT, asof=NOW, symbol="CRM", r=R, q=0.0, hv30=0.35,
                                    iv_source=["questrade"] * len(none))


@pytest.fixture
def crm(monkeypatch):
    ca = crm_chain()
    monkeypatch.setattr(calc_service.ctx, "load_chain_arrays", lambda sym, ensure_fresh=True: ca)
    monkeypatch.setattr(calc_service, "now_ny", lambda: NOW)
    return ca


def post(client, legs, status=200, **extra):
    r = client.post("/api/calc/strategy", json={"symbol": "CRM", "legs": legs, "points": 201, **extra})
    assert r.status_code == status, r.text
    return r.json()


def calendar_peak(iv_long: float, debit: float) -> float:
    """The calendar's best P/L at the Dec-04 close: the Dec-11 call (at iv_long) less the expiring Dec-04 call."""
    tau = year_fraction_to_expiry(DEC11, close_dt(DEC4))
    s = np.linspace(150.0, 240.0, 90001)
    pnl = bs.price(s, 195.0, tau, R, 0.0, iv_long, "C") - np.maximum(s - 195.0, 0.0) - debit
    return float(pnl.max()) * 100


def test_crm_calendar_legs_take_the_iv_of_their_own_price(client, crm):
    out = post(client, CALENDAR)
    long, short = out["legs"]
    assert (long["price"], short["price"]) == pytest.approx((0.24, 0.03)) and out["cost"] == pytest.approx(21.0)
    assert long["iv"] == pytest.approx(0.491, abs=1e-3) and short["iv"] == pytest.approx(0.920, abs=1e-3)
    assert long["iv_from"] == short["iv_from"] == "price" and long["iv_spot"] == SPOT
    # max profit: the Dec-11 call at its 49.1% when the Dec-04 one expires near the strike: $515.62 (not $1,648 at
    # 154.8%; ~$470 at a 45% IV)
    assert out["max_profit"] == pytest.approx(515.62, abs=0.05)
    assert out["max_profit"] == pytest.approx(calendar_peak(long["iv"], 0.21), abs=0.5)
    # PoP / EV under the chain's ATM IV (solved from prices: ~45%), not the feed's 150% (was PoP 98.6%, EV $650.89)
    assert 0.2 < out["pop"] < 0.5 and abs(out["ev_iv"]) < 25 and out["max_loss"] == pytest.approx(21.0, abs=0.01)


def test_pinned_ivs_are_respected_and_reproduce_the_old_numbers(client, crm):
    pinned = [{**CALENDAR[0], "iv": 1.548}, {**CALENDAR[1], "iv": 3.008}]
    out = post(client, pinned)
    assert [l["iv"] for l in out["legs"]] == [1.548, 3.008] and {l["iv_from"] for l in out["legs"]} == {"user"}
    assert out["max_profit"] == pytest.approx(1648.23, abs=15)          # what the calculator showed with the feed's IVs


def test_a_pinned_price_gives_its_own_iv_at_the_spot_now(client, crm):
    out = post(client, [{**CALENDAR[0], "price": 0.40}], spot=170.0)
    T = year_fraction_to_expiry(DEC11, NOW)
    assert out["legs"][0]["iv"] == pytest.approx(bs.implied_vol(0.40, 170.0, 195.0, T, R, 0.0, "C"), abs=1e-9)
    assert out["legs"][0]["iv_spot"] == 170.0


def test_a_price_below_intrinsic_gives_no_iv_and_says_why(client, crm):
    r = post(client, [{"kind": "option", "right": "C", "strike": 160, "expiry": "2026-12-11", "qty": 1,
                       "price": 10.0}, CALENDAR[0]], status=422)
    assert r["code"] == "no_iv" and r["leg"] == 0 and r["reason"] == iv_rule.BELOW_INTRINSIC
    assert "Type an IV" in r["detail"]
    ok = post(client, [{"kind": "option", "right": "C", "strike": 160, "expiry": "2026-12-11", "qty": 1,
                        "price": 10.0, "iv": 0.5}])                              # a pinned IV values it
    assert ok["legs"][0]["iv"] == 0.5
