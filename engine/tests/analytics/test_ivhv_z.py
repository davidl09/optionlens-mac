"""The IV/HV richness z-score (vol.iv_hv_zscore) on synthetic series with a known mean and std."""
from datetime import date, timedelta

import numpy as np
import pytest

from optionlens.analytics import vol


def _bars(n: int, seed: int = 3):
    rng = np.random.default_rng(seed)
    closes = 100 * np.exp(np.concatenate([[0], np.cumsum(rng.normal(0, 0.015, n - 1))]))
    dates = [date(2025, 1, 1) + timedelta(days=i) for i in range(n)]
    return dates, closes


def _iv_for(ratios, dates, closes):
    """IV30 = ratio × HV20 on the last len(ratios) bar dates (so each day's IV/HV is the given ratio)."""
    hv = vol.hv_series(closes, vol.IV_HV_DAYS)
    k = len(ratios)
    return dates[-k:], np.asarray(ratios) * hv[-k:]


def test_ratio_helper_scalar_and_array():
    assert vol.iv_over_hv(0.3, 0.2) == pytest.approx(1.5)
    assert vol.iv_over_hv(None, 0.2) is None and vol.iv_over_hv(0.3, 0.0) is None
    np.testing.assert_allclose(vol.iv_over_hv(np.array([0.3, 0.1, np.nan]), np.array([0.0, 0.2, 0.1])),
                               [np.nan, 0.5, np.nan])


def test_zscore_matches_the_known_mean_and_std():
    dates, closes = _bars(400)
    ratios = np.tile([1.0, 1.2], 125).tolist() + [1.5]              # 251 paired days, today 1.5
    ivd, iv = _iv_for(ratios, dates, closes)
    z = vol.iv_hv_zscore(ivd, iv, dates, closes)
    hist = np.array(ratios)
    assert z["n"] == 251 and z["window"] == 252 and z["min_obs"] == 60 and z["reason"] is None
    assert z["ratio"] == pytest.approx(1.5)
    assert z["mean"] == pytest.approx(hist.mean()) and z["std"] == pytest.approx(hist.std(ddof=1))
    assert z["z"] == pytest.approx((1.5 - hist.mean()) / hist.std(ddof=1))


def test_window_is_the_last_252_sessions():
    dates, closes = _bars(600)
    ratios = [5.0] * 100 + np.tile([1.0, 1.2], 126).tolist()        # the old 5.0s fall outside the window
    ivd, iv = _iv_for(ratios, dates, closes)
    z = vol.iv_hv_zscore(ivd, iv, dates, closes)
    assert z["n"] == 252 and z["mean"] == pytest.approx(1.1)


def test_null_with_reason_below_60_paired_days():
    dates, closes = _bars(300)
    ivd, iv = _iv_for([1.1, 1.3] * 29 + [1.2], dates, closes)       # 59 days
    z = vol.iv_hv_zscore(ivd, iv, dates, closes)
    assert z["z"] is None and z["n"] == 59 and z["reason"] == "needs 60 days of IV history, has 59"
    assert z["ratio"] == pytest.approx(1.2)                          # the ratio itself is still shown


def test_missing_iv_days_do_not_pair_and_a_flat_history_has_no_z():
    dates, closes = _bars(300)
    ivd, iv = _iv_for([1.0] * 100, dates, closes)
    iv = iv.astype(float)
    iv[::2] = np.nan                                                 # 50 stored values: too few
    assert vol.iv_hv_zscore(ivd, iv, dates, closes)["n"] == 50
    flat = vol.iv_hv_zscore(*_iv_for([1.0] * 100, dates, closes), dates, closes)
    assert flat["z"] is None and flat["reason"] == "IV/HV has not varied over the window"
