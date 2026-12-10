"""One pricing model: the strategy screeners / trade ideas and POST /api/calc/strategy value a position the same way
(pricing.Book / expiry_stats, the earnings crush of event_vol, the ATM-IV distribution, EV(HV + earnings)).

* An NTSK-like chain (earnings inside the front expiry): the screener's 35 call calendar row and the calculator agree
  to the cent; EV(HV) = HV30 plus the market-implied earnings variance J, checked against a quadrature.
* Without earnings the screeners are unchanged (golden summary of every screener on the seeded AAPL chain; calendars'
  EV and max-loss rule moved to the calculator's, see GOLDEN_CHANGED). Re-recorded with the IV rule
  (analytics/iv_rule.py): every IV is solved from the quote's price, each leg's from its entry price."""
from __future__ import annotations

import json
import math
import os
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pytest
from scipy import integrate, stats

from optionlens.analytics import bs, strategies as st
from optionlens.analytics.calendar import NY, close_dt, year_fraction_to_expiry
from optionlens.analytics.chain import ChainArrays
from optionlens.analytics.vol_forecast import HAR_BLEND, VolForecast
from optionlens.services import calc as calc_service, context

# --------------------------------------------------------------------------- NTSK-like chain
NOW = datetime(2026, 11, 25, 16, 0, tzinfo=NY)
EARNINGS, REACTION = date(2026, 12, 2), date(2026, 12, 3)        # after the close: reacts the next session
FRONT, BACK, LAST = date(2026, 12, 18), date(2027, 1, 15), date(2027, 2, 19)
SPOT, R, HV30 = 33.5, 0.04, 0.60
BASE, MOVE = 0.72, 0.238                                        # ex-event IV, implied earnings move (sqrt J)


def _iv(e: date) -> float:
    T = year_fraction_to_expiry(e, NOW)
    return math.sqrt(BASE * BASE + MOVE * MOVE / T)             # every expiry holds the event: σ²T = b²T + J


def ntsk_chain() -> ChainArrays:
    cols = {k: [] for k in ("expiry", "strike", "right", "bid", "ask", "iv")}
    for e in (FRONT, BACK, LAST):
        iv = _iv(e)
        for k in np.arange(20.0, 50.5, 2.5):
            for right in "CP":
                p = float(bs.price(SPOT, k, year_fraction_to_expiry(e, NOW), R, 0.0, iv, right))
                # quotes centred on the model price: the IV rule solves each mid back to the chain's IV
                for key, v in zip(cols, (e, float(k), right, max(p - 0.05, 0.01), p + 0.05, iv)):
                    cols[key].append(v)
    none = [None] * len(cols["strike"])
    return ChainArrays.from_columns(**cols, last=none, volume=none, oi=none, delta=none, gamma=none, theta=none,
                                    vega=none, spot=SPOT, asof=NOW, symbol="NTSK", r=R, q=0.0, hv30=HV30,
                                    next_earnings=EARNINGS, next_reaction=REACTION)


@pytest.fixture
def ntsk(monkeypatch):
    ca = ntsk_chain()
    monkeypatch.setattr(calc_service.ctx, "load_chain_arrays", lambda sym, ensure_fresh=True: ca)
    monkeypatch.setattr(calc_service, "now_ny", lambda: NOW)    # the screener's "now" is the chain's as-of
    return ca


def _calendar_row(ca: ChainArrays) -> dict:
    res = st.screen("calendar-calls", ca, st.ScreenParams(dte_min=7, dte_max=60))
    return next(r for r in res.rows() if r["strikes"] == [35.0, 35.0] and r["expiry"] == FRONT)


def _calc(client, ca: ChainArrays, row: dict, **extra) -> dict:
    """POST /api/calc/strategy for the row's legs at the row's (natural) leg prices."""
    i = {(ca.expiries[e], k, c): j for j, (e, k, c) in enumerate(zip(ca.exp_idx, ca.strike, ca.is_call))}
    f, b = i[(FRONT, 35.0, True)], i[(BACK, 35.0, True)]
    legs = [{"kind": "option", "right": "C", "strike": 35, "expiry": FRONT.isoformat(), "qty": -1, "price": ca.bid[f]},
            {"kind": "option", "right": "C", "strike": 35, "expiry": BACK.isoformat(), "qty": 1, "price": ca.ask[b]}]
    r = client.post("/api/calc/strategy", json={"symbol": "NTSK", "legs": legs, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def test_screener_and_calculator_agree_to_the_cent(client, ntsk):
    row = _calendar_row(ntsk)
    out = _calc(client, ntsk, row)
    assert row["back_expiry"] == BACK and out["cost"] == pytest.approx(row["cost"])
    assert out["event"]["applied"] is True and out["event"]["implied_move_pct"] == pytest.approx(MOVE, abs=1e-6)
    for k in ("max_profit", "max_loss", "ev_iv", "ev_hv"):
        assert round(out[k], 2) == round(row[k], 2), k
    assert out["pop"] == pytest.approx(row["pop"], abs=1e-9)
    assert out["ev_hv_basis"] == row["ev_hv_basis"] == "hv30+earnings" and out["ev_hv_reason"] is None
    # the back leg is valued after the crush: well below its value at today's IV
    at_own_iv = _calc(client, ntsk, row, earnings_crush=False)
    assert out["max_profit"] < at_own_iv["max_profit"] - 50
    # trade ideas carry the same numbers
    ideas = st.rank_trade_ideas(ntsk, st.ScreenParams(dte_min=7, dte_max=60), n=200, families=["calendar"])
    idea = next(i for i in ideas["by_win_rate"] + ideas["by_edge"] if i["legs"] == row["legs"])
    assert idea["max_profit"] == row["max_profit"] and idea["ev_hv"] == row["ev_hv"]
    assert idea["ev_hv_basis"] == "hv30+earnings" and idea["edge"] == pytest.approx(row["ev_hv"] / row["max_loss"])


def test_ev_hv_is_hv30_plus_the_implied_earnings_variance(client, ntsk):
    row = _calendar_row(ntsk)
    out = _calc(client, ntsk, row)
    T = year_fraction_to_expiry(FRONT, NOW)
    J = MOVE * MOVE
    sig_hv = math.sqrt(HV30 * HV30 + J / T)                    # total variance hv30²·T + J
    tau, Tb = year_fraction_to_expiry(BACK, close_dt(FRONT)), year_fraction_to_expiry(BACK, NOW)
    own = out["legs"][1]["iv"]                                  # the back leg's IV: solved from its entry price
    back_base = math.sqrt(own ** 2 - J / Tb)                    # its ex-event IV after the reaction
    debit = out["cost"] / 100

    def pnl(s):
        return float(bs.price(s, 35.0, tau, R, 0.0, back_base, "C")) - max(s - 35.0, 0.0) - debit

    dist = stats.lognorm(s=sig_hv * math.sqrt(T), scale=SPOT * math.exp(-0.5 * sig_hv * sig_hv * T))
    lo, hi = dist.ppf(1e-12), dist.ppf(1 - 1e-12)
    ev = sum(integrate.quad(lambda s: pnl(s) * dist.pdf(s), a, b, limit=200)[0] for a, b in ((lo, 35.0), (35.0, hi)))
    assert out["ev_hv"] == pytest.approx(ev * 100, abs=0.01)
    hv_only = sum(integrate.quad(lambda s: pnl(s) * stats.lognorm(s=HV30 * math.sqrt(T), scale=SPOT * math.exp(
        -0.5 * HV30 * HV30 * T)).pdf(s), a, b, limit=200)[0] for a, b in ((lo, 35.0), (35.0, hi)))
    assert abs(out["ev_hv"] - hv_only * 100) > 5                # the earnings move matters


def test_crush_off_keeps_own_ivs_and_still_adds_the_earnings_move(client, ntsk):
    row = _calendar_row(ntsk)
    off = _calc(client, ntsk, row, earnings_crush=False)
    # the back leg's own IV: the IV rule's, solved from its entry price (the ask)
    b = next(i for i, (e, k, c) in enumerate(zip(ntsk.exp_idx, ntsk.strike, ntsk.is_call))
             if ntsk.expiries[e] == BACK and k == 35.0 and c)
    own = bs.implied_vol(ntsk.ask[b], SPOT, 35.0, year_fraction_to_expiry(BACK, NOW), R, 0.0, "C")
    assert off["event"]["applied"] is False and off["legs"][1]["iv_expiry"] == pytest.approx(own)
    assert off["legs"][1]["iv_from"] == "price" and own > _iv(BACK)
    assert off["ev_hv_basis"] == "hv30+earnings" and off["ev_hv"] is not None


def test_without_an_estimate_ev_hv_is_withheld_in_both(client, monkeypatch):
    flat = replace(ntsk_chain(), iv=np.full(len(ntsk_chain()), 0.9))      # a flat term structure prices no event
    monkeypatch.setattr(calc_service.ctx, "load_chain_arrays", lambda sym, ensure_fresh=True: flat)
    monkeypatch.setattr(calc_service, "now_ny", lambda: NOW)
    row = _calendar_row(flat)
    out = _calc(client, flat, row)
    assert row["ev_hv"] is None and row["ev_hv_basis"] is None
    assert out["ev_hv"] is None and out["ev_hv_basis"] is None and "holds no earnings move" in out["ev_hv_reason"]
    for k in ("max_profit", "max_loss", "ev_iv"):
        assert round(out[k], 2) == round(row[k], 2), k


def test_a_fitted_forecast_agrees_to_the_cent_through_earnings(client, monkeypatch):
    """EV (forecast): a fitted HAR / VRP-IV blend in place of HV30, the earnings J on top of the ex-event forecast."""
    fc = VolForecast(HAR_BLEND, HV30, coef=(2e-5, 0.3, 0.4, 0.2), recent=tuple([0.5 ** 2 / 252] * 22), weight=0.4,
                     ratio=1.2)
    ca = replace(ntsk_chain(), vol_forecast=fc)
    monkeypatch.setattr(calc_service.ctx, "load_chain_arrays", lambda sym, ensure_fresh=True: ca)
    monkeypatch.setattr(calc_service, "now_ny", lambda: NOW)
    row = _calendar_row(ca)
    out = _calc(client, ca, row)
    for k in ("max_profit", "max_loss", "ev_iv", "ev_hv"):
        assert round(out[k], 2) == round(row[k], 2), k
    assert out["ev_hv_basis"] == row["ev_hv_basis"] == "har_blend+earnings"
    assert out["ev_vol_basis"] == row["ev_vol_basis"] and row["ev_vol_basis"]["earnings"] is True
    # the forecast vol is the blend at the ex-event ATM IV of the front expiry
    T = year_fraction_to_expiry(FRONT, NOW)
    assert row["ev_vol_basis"]["iv"] == pytest.approx(BASE, abs=0.01)
    want = fc.variance(np.array([T]), np.array([row["ev_vol_basis"]["iv"]]))[0]
    assert row["forecast_vol"] == pytest.approx(math.sqrt(want))
    trailing = _calendar_row(ntsk_chain())
    assert trailing["ev_hv"] != pytest.approx(row["ev_hv"], abs=1.0)     # the forecast matters


# --------------------------------------------------------------------------- golden: no earnings → unchanged
GOLDEN = Path(__file__).resolve().parents[1] / "fixtures" / "golden_screeners_AAPL.json"
# Calendars only: EV is now the closed form of the front leg plus the grid integral of the back leg (was a 201-point
# trapezoid of the whole kinked P/L, off by up to ~$0.50), and max loss the curve's worst point as in the calculator
# (was the debit) — with it return on risk.
GOLDEN_CHANGED = {"calendar-calls": {"ev_iv", "ev_hv", "max_loss", "return_on_risk", "annualized_return"},
                  "calendar-puts": {"ev_iv", "ev_hv", "max_loss", "return_on_risk", "annualized_return"}}
GOLDEN_NEW = {"ev_hv_basis", "leg_list",   # leg_list: the legs text as data (analytics.strategies.leg_spec)
              "forecast_vol", "ev_vol_basis", "vol_flag"}   # EV (forecast): its volatility basis, the idea flag


def _summary(rows: list[dict]) -> dict:
    """Per key: [count of non-null values, sum of the numeric ones]."""
    out: dict[str, list] = {}
    for r in rows:
        for k, v in r.items():
            if k == "leg_list":
                v = len(v)
            elif isinstance(v, list):
                v = sum(x for x in v if x is not None) if v else None
            c = out.setdefault(k, [0, 0.0])
            if v is not None:
                c[0] += 1
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                    c[1] += float(v)
    return out


def test_screeners_without_earnings_are_unchanged(client):
    # vol_forecast=None: EV on trailing HV30 as recorded (EV (forecast) of the fitted model: tests/api/test_vol_forecast_api.py)
    ca = replace(context.load_chain_arrays("AAPL", ensure_fresh=False), next_earnings=None, next_reaction=None,
                 vol_forecast=None)
    got = {}
    for sid in st.SCREENER_IDS:
        for pricing in ("natural", "mid"):
            res = st.screen(sid, ca, st.ScreenParams(dte_min=0, dte_max=120, pricing=pricing))
            got[f"{sid}/{pricing}"] = _summary(res.rows() if res is not None else [])
    ideas = st.rank_trade_ideas(ca, st.ScreenParams(dte_min=7, dte_max=60), n=10,          # calendars: see above
                                families=["vertical", "condor_fly", "single", "straddle"])
    got["ideas"] = _summary(ideas["by_edge"] + ideas["by_win_rate"])
    if os.environ.get("OPTIONLENS_WRITE_GOLDEN"):
        GOLDEN.write_text(json.dumps(got, indent=1, sort_keys=True))
    want = json.loads(GOLDEN.read_text())
    assert set(got) == set(want)
    for key, cols in want.items():
        sid = key.split("/")[0]
        skip = GOLDEN_CHANGED.get(sid, set())
        assert set(got[key]) - set(cols) <= GOLDEN_NEW, key
        for col, (n, total) in cols.items():
            if col in skip:
                continue
            assert got[key][col][0] == n, (key, col)
            assert got[key][col][1] == pytest.approx(total, rel=1e-9, abs=1e-9), (key, col)

