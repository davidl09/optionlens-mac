"""The volatility forecast behind EV (forecast): the expected average variance from now to a horizon T, so each
expiry gets its own forecast. Pure numpy (scipy's NNLS); fitting and caching live in services/vol_forecast.py.

Daily realized variance (``daily_rv``)
    Garman–Klass with the overnight gap (the daily Yang–Zhang/GK extension):
        rv_t = ln(O_t/C_{t−1})² + ½·ln(H_t/L_t)² − (2·ln2 − 1)·ln(C_t/O_t)²
    The overnight term carries weekend and holiday gaps, so rv_t estimates the close-to-close variance (HV30's unit).
    A bar without a usable range (missing O/H/L, H ≤ L, O or C outside [L, H]) takes the squared close-to-close
    return. Earnings reaction days are replaced by the median rv of the 22 sessions before them (``clean_events``):
    the event's variance is added separately (pricing.hv_distribution, the market-implied J), never twice.

HAR-RV (Corsi 2009) in variance form
    rv_{t+1} = b0 + bd·rv_t + bw·mean(rv_{t−4..t}) + bm·mean(rv_{t−21..t}) + ε, fitted per symbol on the latest
    FIT_WINDOW sessions by non-negative least squares (every coefficient ≥ 0, so every forecast is positive), with the
    persistence bd + bw + bm capped at MAX_PERSISTENCE (b0 reset to keep the sample mean). The variance form is linear,
    so iterating the recursion to the horizon gives the exact expected average variance an option pays on (a log-HAR
    forecasts the median, not the mean, and needs a bias correction).

VRP-corrected IV
    ratio = the symbol's median IV30 / realized vol over the next HORIZON sessions (from stored IV30 history and the
    cleaned rv; log-median), shrunk toward a pooled ratio with weight n_eff / (n_eff + K_RATIO) (n_eff = pairs /
    HORIZON: non-overlapping windows). Forecast = (ATM IV of the horizon, ex-event) / ratio.

Blend
    variance = w·HAR + (1 − w)·VRP-IV. w on a grid over [0, 1] minimising out-of-sample QLIKE on rolling origins
    (every ORIGIN_STEP sessions over the latest OOS_SPAN; HAR refitted at each origin, ratios from earlier windows
    only), shrunk toward a pooled w with weight n_eff / (n_eff + K_WEIGHT). Without an IV for the horizon: HAR alone.

Fallback (fewer than MIN_HAR sessions)
    "reversion": exponential mean reversion from the current realized variance (mean rv of the last 10 sessions) to
    the long-run one (median of the rolling 21-session realized variance over the last year) with a half-life of
    HALF_LIFE sessions; with fewer than MIN_REVERSION sessions, "vrp_iv" (the IV over the pooled ratio); else
    "hv30" (trailing HV30, the forecast of a chain without a fit).

QLIKE(x, f) = x/f − ln(x/f) − 1 on variances (Patton 2011: robust to noise in the realized proxy).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from typing import Sequence

import numpy as np
from scipy.optimize import nnls

HAR_BLEND, VRP_IV, REVERSION, HV30 = "har_blend", "vrp_iv", "reversion", "hv30"
METHODS = (HAR_BLEND, VRP_IV, REVERSION, HV30)

DAYS = 252                 # trading sessions per year (annualisation; horizon T years → T·DAYS sessions)
WEEK, MONTH = 5, 22        # HAR components
MIN_HAR = 250              # cleaned sessions needed for a HAR fit
MIN_REVERSION = 30         # sessions needed for the reversion fallback
FIT_WINDOW = 1260          # latest sessions a HAR fit uses (5 years)
MAX_PERSISTENCE = 0.995
HORIZON = 21               # evaluation horizon: ~30 calendar days (IV30's)
ORIGIN_STEP = 5
OOS_SPAN = 504             # rolling origins over the latest 2 years
HALF_LIFE = 15.0           # sessions (reversion fallback)
CURRENT_DAYS = 10          # the reversion's "current" realized variance: mean rv of the last 10 sessions
K_RATIO = 6.0              # prior weight of the pooled ratio, in non-overlapping windows
K_WEIGHT = 6.0             # prior weight of the pooled w, in non-overlapping windows
PRIOR_RATIO = 1.15         # pooled IV30 / forward realized vol before any universe fit
PRIOR_WEIGHT = 0.5         # pooled w before any universe fit
W_GRID = np.linspace(0.0, 1.0, 21)
MAX_STEPS = 756            # the HAR path is iterated this far; beyond, its last value continues
MIN_VAR = 1e-6             # annualised variance floor (0.1 vol points)
EVENT_MEDIAN_DAYS = MONTH  # clean_events: an event day takes the median of this many sessions before it


# ============================================================================ realized variance
def daily_rv(open_, high, low, close) -> np.ndarray:
    """Daily realized variance per bar (module doc); NaN for the first bar and bars without a close."""
    o, h, l, c = (np.asarray(x, dtype=float) for x in (open_, high, low, close))
    prev = np.r_[np.nan, c[:-1]]
    with np.errstate(divide="ignore", invalid="ignore"):
        on, hl, co, cc = np.log(o / prev), np.log(h / l), np.log(c / o), np.log(c / prev)
        gk = on * on + 0.5 * hl * hl - (2.0 * math.log(2.0) - 1.0) * co * co
        ranged = np.isfinite(gk) & (h > l) & (o <= h) & (o >= l) & (c <= h) & (c >= l)
    return np.where(ranged, gk, cc * cc)


def clean_events(rv: np.ndarray, event: np.ndarray) -> np.ndarray:
    """rv with each event day (bool mask) replaced by the median rv of the EVENT_MEDIAN_DAYS sessions before it."""
    out = np.array(rv, dtype=float)
    for i in np.nonzero(np.asarray(event, dtype=bool))[0]:
        w = out[max(0, i - EVENT_MEDIAN_DAYS):i]
        w = w[np.isfinite(w)]
        out[i] = float(np.median(w)) if len(w) else np.nan
    return out


def _trailing_mean(x: np.ndarray, n: int) -> np.ndarray:
    """Mean of x[t−n+1..t] at t (NaN for t < n − 1)."""
    c = np.r_[0.0, np.cumsum(x)]
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        out[n - 1:] = (c[n:] - c[:-n]) / n
    return out


def forward_mean(rv: np.ndarray, h: int = HORIZON) -> np.ndarray:
    """Mean rv over the next h sessions (t+1..t+h) at t, annualised; NaN where the future is unknown."""
    c = np.r_[0.0, np.cumsum(rv)]
    out = np.full(len(rv), np.nan)
    if len(rv) > h:
        out[:len(rv) - h] = (c[h + 1:] - c[1:len(rv) - h + 1]) / h * DAYS
    return out


def hv30_variance(close) -> np.ndarray:
    """Trailing HV30² (close-to-close, ddof 1) at each bar: the baseline forecast."""
    c = np.asarray(close, dtype=float)
    out = np.full(len(c), np.nan)
    if len(c) < 31:
        return out
    r = np.diff(np.log(c))
    win = np.lib.stride_tricks.sliding_window_view(r, 30)
    out[30:] = np.var(win, axis=1, ddof=1) * DAYS
    return out


def qlike(real, fc) -> np.ndarray:
    """QLIKE loss of a variance forecast against the realized variance (NaN where either is not positive)."""
    x, f = np.asarray(real, dtype=float), np.asarray(fc, dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        q = x / f
        return np.where((x > 0) & (f > 0), q - np.log(q) - 1.0, np.nan)


# ============================================================================ HAR
def har_regressors(rv: np.ndarray) -> np.ndarray:
    """(n, 3): rv_t, its 5- and 22-session means (NaN rows before session 22)."""
    rv = np.asarray(rv, dtype=float)
    return np.column_stack([rv, _trailing_mean(rv, WEEK), _trailing_mean(rv, MONTH)])


def fit_har(rv: np.ndarray) -> np.ndarray | None:
    """[b0, bd, bw, bm] by NNLS of rv_{t+1} on [1, regressors_t] (module doc); None below MIN_HAR rows."""
    rv = np.asarray(rv, dtype=float)
    X, y = har_regressors(rv)[:-1], rv[1:]
    ok = np.isfinite(X).all(axis=1) & np.isfinite(y)
    if ok.sum() < MIN_HAR - MONTH:
        return None
    X, y = X[ok], y[ok]
    scale = float(y.mean())
    if not scale > 0:
        return None
    A = np.column_stack([np.ones(len(y)), X / scale])
    coef, _ = nnls(A, y / scale)
    coef[0] *= scale
    p = coef[1:].sum()
    if p > MAX_PERSISTENCE:
        coef[1:] *= MAX_PERSISTENCE / p
        coef[0] = float(y.mean() - X.mean(axis=0) @ coef[1:])
        coef[0] = max(coef[0], 0.0)
    return coef


def har_paths(coef: np.ndarray, recent: np.ndarray, steps: int) -> np.ndarray:
    """Iterated HAR forecasts of rv_{t+1..t+steps} (daily variance), vectorised over k fits: coef (k, 4),
    recent (k, MONTH) the last MONTH rv of each → (k, steps)."""
    coef, buf = np.atleast_2d(coef), np.atleast_2d(np.asarray(recent, dtype=float)).copy()
    out = np.empty((buf.shape[0], steps))
    for s in range(steps):
        f = coef[:, 0] + coef[:, 1] * buf[:, -1] + coef[:, 2] * buf[:, -WEEK:].mean(axis=1) + coef[:, 3] * buf.mean(axis=1)
        out[:, s] = f
        buf = np.concatenate([buf[:, 1:], f[:, None]], axis=1)
    return out


def path_average(path: np.ndarray, h) -> np.ndarray:
    """Annualised mean of a daily-variance path over its first h sessions (h fractional; ≥ 1 session's worth below
    one; beyond the path, its last value continues)."""
    h = np.maximum(np.asarray(h, dtype=float), 1e-9)
    cum = np.r_[0.0, np.cumsum(path)]
    n = len(path)
    within = np.interp(np.minimum(h, n), np.arange(n + 1), cum)
    total = within + np.maximum(h - n, 0.0) * path[-1]
    return np.where(h < 1.0, path[0], total / np.maximum(h, 1.0)) * DAYS


def reversion_average(v0: float, long_run: float, h, half_life: float = HALF_LIFE) -> np.ndarray:
    """Mean of v(k) = L + (v0 − L)·2^(−k/half_life) over the next h sessions (annualised variances)."""
    h = np.maximum(np.asarray(h, dtype=float), 1e-9)
    k = math.log(2.0) / half_life
    return long_run + (v0 - long_run) * (1.0 - np.exp(-k * h)) / (k * h)


# ============================================================================ VRP ratio and shrinkage
def shrink(raw: float | None, n_eff: float, prior: float, k: float) -> float:
    """(n_eff·raw + k·prior) / (n_eff + k); the prior when there is no raw estimate."""
    if raw is None or not math.isfinite(raw) or n_eff <= 0:
        return prior
    return (n_eff * raw + k * prior) / (n_eff + k)


def log_ratios(iv30: np.ndarray, fwd_var: np.ndarray) -> np.ndarray:
    """ln(IV30_t / realized vol over the next HORIZON sessions) per session (NaN where unknown)."""
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where((iv30 > 0) & (fwd_var > 0), np.log(iv30) - 0.5 * np.log(fwd_var), np.nan)


def vrp_ratio(lr: np.ndarray, prior: float) -> tuple[float, float | None, float]:
    """(shrunk ratio, raw log-median or None, n_eff) from per-session log ratios."""
    v = lr[np.isfinite(lr)]
    raw = float(np.median(v)) if len(v) else None
    n_eff = len(v) / HORIZON
    return float(math.exp(shrink(raw, n_eff, math.log(prior), K_RATIO))), raw, n_eff


# ============================================================================ the runtime forecast
@dataclass(frozen=True)
class VolForecast:
    """A symbol's fitted forecast (params as stored by services/vol_forecast.py). variance(T, iv) per horizon."""
    method: str
    hv30: float | None = None
    asof: date | None = None
    coef: tuple[float, ...] | None = None        # HAR [b0, bd, bw, bm] (daily variance units)
    recent: tuple[float, ...] | None = None      # the last MONTH cleaned rv (daily variance)
    weight: float = PRIOR_WEIGHT                 # w on HAR in the blend
    ratio: float = PRIOR_RATIO                   # IV / forward realized vol
    v0: float | None = None                      # reversion: current realized variance (annualised)
    long_run: float | None = None                # long-run realized variance (annualised)
    half_life: float = HALF_LIFE

    @classmethod
    def trailing(cls, hv30: float | None) -> "VolForecast":
        """HV30 at every horizon (a chain without a fit)."""
        return cls(HV30, hv30)

    @classmethod
    def from_params(cls, p: dict) -> "VolForecast":
        return cls(method=p["method"], hv30=p.get("hv30"), asof=p.get("asof"),
                   coef=tuple(p["coef"]) if p.get("coef") else None,
                   recent=tuple(p["recent"]) if p.get("recent") else None,
                   weight=float(p.get("weight", PRIOR_WEIGHT)), ratio=float(p.get("ratio", PRIOR_RATIO)),
                   v0=p.get("v0"), long_run=p.get("long_run"), half_life=float(p.get("half_life", HALF_LIFE)))

    def params(self) -> dict:
        return {"method": self.method, "hv30": self.hv30, "asof": self.asof, "coef": list(self.coef or []) or None,
                "recent": list(self.recent or []) or None, "weight": self.weight, "ratio": self.ratio,
                "v0": self.v0, "long_run": self.long_run, "half_life": self.half_life}

    @cached_property
    def _path(self) -> np.ndarray:
        return har_paths(np.array(self.coef), np.array(self.recent), MAX_STEPS)[0]

    def components(self, T, iv) -> dict[str, np.ndarray]:
        """Per horizon: har, vrp (annualised variances; NaN where not part of the method) and the weight on har."""
        T = np.asarray(T, dtype=float)
        iv = np.broadcast_to(np.asarray(iv, dtype=float), T.shape)
        h = T * DAYS
        with np.errstate(divide="ignore", invalid="ignore"):
            vrp = np.where(np.isfinite(iv) & (iv > 0), (iv / self.ratio) ** 2, np.nan)
        nan = np.full(T.shape, np.nan)
        if self.method == HAR_BLEND:
            har = path_average(self._path, h)
            return {"har": har, "vrp": vrp, "weight": np.where(np.isfinite(vrp), self.weight, 1.0)}
        if self.method == VRP_IV:
            return {"har": nan, "vrp": vrp, "weight": np.zeros(T.shape)}
        return {"har": nan, "vrp": nan, "weight": nan}

    def variance(self, T, iv) -> np.ndarray:
        """Annualised expected average variance to each horizon T (years), given the ATM IV of that horizon
        (ex-event; NaN where unknown). NaN where the forecast cannot be made."""
        T = np.asarray(T, dtype=float)
        if self.method == HV30:
            return np.full(T.shape, np.nan if self.hv30 is None else self.hv30 * self.hv30)
        if self.method == REVERSION:
            v = reversion_average(self.v0, self.long_run, T * DAYS, self.half_life)
        else:
            c = self.components(T, iv)
            w = c["weight"]
            v = np.where(w >= 1.0, c["har"], w * np.nan_to_num(c["har"]) + (1.0 - w) * c["vrp"]) \
                if self.method == HAR_BLEND else c["vrp"]
        return np.where(np.isfinite(v), np.maximum(v, MIN_VAR), np.nan)


# ============================================================================ fitting
@dataclass(frozen=True)
class Prior:
    """Pooled values the symbol's estimates shrink toward (the universe's medians, services/vol_forecast.py)."""
    ratio: float = PRIOR_RATIO
    weight: float = PRIOR_WEIGHT


@dataclass(frozen=True)
class Fit:
    forecast: VolForecast
    diagnostics: dict              # JSON-able: n, method, in/out-of-sample QLIKE and RMSE vs HV30, raw estimates
    origins: list[date]            # rolling-origin dates of the out-of-sample losses
    loss: np.ndarray               # QLIKE of the forecast at each origin
    loss_hv30: np.ndarray          # QLIKE of HV30-as-forecast at each origin


def _rmse_vol(real: np.ndarray, fc: np.ndarray) -> float | None:
    ok = np.isfinite(real) & np.isfinite(fc) & (real > 0) & (fc > 0)
    return float(np.sqrt(np.mean((np.sqrt(real[ok]) - np.sqrt(fc[ok])) ** 2))) if ok.any() else None


def _mean(x: np.ndarray) -> float | None:
    x = x[np.isfinite(x)]
    return float(x.mean()) if len(x) else None


def _walk_forward_weight(L: np.ndarray, prior: float) -> np.ndarray:
    """Per origin, the grid w minimising the QLIKE (L: (n, grid)) of origins whose target window had ended by then
    (≥ HORIZON sessions earlier), shrunk toward ``prior``."""
    gap = -(-HORIZON // ORIGIN_STEP)
    cum = np.cumsum(np.nan_to_num(L), axis=0)
    out = np.full(len(L), prior)
    for i in range(gap, len(L)):
        n = i - gap + 1
        raw = float(W_GRID[np.argmin(cum[i - gap])])
        out[i] = shrink(raw, n * ORIGIN_STEP / HORIZON, prior, K_WEIGHT)
    return out


def fit(dates: Sequence[date], open_, high, low, close, iv30=None, event=None, prior: Prior = Prior()) -> Fit:
    """Fit a symbol's forecast from its daily bars (ascending), IV30 per bar (NaN where unknown) and earnings
    reaction days (bool per bar). Module doc for the models; diagnostics compare the out-of-sample forecast with
    HV30-as-forecast on rolling origins (21-session realized variance targets)."""
    dates = list(dates)
    close = np.asarray(close, dtype=float)
    n = len(close)
    iv30 = np.full(n, np.nan) if iv30 is None else np.asarray(iv30, dtype=float)
    event = np.zeros(n, bool) if event is None else np.asarray(event, dtype=bool)
    rv = clean_events(daily_rv(open_, high, low, close), event)
    rv = np.where(np.isfinite(rv), np.maximum(rv, 1e-12), np.nan)
    first = int(np.argmax(np.isfinite(rv))) if np.isfinite(rv).any() else n
    rv, close_c, iv_c, d_c = rv[first:], close[first:], iv30[first:], dates[first:]
    m = len(rv)
    hv = hv30_variance(close)[first:]
    hv30_now = float(math.sqrt(hv[-1])) if m and np.isfinite(hv[-1]) else None
    fwd = forward_mean(rv)
    lr = log_ratios(iv_c, fwd)
    ratio, raw_lr, n_ratio = vrp_ratio(lr, prior.ratio)
    asof = d_c[-1] if m else None
    diag = {"n": int(m), "n_iv": int(np.isfinite(iv_c).sum()), "ratio_raw": None if raw_lr is None else math.exp(raw_lr),
            "ratio_n_eff": n_ratio, "ratio": ratio, "prior_ratio": prior.ratio, "prior_weight": prior.weight,
            "n_origins": 0, "qlike_oos": None, "qlike_hv30_oos": None, "rmse_oos": None, "rmse_hv30_oos": None,
            "qlike_har_oos": None, "qlike_vrp_oos": None, "qlike_is": None, "rmse_is": None,
            "weight_raw": None, "weight_n_eff": 0.0}
    empty = np.zeros(0)
    if m < MIN_HAR or not np.isfinite(rv[-MONTH:]).all():
        if m >= MIN_REVERSION and np.isfinite(rv[-CURRENT_DAYS:]).all():
            v0 = float(np.mean(rv[-CURRENT_DAYS:]) * DAYS)
            roll = _trailing_mean(np.nan_to_num(rv), HORIZON)[-DAYS:] * DAYS
            long_run = float(np.median(roll[np.isfinite(roll)]))
            fc = VolForecast(REVERSION, hv30_now, asof, ratio=ratio, v0=v0, long_run=long_run)
        elif m:
            fc = VolForecast(VRP_IV, hv30_now, asof, ratio=ratio)
        else:
            fc = VolForecast.trailing(None)
        return Fit(fc, {**diag, "method": fc.method}, [], empty, empty)

    win = rv[-FIT_WINDOW:]
    coef = fit_har(win)
    last = m - 1 - HORIZON
    origins = np.arange(last, max(MIN_HAR, m - 1 - HORIZON - OOS_SPAN) - 1, -ORIGIN_STEP)[::-1]
    origins = origins[origins >= MIN_HAR]
    if len(origins):
        coefs = np.array([c if (c := fit_har(rv[max(0, t + 1 - FIT_WINDOW):t + 1])) is not None else np.full(4, np.nan)
                          for t in origins])
        recent = np.array([rv[t - MONTH + 1:t + 1] for t in origins])
        H = path_average_rows(har_paths(np.nan_to_num(coefs), recent, HORIZON))
        H = np.where(np.isfinite(coefs).all(axis=1), H, np.nan)
        H_is = path_average_rows(har_paths(np.tile(coef, (len(origins), 1)), recent, HORIZON))
        ratios = np.array([vrp_ratio(lr[:max(0, t - HORIZON + 1)], prior.ratio)[0] for t in origins])
        V = np.where(iv_c[origins] > 0, (iv_c[origins] / ratios) ** 2, np.nan)
        B, Y = hv[origins], fwd[origins]
        both = np.isfinite(H) & np.isfinite(V) & np.isfinite(Y)
        L = qlike(Y[:, None], W_GRID[None, :] * H[:, None] + (1 - W_GRID[None, :]) * V[:, None])
        L = np.where(both[:, None], L, np.nan)
        w_t = _walk_forward_weight(L, prior.weight)
        F = np.where(np.isfinite(V), w_t * H + (1 - w_t) * V, H)
        nb = int(both.sum())
        w_raw = float(W_GRID[np.nanargmin(np.nanmean(L, axis=0))]) if nb else None
        weight = shrink(w_raw, nb * ORIGIN_STEP / HORIZON, prior.weight, K_WEIGHT)
        loss, loss_hv = qlike(Y, F), qlike(Y, B)
        keep = np.isfinite(loss) & np.isfinite(loss_hv)
        diag.update(n_origins=int(keep.sum()), qlike_oos=_mean(loss[keep]), qlike_hv30_oos=_mean(loss_hv[keep]),
                    rmse_oos=_rmse_vol(Y[keep], F[keep]), rmse_hv30_oos=_rmse_vol(Y[keep], B[keep]),
                    qlike_har_oos=_mean(qlike(Y, H)[keep]), qlike_vrp_oos=_mean(qlike(Y, V)[keep & np.isfinite(V)]),
                    qlike_is=_mean(qlike(Y, H_is)), rmse_is=_rmse_vol(Y, H_is), weight_raw=w_raw,
                    weight_n_eff=nb * ORIGIN_STEP / HORIZON)
        org = [d_c[int(t)] for t in origins[keep]]
        loss, loss_hv = loss[keep], loss_hv[keep]
    else:
        weight, org, loss, loss_hv = prior.weight, [], empty, empty
    fc = VolForecast(HAR_BLEND, hv30_now, asof, coef=tuple(float(c) for c in coef),
                     recent=tuple(float(x) for x in rv[-MONTH:]), weight=float(weight), ratio=ratio)
    diag.update(method=HAR_BLEND, weight=float(weight), coef=list(fc.coef),
                persistence=float(sum(coef[1:])),
                long_run_vol=float(math.sqrt(coef[0] / (1 - sum(coef[1:])) * DAYS)) if sum(coef[1:]) < 1 else None)
    return Fit(fc, diag, org, loss, loss_hv)


def path_average_rows(paths: np.ndarray) -> np.ndarray:
    """Annualised mean of each row of daily-variance paths."""
    return paths.mean(axis=1) * DAYS
