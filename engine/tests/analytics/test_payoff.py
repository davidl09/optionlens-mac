from datetime import date, datetime, timedelta

import numpy as np
import pytest

from optionlens.analytics import bs, payoff, probability as prob
from optionlens.analytics.calendar import NY, year_fraction_to_expiry
from optionlens.analytics.pricing import Leg, upside_shares

NOW = datetime(2026, 1, 5, 16, 0, tzinfo=NY)
E1, E2 = date(2026, 2, 4), date(2026, 3, 6)
R, Q = 0.04, 0.0


def test_straddle_breakevens_and_unlimited_profit():
    legs = [Leg("option", 1, "C", 100, E1, 3.0, 0.3), Leg("option", 1, "P", 100, E1, 2.5, 0.3)]
    out = payoff.calculate(legs, 100.0, NOW, R, Q, hv30=0.25)
    assert out["cost"] == pytest.approx(550.0)
    assert out["breakevens"] == pytest.approx([94.5, 105.5], abs=1e-9)
    assert out["max_profit"] is None and out["max_loss"] == pytest.approx(550.0)
    assert out["expiry_used"] == E1
    T = year_fraction_to_expiry(E1, NOW)
    exp_pop = 1 - prob.prob_above(100, 94.5, T, 0.3, R) + prob.prob_above(100, 105.5, T, 0.3, R)
    assert out["pop"] == pytest.approx(exp_pop, abs=1e-5)
    ev = 100 * (prob.expected_call(100, 100, T, 0.3, R) + prob.expected_put(100, 100, T, 0.3, R)) - 550
    assert out["ev_iv"] == pytest.approx(ev, abs=0.05)
    assert len(out["prices"]) == 121 and len(out["pnl_expiry"]) == 121 and len(out["table"]) == 15
    # default range: ±max(2%, 3σ√T, 1.5× the farthest strike's distance)
    half = max(0.20, 3 * 0.3 * np.sqrt(T))
    assert half > 0.2
    assert out["prices"][0] == pytest.approx(100 * (1 - half)) and out["prices"][-1] == pytest.approx(100 * (1 + half))
    short = payoff.calculate([Leg("option", 1, "C", 100, date(2026, 1, 9), 1.0, 0.2)], 100.0, NOW, R, Q)
    half_short = 3 * 0.2 * np.sqrt(year_fraction_to_expiry(date(2026, 1, 9), NOW))       # ≈ ±6%: sized to the position
    assert short["prices"][0] == pytest.approx(100 * (1 - half_short)) and short["prices"][-1] == pytest.approx(100 * (1 + half_short))
    assert out["pnl_today"] == out["pnl_eval"]


def test_default_range_fits_a_0dte_butterfly_and_keeps_far_strikes_in_view():
    """A 0DTE iron butterfly around 710: a few dollars around its strikes (±2% floor), not ±20%; a far strike widens it."""
    now = datetime(2026, 12, 11, 13, 40, tzinfo=NY)
    exp = date(2026, 12, 11)
    fly = [Leg("option", 1, "C", 712, exp, 0.32, 0.234), Leg("option", -1, "C", 710, exp, 0.94, 0.225),
           Leg("option", -1, "P", 710, exp, 1.40, 0.279), Leg("option", 1, "P", 708, exp, 0.61, 0.282)]
    lo, hi = payoff.default_range(fly, 709.82, now, 0.0, None)
    assert (lo, hi) == (pytest.approx(709.82 * 0.98), pytest.approx(709.82 * 1.02))
    far = payoff.default_range([*fly, Leg("option", 1, "P", 650, exp, 0.01, 0.6)], 709.82, now, 0.0, None)
    assert far[0] < 650 < 709.82 < far[1]
    assert payoff.default_range([], 100.0, now, 0.0, 0.3) == (pytest.approx(80.0), pytest.approx(120.0))   # stock only


def test_synthetic_long_against_a_short_call_has_a_capped_loss():
    """+C / −P at a later expiry with a short call and a long put expiring first: net flat on the upside. With a
    dividend yield the later call is worth S·e^(−qT), a slightly negative far slope that must not read as unlimited."""
    near, far = NOW.date() + timedelta(days=1), NOW.date() + timedelta(days=12)
    legs = [Leg("option", 1, "C", 100, far, 3.0, 0.22), Leg("option", -1, "P", 100, far, 2.9, 0.21),
            Leg("option", -1, "C", 102, near, 0.1, 0.13), Leg("option", 1, "P", 98, near, 0.15, 0.13)]
    out = payoff.calculate(legs, 100.0, NOW, 0.04, 0.012)
    assert out["max_loss"] is not None and out["max_profit"] is not None
    assert out["max_loss"] == pytest.approx(-min(out["pnl_expiry"]), rel=0.05)      # the floor the long put gives
    assert upside_shares(legs) == 0 and upside_shares(legs[:1]) == 100
    assert payoff.calculate(legs[:3], 100.0, NOW, 0.04, 0.012)["max_loss"] is not None   # downside ends at zero


def test_naked_short_call_unlimited_loss():
    legs = [Leg("option", -1, "C", 110, E1, 1.5, 0.3)]
    out = payoff.calculate(legs, 100.0, NOW, R, Q)
    assert out["max_loss"] is None and out["max_profit"] == pytest.approx(150.0)
    assert out["breakevens"] == pytest.approx([111.5])
    assert out["ev_hv"] is None  # no HV supplied
    assert out["greeks"]["delta"] == pytest.approx(-100 * bs.delta(100, 110, year_fraction_to_expiry(E1, NOW), R, Q, 0.3, "C"))


def test_vertical_extrema_exact_even_off_grid():
    legs = [Leg("option", 1, "C", 101.3, E1, 3.0, 0.3), Leg("option", -1, "C", 104.7, E1, 1.4, 0.3)]
    out = payoff.calculate(legs, 100.0, NOW, R, Q, points=7)
    assert out["max_profit"] == pytest.approx((3.4 - 1.6) * 100)
    assert out["max_loss"] == pytest.approx(160.0)
    assert out["breakevens"] == pytest.approx([102.9])


def test_calendar_expiry_curve_values_back_leg_with_bsm():
    legs = [Leg("option", -1, "C", 100, E1, 3.0, 0.30), Leg("option", 1, "C", 100, E2, 4.5, 0.28)]
    out = payoff.calculate(legs, 100.0, NOW, R, Q, iv_shift=0.02, price_range=(90, 110), points=5)
    assert out["expiry_used"] == E1
    tb = year_fraction_to_expiry(E2, datetime(2026, 2, 4, 16, 0, tzinfo=NY))
    at100 = 100 * bs.price(100, 100, tb, R, Q, 0.30, "C") - 150.0
    assert out["prices"][2] == 100 and out["pnl_expiry"][2] == pytest.approx(at100)
    assert out["max_loss"] == pytest.approx(150.0, rel=0.02)   # both legs → 0 or parity far away
    assert out["max_profit"] == pytest.approx(at100, rel=1e-6)
    assert len(out["breakevens"]) == 2


def test_stock_and_eval_date():
    legs = [Leg("stock", 100, price=100.0), Leg("option", -1, "C", 105, E1, 2.0, 0.3)]
    out = payoff.calculate(legs, 100.0, NOW, R, Q, eval_date=date(2026, 1, 20), price_range=(80, 120), points=41)
    assert out["max_profit"] == pytest.approx(700.0) and out["max_loss"] == pytest.approx(9800.0, rel=1e-6)
    assert out["breakevens"] == pytest.approx([98.0])
    at = datetime(2026, 1, 20, 16, 0, tzinfo=NY)
    i = out["prices"].index(100.0)
    exp = 100 * 100 - 100 * bs.price(100, 105, year_fraction_to_expiry(E1, at), R, Q, 0.3, "C") - (10000 - 200)
    assert out["pnl_eval"][i] == pytest.approx(exp)
    assert out["greeks"]["delta"] < 100
    assert out["legs"][0]["kind"] == "stock" and out["legs"][1]["price"] == 2.0
