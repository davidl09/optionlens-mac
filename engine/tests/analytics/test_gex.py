"""Dealer gamma exposure (analytics.gex): per-contract formula and signs, walls, the gamma flip and expiry sets."""
from datetime import date, datetime

import numpy as np
import pytest

from optionlens.analytics import bs, gex
from optionlens.analytics.calendar import NY
from optionlens.analytics.chain import ChainArrays

from .helpers import contract, given_ivs

NOW = datetime(2026, 1, 7, 16, 0, tzinfo=NY)    # a Wednesday close
EXP = date(2026, 2, 20)


def test_contract_gex_formula_and_dealer_signs():
    g = gex.contract_gex([0.02, 0.02], [1000, 1000], 100.0, [True, False])
    assert g.tolist() == pytest.approx([0.02 * 1000 * 100 * 100**2 * 0.01, -200_000.0])


def test_by_strike_and_walls():
    k = gex.by_strike([90, 100, 100, 110, 120], [False, True, False, True, True],
                      [-50.0, 30.0, -80.0, 70.0, 10.0], [5, 3, 8, 7, 1])
    assert k["strike"].tolist() == [90, 100, 110, 120]
    assert k["call_gex"].tolist() == [0, 30, 70, 10] and k["put_gex"].tolist() == [-50, -80, 0, 0]
    assert k["net_gex"].tolist() == [-50, -50, 70, 10] and k["put_oi"].tolist() == [5, 8, 0, 0]
    assert gex.walls(k["call_gex"], k["put_gex"], rule="largest") == (2, 1)
    assert gex.walls([0.0, 0.0], [0.0, 0.0], rule="largest") == (None, None)


def test_side_walls_are_resistance_above_and_support_below_spot():
    """Default rule: the call wall is the largest call GEX at or above spot, the put wall the largest put GEX at or
    below it — even when a bigger one sits on the other side (e.g. in-the-money calls after a sell-off)."""
    strike = [90.0, 100.0, 105.0, 110.0, 120.0]
    call = [0.0, 90.0, 20.0, 40.0, 10.0]          # largest call strike (100) is BELOW spot 104
    put = [-10.0, -30.0, -5.0, -80.0, 0.0]        # largest put strike (110) is ABOVE spot
    assert gex.walls(call, put, strike, 104.0, "largest") == (1, 3)
    assert gex.walls(call, put, strike, 104.0, "sides") == (3, 1)    # 110 call (resistance), 100 put (support)
    assert gex.walls(call, put, strike, 100.0, "sides") == (1, 1)    # a strike AT spot counts for both
    assert gex.walls([5.0], [-5.0], [90.0], 104.0, "sides") == (None, 0)   # no call strike at/above spot
    with pytest.raises(ValueError):
        gex.walls(call, put, strike, 104.0, "nearest")


def test_gamma_flip_interpolates_the_crossing_nearest_spot():
    x = np.array([90.0, 95.0, 100.0, 105.0, 110.0])
    assert gex.gamma_flip(100.0, x, x - 97.0) == pytest.approx(97.0)
    assert gex.gamma_flip(100.0, x, np.array([1, -1, -1, 1, 1.0])) == pytest.approx(102.5)   # 92.5 is farther
    assert gex.gamma_flip(100.0, x, np.ones(5)) is None


def _chain(rows, spot=100.0):
    return given_ivs(ChainArrays.from_contracts(rows, spot, NOW, symbol="TEST"), rows)


def test_exposure_on_a_synthetic_chain_with_a_known_crossing():
    # a put wall below spot and a call wall above: net GEX < 0 below the flip, > 0 above it
    ca = _chain([contract(EXP, 90, "P", 1.0, 1.1, iv=0.3, oi=1000), contract(EXP, 95, "P", 1.5, 1.6, iv=0.3, oi=200),
                 contract(EXP, 110, "C", 1.0, 1.1, iv=0.3, oi=1000), contract(EXP, 105, "C", 1.5, 1.6, iv=0.3, oi=300)])
    out = gex.exposure(ca, [EXP], 0.15)
    assert out["call_wall"]["strike"] == 110 and out["put_wall"]["strike"] == 90
    assert out["call_wall"]["gex"] > 0 > out["put_wall"]["gex"]
    flip = out["flip"]
    assert 90 < flip < 110 and out["flip_pct"] == pytest.approx(flip / 100 - 1) and out["flip_reason"] is None
    # the profile really crosses zero there (BS gamma at the hypothetical spot)
    t, k, c, oi = ca.t, ca.strike, ca.is_call, ca.oi
    net = lambda s: gex.net_gex_profile([s], k, t, ca.iv, c, oi, ca.r, ca.q)[0]  # noqa: E731
    assert net(flip - 1) < 0 < net(flip + 1)
    assert out["spot_above_flip"] == (100 > flip)
    # bars use each contract's gamma at spot: BS from the IV here (no stored gamma)
    g = bs.gamma(100.0, 110.0, ca.t[k == 110][0], ca.r, ca.q, 0.3)
    row110 = next(r for r in out["strikes"] if r["strike"] == 110)
    assert row110["call_gex"] == pytest.approx(g * 1000 * 100 * 100**2 * 0.01) and row110["call_oi"] == 1000
    assert out["total_net_gex"] == pytest.approx(sum(r["net_gex"] for r in out["strikes"]))


def test_stored_gamma_wins_and_range_limits_only_the_rows():
    ca = _chain([contract(EXP, 100, "C", 2, 2.1, iv=0.3, gamma=0.05, oi=10),
                 contract(EXP, 150, "C", 0.1, 0.2, iv=0.3, gamma=0.001, oi=10)])
    out = gex.exposure(ca, [EXP], 0.15)
    assert [r["strike"] for r in out["strikes"]] == [100]
    assert out["strikes"][0]["call_gex"] == pytest.approx(0.05 * 10 * 100 * 100**2 * 0.01)
    assert out["total_call_gex"] == pytest.approx((0.05 + 0.001) * 10 * 100 * 100**2 * 0.01)   # every strike
    assert len(gex.exposure(ca, [EXP], None)["strikes"]) == 2


def test_no_crossing_reports_a_reason():
    out = gex.exposure(_chain([contract(EXP, 100, "C", 2, 2.1, iv=0.3, oi=50)]), [EXP], None)
    assert out["flip"] is None and out["flip_pct"] is None and "does not change sign" in out["flip_reason"]
    assert out["regime"] == "long_gamma" and out["put_wall"] is None
    empty = gex.exposure(_chain([contract(EXP, 100, "C", 2, 2.1, oi=50)]), [EXP], None)   # no IV, no gamma
    assert empty["flip"] is None and empty["contracts_without_gamma"] == 1 and "no contract" in empty["flip_reason"]


def test_expiry_sets():
    wed = date(2026, 1, 7)
    exps = [date(2026, 1, 7), date(2026, 1, 8), date(2026, 1, 9), date(2026, 1, 16), date(2026, 2, 6), date(2026, 3, 20)]
    assert gex.select_expiries(exps, wed, "all") == exps
    assert gex.select_expiries(exps, wed, "near") == exps[:2]
    assert gex.select_expiries(exps, wed, "week") == exps[:3]
    assert gex.select_expiries(exps, wed, "30d") == exps[:5]
    fri = date(2026, 1, 9)
    assert gex.select_expiries([fri, date(2026, 1, 12), date(2026, 1, 13)], fri, "near") == [fri, date(2026, 1, 12)]
    assert gex.select_expiries(exps, date(2026, 1, 10), "week") == exps[3:4]                 # Saturday: next week's
    with pytest.raises(ValueError):
        gex.select_expiries(exps, wed, "soon")
