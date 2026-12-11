"""Black-Scholes-Merton with continuous dividend yield (SPEC §6).

Conventions: T in years (calendar days / 365), r and q continuous, sigma a fraction.
Greeks: delta per $1, gamma per $1, vega per 1 vol point (/100), theta per calendar day (/365),
rho per 1% rate move (/100). All functions broadcast over numpy arrays; ``right`` may be "C"/"P",
a bool (True = call) or an array of either.

Edge cases: T <= 0 -> intrinsic value (greeks: delta 0/±1, others 0); sigma <= 0 -> discounted
intrinsic of the forward.
"""
from __future__ import annotations

import math

import numpy as np
from .special import ndtr

IV_LOW, IV_HIGH = 1e-4, 5.0
_SQRT_2PI = math.sqrt(2.0 * math.pi)


def is_call(right) -> np.ndarray | bool:
    """Normalize a right spec ("C"/"P", bool, or arrays thereof) to bool (True = call)."""
    if isinstance(right, str):
        return right.upper() == "C"
    arr = np.asarray(right)
    if arr.dtype.kind in "USO":
        return np.char.upper(arr.astype(str)) == "C"
    return arr.astype(bool)


def _pdf(x):
    return np.exp(-0.5 * x * x) / _SQRT_2PI


def _prep(S, K, T, r, q, sigma):
    S, K, T, r, q, sigma = (np.asarray(a, dtype=float) for a in (S, K, T, r, q, sigma))
    live = (T > 0) & (sigma > 0) & (S > 0) & (K > 0)
    Ts = np.where(live, T, 1.0)
    ss = np.where(live, sigma, 1.0)
    Ss = np.where(live, S, 1.0)
    Ks = np.where(live, K, 1.0)
    sqrtT = np.sqrt(Ts)
    d1 = (np.log(Ss / Ks) + (r - q + 0.5 * ss * ss) * Ts) / (ss * sqrtT)
    d2 = d1 - ss * sqrtT
    return S, K, T, r, q, sigma, live, d1, d2, sqrtT


def _out(x):
    return float(x) if np.ndim(x) == 0 else x


def _ncdf(x: float) -> float:
    return 0.5 * math.erfc(-x / math.sqrt(2.0))


_SCALAR = (int, float)


def _price_scalar(S: float, K: float, T: float, r: float, q: float, sigma: float, call: bool) -> float:
    """price() of one contract with plain floats (numpy's per-call overhead dominates a scalar: ~25× slower)."""
    if T > 0 and sigma > 0 and S > 0 and K > 0:
        sqrtT = math.sqrt(T)
        d1 = (math.log(S / K) + (r - q + 0.5 * sigma * sigma) * T) / (sigma * sqrtT)
        d2 = d1 - sigma * sqrtT
        dfq, dfr = math.exp(-q * T), math.exp(-r * T)
        if call:
            return S * dfq * _ncdf(d1) - K * dfr * _ncdf(d2)
        return K * dfr * _ncdf(-d2) - S * dfq * _ncdf(-d1)
    if T > 0:
        dfq, dfr = math.exp(-q * T), math.exp(-r * T)
        return max(S * dfq - K * dfr, 0.0) if call else max(K * dfr - S * dfq, 0.0)
    return max(S - K, 0.0) if call else max(K - S, 0.0)


def price(S, K, T, r, q, sigma, right):
    """BSM option price."""
    if isinstance(right, str) and all(isinstance(x, _SCALAR) for x in (S, K, T, r, q, sigma)):
        return _price_scalar(float(S), float(K), float(T), float(r), float(q), float(sigma), right.upper() == "C")
    c = is_call(right)
    S, K, T, r, q, sigma, live, d1, d2, _ = _prep(S, K, T, r, q, sigma)
    Tp = np.maximum(T, 0.0)
    dfq, dfr = np.exp(-q * Tp), np.exp(-r * Tp)
    call = S * dfq * ndtr(d1) - K * dfr * ndtr(d2)
    put = K * dfr * ndtr(-d2) - S * dfq * ndtr(-d1)
    val = np.where(c, call, put)
    # degenerate: expired -> intrinsic; zero vol -> discounted forward intrinsic
    fwd_intr = np.where(c, np.maximum(S * dfq - K * dfr, 0.0), np.maximum(K * dfr - S * dfq, 0.0))
    spot_intr = np.where(c, np.maximum(S - K, 0.0), np.maximum(K - S, 0.0))
    val = np.where(live, val, np.where(T > 0, fwd_intr, spot_intr))
    return _out(val)


def greeks(S, K, T, r, q, sigma, right) -> dict:
    """dict(delta, gamma, vega, theta, rho) in the module's unit conventions."""
    c = is_call(right)
    S, K, T, r, q, sigma, live, d1, d2, sqrtT = _prep(S, K, T, r, q, sigma)
    Tp = np.where(live, T, 1.0)
    dfq, dfr = np.exp(-q * Tp), np.exp(-r * Tp)
    nd1 = _pdf(d1)
    Ss = np.where(live, S, 1.0)
    ss = np.where(live, sigma, 1.0)
    delta = np.where(c, dfq * ndtr(d1), dfq * (ndtr(d1) - 1.0))
    gamma = dfq * nd1 / (Ss * ss * sqrtT)
    vega = Ss * dfq * nd1 * sqrtT / 100.0
    common = -Ss * dfq * nd1 * ss / (2.0 * sqrtT)
    theta_c = common - r * K * dfr * ndtr(d2) + q * Ss * dfq * ndtr(d1)
    theta_p = common + r * K * dfr * ndtr(-d2) - q * Ss * dfq * ndtr(-d1)
    theta = np.where(c, theta_c, theta_p) / 365.0
    rho = np.where(c, K * Tp * dfr * ndtr(d2), -K * Tp * dfr * ndtr(-d2)) / 100.0
    # degenerate cases: delta = in-the-money indicator, the rest 0
    itm = np.where(c, S > K, S < K)
    dead_delta = np.where(itm, np.where(c, 1.0, -1.0), 0.0)
    out = {
        "delta": np.where(live, delta, dead_delta),
        "gamma": np.where(live, gamma, 0.0),
        "vega": np.where(live, vega, 0.0),
        "theta": np.where(live, theta, 0.0),
        "rho": np.where(live, rho, 0.0),
    }
    return {k: _out(v) for k, v in out.items()}


def delta(S, K, T, r, q, sigma, right):
    """Delta per $1 (greeks()["delta"] without the other greeks); expired / no vol: the in-the-money indicator."""
    c = is_call(right)
    S, K, T, r, q, sigma, live, d1, _, _ = _prep(S, K, T, r, q, sigma)
    dfq = np.exp(-q * np.where(live, T, 1.0))
    n1 = ndtr(d1)
    d = dfq * np.where(c, n1, n1 - 1.0)
    dead = np.where(np.where(c, S > K, S < K), np.where(c, 1.0, -1.0), 0.0)
    return _out(np.where(live, d, dead))


def gamma(S, K, T, r, q, sigma):
    """Gamma per $1, per share (the same for a call and a put); 0 where expired / no vol."""
    S, K, T, r, q, sigma, live, d1, _, sqrtT = _prep(S, K, T, r, q, sigma)
    g = np.exp(-q * np.where(live, T, 1.0)) * _pdf(d1) / (np.where(live, S, 1.0) * np.where(live, sigma, 1.0) * sqrtT)
    return _out(np.where(live, g, 0.0))


def vanna(S, K, T, r, q, sigma):
    """Vanna: dDelta/dsigma per share, per 1.00 of volatility (× 0.01 for one vol point); the same for a call and a
    put: -e^(-qT)·φ(d1)·d2/σ. 0 where expired / no vol."""
    S, K, T, r, q, sigma, live, d1, d2, _ = _prep(S, K, T, r, q, sigma)
    v = -np.exp(-q * np.where(live, T, 1.0)) * _pdf(d1) * d2 / np.where(live, sigma, 1.0)
    return _out(np.where(live, v, 0.0))


def charm(S, K, T, r, q, sigma, right):
    """Charm: the change of delta per share as one YEAR of calendar time passes (dDelta/dt = -dDelta/dT; divide by
    365·24 for one hour). Call: q·e^(-qT)·N(d1) - e^(-qT)·φ(d1)·(2(r-q)T - d2·σ√T)/(2T·σ√T); put: the call's minus
    q·e^(-qT). 0 where expired / no vol."""
    c = is_call(right)
    S, K, T, r, q, sigma, live, d1, d2, sqrtT = _prep(S, K, T, r, q, sigma)
    Tl, sl = np.where(live, T, 1.0), np.where(live, sigma, 1.0)
    dfq = np.exp(-q * Tl)
    common = dfq * _pdf(d1) * (2.0 * (r - q) * Tl - d2 * sl * sqrtT) / (2.0 * Tl * sl * sqrtT)
    call = q * dfq * ndtr(d1) - common
    out = np.where(c, call, call - q * dfq)
    return _out(np.where(live, out, 0.0))


def no_arb_bounds(S: float, K: float, T: float, r: float, q: float, right) -> tuple[float, float]:
    """(lower, upper) European no-arbitrage price bounds."""
    dfq, dfr = math.exp(-q * T), math.exp(-r * T)
    if is_call(right):
        return max(0.0, S * dfq - K * dfr), S * dfq
    return max(0.0, K * dfr - S * dfq), K * dfr


def implied_vol_array(option_price, S, K, T, r, q, right, lo: float = IV_LOW, hi: float = IV_HIGH,
                      iters: int = 60) -> np.ndarray:
    """Implied vols, vectorized (the engine's one IV solver): safeguarded Newton inside a shrinking [lo, hi] bracket
    (a step leaving the bracket bisects instead). NaN where the inputs are invalid (non-finite, price/S/K/T <= 0), the
    price is outside the European no-arbitrage bounds, or no vol in [lo, hi] reproduces it."""
    p, S, K, T, r, q = np.broadcast_arrays(*(np.asarray(a, dtype=float) for a in (option_price, S, K, T, r, q)))
    c = np.broadcast_to(is_call(right), p.shape)
    out = np.full(p.shape, np.nan)
    ok = np.isfinite(p) & np.isfinite(S) & np.isfinite(K) & np.isfinite(T) & np.isfinite(r) & np.isfinite(q)
    ok &= (p > 0) & (S > 0) & (K > 0) & (T > 0)
    if not ok.any():
        return out if out.ndim else float(out)
    p, S, K, T, r, q, c = (a[ok] for a in (p, S, K, T, r, q, c))
    dfq, dfr = np.exp(-q * T), np.exp(-r * T)
    lower = np.where(c, np.maximum(0.0, S * dfq - K * dfr), np.maximum(0.0, K * dfr - S * dfq))
    upper = np.where(c, S * dfq, K * dfr)
    f = lambda s: np.asarray(price(S, K, T, r, q, s, c)) - p  # noqa: E731
    a, b = np.full(p.shape, lo), np.full(p.shape, hi)
    fa, fb = f(a), f(b)
    good = (lower < p) & (p < upper) & (fa <= 0) & (fb >= 0)
    x = np.where(fa == 0, a, np.where(fb == 0, b, 0.5 * (a + b)))
    done = ~good | (fa == 0) | (fb == 0)
    act = np.flatnonzero(~done)   # each iteration works on the contracts not yet converged only
    for _ in range(iters):
        if not act.size:
            break
        Sa, Ka, Ta, ra, qa, pa, xa = S[act], K[act], T[act], r[act], q[act], p[act], x[act]
        fx = np.asarray(price(Sa, Ka, Ta, ra, qa, xa, c[act])) - pa
        aa = np.where(fx < 0, xa, a[act])
        ba = np.where(fx > 0, xa, b[act])
        a[act], b[act] = aa, ba
        sq = np.sqrt(Ta)
        d1 = (np.log(Sa / Ka) + (ra - qa + 0.5 * xa * xa) * Ta) / (xa * sq)
        vega = Sa * dfq[act] * _pdf(d1) * sq
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            nx = xa - fx / vega
        nx = np.where(np.isfinite(nx) & (nx > aa) & (nx < ba), nx, 0.5 * (aa + ba))
        conv = (np.abs(fx) <= 1e-12 * np.maximum(1.0, pa)) | (ba - aa <= 1e-12)
        x[act] = np.where(conv, xa, nx)
        act = act[~conv]
    res = np.where(good, x, np.nan)
    out[ok] = res
    return out if out.ndim else float(out)


def implied_vol(option_price: float, S: float, K: float, T: float, r: float, q: float, right,
                lo: float = IV_LOW, hi: float = IV_HIGH) -> float | None:
    """One contract's implied vol (implied_vol_array); None if inputs are invalid, the price violates no-arb bounds,
    or the price is not attainable for any vol in [lo, hi]."""
    try:
        v = float(implied_vol_array(option_price, S, K, T, r, q, right, lo, hi))
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None
