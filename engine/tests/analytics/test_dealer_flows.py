"""Vanna / charm greeks and exposures, and the dealer hedge flows (analytics/bs.py, analytics/dealer_flows.py)."""
import math
from datetime import date, datetime
from statistics import NormalDist

import numpy as np
import pytest

from optionlens.analytics import bs, dealer_flows as df
from optionlens.analytics.calendar import NY
from optionlens.analytics.event_vol import EventVol

N = NormalDist()


def ref_delta(S, K, T, r, q, s, call):
    """Black-Scholes delta written out independently of analytics/bs.py."""
    d1 = (math.log(S / K) + (r - q + s * s / 2) * T) / (s * math.sqrt(T))
    return math.exp(-q * T) * (N.cdf(d1) if call else N.cdf(d1) - 1)


@pytest.mark.parametrize("K,T,sigma", [(90, 0.02, 0.3), (100, 0.25, 0.2), (115, 1.0, 0.45), (100, 30 / 525600, 0.15)])
@pytest.mark.parametrize("right", ["C", "P"])
def test_vanna_and_charm_match_finite_differences_of_delta(K, T, sigma, right):
    S, r, q, h = 100.0, 0.04, 0.012, 1e-6
    call = right == "C"
    fd_vanna = (ref_delta(S, K, T, r, q, sigma + h, call) - ref_delta(S, K, T, r, q, sigma - h, call)) / (2 * h)
    hT = T * 1e-5
    fd_charm = -(ref_delta(S, K, T + hT, r, q, sigma, call) - ref_delta(S, K, T - hT, r, q, sigma, call)) / (2 * hT)
    assert bs.vanna(S, K, T, r, q, sigma) == pytest.approx(fd_vanna, rel=1e-5, abs=1e-6)
    assert bs.charm(S, K, T, r, q, sigma, right) == pytest.approx(fd_charm, rel=1e-4, abs=1e-6)
    assert bs.gamma(S, K, T, r, q, sigma) == pytest.approx(bs.greeks(S, K, T, r, q, sigma, right)["gamma"])
    assert bs.vanna(S, K, 0.0, r, q, sigma) == 0 and bs.charm(S, K, 0.0, r, q, sigma, right) == 0


S, R, Q = 100.0, 0.0, 0.0


def test_dealers_short_otm_puts_buy_when_iv_drops_and_as_time_passes():
    """Naive model: dealers short 1,000 of the 95 put (30 days, 25% IV). Hand-checked against the written-out delta."""
    K, T, sig, w = 95.0, 30 / 365, 0.25, -1000.0
    d0, d1 = ref_delta(S, K, T, R, Q, sig, False), ref_delta(S, K, T, R, Q, sig - 0.01, False)
    want = -(w * d1 * 100 - w * d0 * 100) * S           # −(Δ dealer shares) × S
    flows = {f["iv_change_pts"]: f["flow"] for f in df.vanna_flows(S, [K], [T], [sig], R, Q, [False], [w])}
    assert flows[-1] == pytest.approx(want, rel=1e-9) and flows[-1] > 0            # IV drop → dealers buy
    assert flows[1] < 0 and flows[-10] > flows[-5] > flows[-1] > 0                  # IV rise → sell; monotonic
    # by hand: d1 = 0.7514 at 25% (put delta −0.2262), 0.7798 at 24% (−0.2178): 0.0084 × 1000 × 100 × $100 ≈ $84k
    assert want == pytest.approx(84_470, rel=0.005)
    # vanna exposure: dealer $-delta change per 1-pt drop ≈ the negative of that flow (linear vs full revaluation)
    vx = df.vanna_exposure(S, [K], [T], [sig], R, Q, [w])[0]
    assert vx == pytest.approx(-want, rel=0.05)
    # charm: the put's delta decays toward 0 → the short put's long delta shrinks → dealers buy back their hedge
    cx = df.charm_exposure(S, [K], [T], [sig], R, Q, [False], [w])[0]
    assert cx < 0
    _, cum = df.charm_path(S, [K], [T], [sig], R, Q, [False], [w], 1 / 365, 1 / 365 / 24)
    assert cum[-1] > 0


def test_dealers_long_otm_calls_buy_on_iv_drop_short_calls_sell():
    K, T, sig = 105.0, 30 / 365, 0.25
    long_, short = (df.vanna_flows(S, [K], [T], [sig], R, Q, [True], [w], (-1,))[0]["flow"] for w in (1000.0, -1000.0))
    assert long_ > 0 and short == pytest.approx(-long_)


def test_charm_flow_integration_matches_a_fine_numeric_reference():
    """Path total = ∫ −charm exposure dt over the horizon, by a fine trapezoid of the analytic charm."""
    K = np.array([95.0, 100.0, 104.0, 110.0])
    T = np.array([2 / 365, 5 / 365, 9 / 365, 30 / 365])
    iv = np.array([0.30, 0.22, 0.25, 0.28])
    call = np.array([False, True, True, False])
    w = np.array([-500.0, 800.0, -300.0, 1200.0])
    horizon = 6.5 / (365 * 24)
    elapsed, cum = df.charm_path(S, K, T, iv, R, Q, call, w, horizon, 5 / (365 * 24 * 60))
    assert elapsed[0] == 0 and elapsed[-1] == pytest.approx(horizon) and len(elapsed) == 79
    grid = np.linspace(0, horizon, 20001)
    rate = np.array([(w * np.asarray(bs.charm(S, K, T - e, R, Q, iv, call)) * 100).sum() for e in grid])
    ref = -np.trapezoid(rate, grid) * S
    assert cum[-1] == pytest.approx(ref, rel=1e-6)


def test_charm_path_of_a_0dte_contract_ends_at_its_intrinsic_delta():
    """0DTE: t is the minutes to the close; at the close an OTM call's delta is 0."""
    T = 90 / 525600                                     # 90 minutes left
    _, cum = df.charm_path(S, [101.0], [T], [0.2], R, Q, [True], [1000.0], T, 5 / 525600)
    d0 = ref_delta(S, 101.0, T, R, Q, 0.2, True)
    assert cum[-1] == pytest.approx(-(0 - 1000 * d0 * 100) * S)


def test_event_vanna_flow_short_puts_buy_when_the_event_variance_leaves():
    ev = EventVol(reaction=date(2026, 12, 16), variance=0.0004, base_iv=0.15, method="pre_event",
                  expiries=(date(2026, 12, 11), date(2026, 12, 18)), instant=datetime(2026, 12, 16, 14, 0, tzinfo=NY))
    T, until = 9 / 365, 7 / 365
    flow = df.event_vanna_flow(S, [96.0], [T], [0.2], R, Q, [False], [-1000.0], ev, until)
    assert flow > 0
    assert df.event_vanna_flow(S, [96.0], [5 / 365], [0.2], R, Q, [False], [-1000.0], ev, until) == 0   # expired first
    after = df.iv_after_event(0.2, T, ev)
    assert after == pytest.approx(math.sqrt(0.2 ** 2 - 0.0004 / T))
