"""analytics/vol_forecast.py: the range-based realized variance, HAR-RV, the VRP-corrected IV, the blend, the
fallbacks, events, and the SPY-after-a-spike sanity check (EV (forecast) of a long strangle)."""
from __future__ import annotations

import math

import numpy as np
import pytest

from optionlens.analytics import bs, pricing, signal_stats, vol_forecast as vf

from .volsim import bars_from_variance, har_variance

SQ = math.log(2.0) * 2 - 1


# ----------------------------------------------------------------------------- realized variance
def test_daily_rv_known_values():
    o, h, l, c = [100.0, 99.5, 50.0], [101.0, 102.0, 50.0], [99.0, 98.0, 50.0], [100.0, 101.0, 50.5]
    rv = vf.daily_rv(o, h, l, c)
    assert math.isnan(rv[0])                                              # no previous close
    on, hl, co = math.log(99.5 / 100.0), math.log(102.0 / 98.0), math.log(101.0 / 99.5)
    assert rv[1] == pytest.approx(on ** 2 + 0.5 * hl ** 2 - SQ * co ** 2, rel=1e-12)
    assert rv[2] == pytest.approx(math.log(50.5 / 101.0) ** 2, rel=1e-12)   # no range (H = L): close-to-close²


def test_daily_rv_bad_or_missing_range_falls_back_to_close_to_close():
    o, h, l, c = [10, np.nan, 10.0, 10.0], [10, 11, 10.5, 10.2], [10, 9, 9.8, 9.9], [10, 10.5, 10.6, 10.1]
    rv = vf.daily_rv(o, h, l, c)
    assert rv[1] == pytest.approx(math.log(1.05) ** 2)                    # missing open
    assert rv[2] == pytest.approx(math.log(10.6 / 10.5) ** 2)             # close above the high: inconsistent bar


def test_daily_rv_is_unbiased_on_simulated_bars():
    var = np.full(3000, 0.25 ** 2 / 252)
    d, o, h, l, c = bars_from_variance(var, steps=2000)     # fine steps: a sampled path's range is biased low
    rv = vf.daily_rv(o, h, l, c)
    assert np.nanmean(rv) / var[0] == pytest.approx(1.0, abs=0.05)
    # far less noisy than the squared close-to-close return
    cc = np.diff(np.log(c)) ** 2
    assert np.nanstd(rv[1:]) < 0.6 * np.std(cc)


def test_clean_events_uses_the_median_before():
    rv = np.array([1.0, 2.0, 3.0, 50.0, 2.0])
    out = vf.clean_events(rv, np.array([False, False, False, True, False]))
    assert out[3] == 2.0 and out[4] == 2.0 and rv[3] == 50.0


# ----------------------------------------------------------------------------- HAR
def test_har_recovers_the_coefficients():
    v, b = har_variance(10000, 0.25, seed=11, shape=20.0)
    coef = vf.fit_har(v)
    assert coef[1:] == pytest.approx(b[1:], abs=0.04)
    assert coef[1:].sum() == pytest.approx(b[1:].sum(), abs=0.03)
    assert (coef >= 0).all()


def test_har_needs_history_and_caps_persistence():
    assert vf.fit_har(np.full(100, 1e-4)) is None
    walk = np.exp(np.cumsum(np.random.default_rng(3).normal(0, 0.05, 2000))) * 1e-4   # a unit root
    coef = vf.fit_har(walk)
    assert coef[1:].sum() <= vf.MAX_PERSISTENCE + 1e-12 and coef[0] >= 0


def test_iterated_forecast():
    coef = np.array([1e-6, 0.3, 0.4, 0.2])
    recent = np.linspace(1e-4, 3e-4, vf.MONTH)
    path = vf.har_paths(coef, recent, 3000)[0]
    first = coef[0] + coef[1] * recent[-1] + coef[2] * recent[-5:].mean() + coef[3] * recent.mean()
    assert path[0] == pytest.approx(first)
    buf = np.r_[recent[1:], first]
    assert path[1] == pytest.approx(coef[0] + coef[1] * buf[-1] + coef[2] * buf[-5:].mean() + coef[3] * buf.mean())
    assert path[-1] == pytest.approx(coef[0] / (1 - coef[1:].sum()), rel=1e-4)          # the unconditional mean
    avg = vf.path_average(path, np.array([0.3, 1.0, 2.5, 10.0, 1000.0]))
    assert avg[0] == avg[1] == pytest.approx(path[0] * 252)
    assert avg[2] == pytest.approx((path[0] + path[1] + 0.5 * path[2]) / 2.5 * 252)
    assert avg[3] == pytest.approx(path[:10].mean() * 252)
    assert avg[4] == pytest.approx(path[:1000].mean() * 252)
    assert vf.path_average(path[:400], 1000.0) == pytest.approx((path[:400].sum() + 600 * path[399]) / 1000 * 252)


def test_reversion_average():
    v0, L = 0.33 ** 2, 0.16 ** 2
    a = vf.reversion_average(v0, L, np.array([1e-6, vf.HALF_LIFE, 1e6]))
    assert a[0] == pytest.approx(v0, rel=1e-5) and a[2] == pytest.approx(L, rel=1e-4)
    k = math.log(2) / vf.HALF_LIFE                                 # the mean of L + (v0 − L)·2^(−s/h) over [0, h]
    assert a[1] == pytest.approx(L + (v0 - L) * (1 - 0.5) / (k * vf.HALF_LIFE))


# ----------------------------------------------------------------------------- VRP ratio
def test_vrp_ratio_and_shrinkage():
    fwd = np.full(2000, 0.2 ** 2)
    iv = np.full(2000, 0.26)                                       # IV = 1.3 × the realized vol that followed
    ratio, raw, n_eff = vf.vrp_ratio(vf.log_ratios(iv, fwd), prior=1.1)
    assert math.exp(raw) == pytest.approx(1.3) and n_eff == pytest.approx(2000 / vf.HORIZON)
    assert 1.28 < ratio < 1.3                                      # lots of history: close to its own
    few, _, n_few = vf.vrp_ratio(vf.log_ratios(iv[:42], fwd[:42]), prior=1.1)
    w = n_few / (n_few + vf.K_RATIO)                               # 2 windows against K_RATIO: mostly the prior
    assert few == pytest.approx(math.exp(w * math.log(1.3) + (1 - w) * math.log(1.1)))
    assert vf.vrp_ratio(np.full(10, np.nan), prior=1.1)[0] == 1.1


def test_qlike():
    assert vf.qlike(0.04, 0.04) == 0.0
    assert vf.qlike(0.04, 0.02) > vf.qlike(0.04, 0.08) > 0         # under-forecasting costs more
    assert np.isnan(vf.qlike(0.0, 0.04))


# ----------------------------------------------------------------------------- the fit
def _history(n=1260, seed=5, iv_info=0.5, iv_noise=0.1, ratio=1.2):
    var, _ = har_variance(n, 0.2, seed=seed)
    d, o, h, l, c = bars_from_variance(var, seed=seed + 1, steps=390)
    fwd = vf.forward_mean(var)
    trail = np.r_[np.full(21, np.nan), np.convolve(var, np.ones(22) / 22, "valid") * 252][:n]
    iv = ratio * np.sqrt(iv_info * fwd + (1 - iv_info) * trail) * np.exp(np.random.default_rng(seed).normal(0, iv_noise, n))
    return d, o, h, l, c, iv


def test_blend_weight_and_out_of_sample_improvement():
    d, o, h, l, c, iv = _history()
    f = vf.fit(d, o, h, l, c, iv30=iv)
    g = f.diagnostics
    assert f.forecast.method == vf.HAR_BLEND and 0.0 <= f.forecast.weight <= 1.0 and 0 <= g["weight_raw"] <= 1
    assert g["n_origins"] >= 90 and len(f.loss) == len(f.loss_hv30) == len(f.origins) == g["n_origins"]
    assert f.forecast.ratio == pytest.approx(1.2, abs=0.08)
    # the blend beats HV30 as the forecast, and is no worse than its better component (walk-forward weights)
    assert g["qlike_oos"] < 0.8 * g["qlike_hv30_oos"] and g["rmse_oos"] < g["rmse_hv30_oos"]
    assert g["qlike_oos"] <= 1.1 * min(g["qlike_har_oos"], g["qlike_vrp_oos"])
    # the forecast is the weighted blend of its parts in variance; HAR alone without an IV
    T = np.array([30 / 365, 1.0])
    comp = f.forecast.components(T, np.array([0.25, np.nan]))
    w = f.forecast.weight
    assert f.forecast.variance(T, np.array([0.25, np.nan])) == pytest.approx(
        [w * comp["har"][0] + (1 - w) * comp["vrp"][0], comp["har"][1]])


def test_no_iv_history_uses_the_pooled_prior():
    d, o, h, l, c, _ = _history()
    f = vf.fit(d, o, h, l, c, prior=vf.Prior(ratio=1.3, weight=0.7))
    assert f.forecast.method == vf.HAR_BLEND and f.forecast.weight == 0.7 and f.forecast.ratio == 1.3
    assert f.diagnostics["weight_raw"] is None and f.diagnostics["qlike_oos"] == f.diagnostics["qlike_har_oos"]


def test_params_round_trip():
    d, o, h, l, c, iv = _history(n=600)
    fc = vf.fit(d, o, h, l, c, iv30=iv).forecast
    back = vf.VolForecast.from_params(fc.params())
    T, ivs = np.array([7 / 365, 0.25, 2.0]), np.array([0.2, 0.22, 0.25])
    assert back == fc and back.variance(T, ivs) == pytest.approx(fc.variance(T, ivs))


def test_fallbacks():
    d, o, h, l, c, iv = _history(n=1260)
    rev = vf.fit(d[-120:], o[-120:], h[-120:], l[-120:], c[-120:], iv30=iv[-120:]).forecast
    assert rev.method == vf.REVERSION and rev.half_life == vf.HALF_LIFE
    rv = vf.daily_rv(o[-120:], h[-120:], l[-120:], c[-120:])
    assert rev.v0 == pytest.approx(np.mean(rv[-vf.CURRENT_DAYS:]) * 252)
    T = np.array([1 / 365, 36 / 365, 5.0])
    v = rev.variance(T, np.full(3, 0.3))                           # ignores the IV
    assert v[1] == pytest.approx(vf.reversion_average(rev.v0, rev.long_run, 36 / 365 * 252))
    assert v[2] == pytest.approx(rev.long_run, rel=0.02)
    short = vf.fit(d[-12:], o[-12:], h[-12:], l[-12:], c[-12:]).forecast
    assert short.method == vf.VRP_IV and short.ratio == vf.PRIOR_RATIO
    assert short.variance(np.array([0.1]), np.array([0.23])) == pytest.approx((0.23 / vf.PRIOR_RATIO) ** 2)
    assert np.isnan(short.variance(np.array([0.1]), np.array([np.nan]))[0])
    assert vf.fit([], [], [], [], []).forecast.method == vf.HV30
    assert vf.VolForecast.trailing(0.3).variance(np.array([0.1, 1.0]), np.nan) == pytest.approx([0.09, 0.09])


def test_events_are_cleaned_out_of_the_fit():
    d, o, h, l, c, iv = _history(n=800, seed=9)
    o, c = o.copy(), c.copy()
    ev = np.zeros(len(c), bool)
    ev[-3] = True
    jump = 1.15                                                   # a 15% earnings gap three sessions ago
    o[-3:], h, l, c[-3:] = o[-3:] * jump, h.copy(), l.copy(), c[-3:] * jump
    h[-3:], l[-3:] = h[-3:] * jump, l[-3:] * jump
    raw = vf.fit(d, o, h, l, c, iv30=iv).forecast
    clean = vf.fit(d, o, h, l, c, iv30=iv, event=ev).forecast
    T = np.array([30 / 365])
    assert clean.variance(T, np.nan) < 0.8 * raw.variance(T, np.nan)
    assert max(clean.recent) < 0.01 < max(raw.recent)


def test_event_variance_is_added_on_top_of_the_ex_event_forecast():
    fc = vf.VolForecast(vf.VRP_IV, 0.3, ratio=1.2)
    T, iv, J = np.array([30 / 365, 30 / 365]), np.array([0.40, 0.40]), 0.06 ** 2
    sig, basis, fvol = pricing.hv_distribution(fc, T, iv, np.array([True, False]), J)
    iv_ex = math.sqrt(0.40 ** 2 - J / T[0])                        # the event comes out of the IV first
    assert fvol[0] == pytest.approx(iv_ex / 1.2) and fvol[1] == pytest.approx(0.40 / 1.2)
    assert sig[0] ** 2 * T[0] == pytest.approx((iv_ex / 1.2) ** 2 * T[0] + J)
    assert list(basis) == ["vrp_iv+earnings", "vrp_iv"]
    s2, b2, _ = pricing.hv_distribution(fc, T, iv, np.array([True, False]), None)   # no estimate: withheld
    assert np.isnan(s2[0]) and b2[0] is None and b2[1] == "vrp_iv"


# ----------------------------------------------------------------------------- SPY after a selloff
SPY_IV, SPOT, R, Q = 0.18, 714.0, 0.04, 0.012
T_STRANGLE = 36 / 365                                             # 2026-12-10 → 2027-01-15


def spy_history():
    """3 years of SPY-like bars (HAR variance around 16%), IV30 = 1.2 × a blend of the realized vol that followed and
    the trailing month's, with noise; then a late-November selloff: 20 sessions at 42% and 10 calmer ones at 17%."""
    n = 756
    var, _ = har_variance(n, 0.16, seed=3)
    var[-30:-10] = 0.42 ** 2 / 252
    var[-10:] = 0.17 ** 2 / 252
    d, o, h, l, c = bars_from_variance(var, 600.0, seed=13, steps=390)
    fwd = vf.forward_mean(var)
    trail = np.r_[np.full(21, np.nan), np.convolve(var, np.ones(22) / 22, "valid") * 252][:n]
    iv = 1.2 * np.sqrt(0.3 * fwd + 0.7 * trail) * np.exp(np.random.default_rng(23).normal(0, 0.12, n))
    iv[-30:] = np.nan                                             # not yet known: its forward window is open
    return d, o, h, l, c, iv


def _strangle_edge(forecast: vf.VolForecast) -> tuple[float, float]:
    """(edge = EV (forecast) / max loss, forecast vol) of +1 C 760 / +1 P 675 at a skewed chain (ATM IV 18%)."""
    cost = float(bs.price(SPOT, 760, T_STRANGLE, R, Q, 0.16, "C") + bs.price(SPOT, 675, T_STRANGLE, R, Q, 0.22, "P"))
    T = np.array([T_STRANGLE])
    sig, _, fvol = pricing.hv_distribution(forecast, T, np.array([SPY_IV]), np.array([False]), None)
    out = pricing.linear_profile(np.array([[760.0, 675.0]]), np.array([True, False]), np.array([1.0, 1.0]), 0.0,
                                 np.array([cost]), SPOT, T, np.array([SPY_IV]), R - Q, sigma_hv=sig)
    assert out["max_loss"][0] == pytest.approx(cost) and cost * 100 == pytest.approx(735, abs=5)
    return float(out["ev_hv"][0] / out["max_loss"][0]), float(fvol[0])


def test_spy_after_a_spike():
    d, o, h, l, c, iv = spy_history()
    f = vf.fit(d, o, h, l, c, iv30=iv)
    assert f.forecast.method == vf.HAR_BLEND and f.forecast.hv30 > 0.30          # trailing HV30 still holds the selloff
    before, hv = _strangle_edge(vf.VolForecast.trailing(f.forecast.hv30))
    after, fvol = _strangle_edge(f.forecast)
    assert hv == pytest.approx(f.forecast.hv30)
    assert 0.15 <= fvol <= 0.24                                                  # well below HV30, near the IV
    assert before > 1.0 and after < 0.10                                          # +1xx% → about break-even or worse
    assert f.diagnostics["qlike_oos"] < f.diagnostics["qlike_hv30_oos"]


# ----------------------------------------------------------------------------- scorecard statistic
def test_loss_reduction_stat():
    rng = np.random.default_rng(1)
    base = rng.gamma(2.0, 0.2, 200)
    good = signal_stats.loss_reduction(0.5 * base, base, np.arange(200) // 4)
    assert good["value"] == pytest.approx(0.5) and good["ci"][0] > 0.1 and good["verdict"] == "useful"
    same = signal_stats.loss_reduction(base * rng.uniform(0.9, 1.1, 200), base, np.arange(200) // 4)
    assert same["verdict"] in ("no edge", "weak") and same["ci"][0] < 0.1
    few = signal_stats.loss_reduction(0.5 * base[:10], base[:10], np.arange(10))
    assert few["verdict"] == "insufficient data"
    assert signal_stats.loss_reduction([np.nan], [1.0], [0])["value"] is None
