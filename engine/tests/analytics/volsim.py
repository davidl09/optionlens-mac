"""Synthetic daily bars for the volatility-forecast tests: a HAR variance process and OHLC bars drawn from it."""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np

COEF = np.array([0.0, 0.30, 0.40, 0.22])     # daily-variance HAR (b0 set from the long-run vol)


def har_variance(n: int, long_run_vol: float, coef=COEF, seed: int = 1, shape: float = 4.0) -> np.ndarray:
    """Daily variances v_t = f_t·ε_t, f_t the HAR forecast of v (E[ε] = 1, Gamma(shape))."""
    rng = np.random.default_rng(seed)
    lr = long_run_vol ** 2 / 252
    b = np.array(coef, dtype=float)
    b[0] = lr * (1 - b[1:].sum())
    v = np.full(n + 22, lr)
    for t in range(22, n + 22):
        f = b[0] + b[1] * v[t - 1] + b[2] * v[t - 5:t].mean() + b[3] * v[t - 22:t].mean()
        v[t] = f * rng.gamma(shape, 1 / shape)
    return v[22:], b


def bars_from_variance(var: np.ndarray, s0: float = 100.0, seed: int = 2, steps: int = 78, overnight: float = 0.2):
    """(dates, open, high, low, close) with daily log-return variance var_t (a share ``overnight`` of it overnight)."""
    rng = np.random.default_rng(seed)
    n = len(var)
    sd = np.sqrt(var)
    gap = rng.standard_normal(n) * sd * np.sqrt(overnight)
    path = np.cumsum(rng.standard_normal((n, steps)) * (sd * np.sqrt((1 - overnight) / steps))[:, None], axis=1)
    path = np.concatenate([np.zeros((n, 1)), path], axis=1)
    ret = gap + path[:, -1]
    close = s0 * np.exp(np.cumsum(ret))
    prev = np.r_[s0, close[:-1]]
    open_ = prev * np.exp(gap)
    high = open_ * np.exp(path.max(axis=1))
    low = open_ * np.exp(path.min(axis=1))
    d0 = date(2020, 1, 1)
    days, d = [], d0
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return days, open_, high, low, close
