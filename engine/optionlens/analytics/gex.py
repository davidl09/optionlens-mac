"""Dealer gamma exposure (GEX) of a stored option chain. Pure and vectorised.

GEX of one contract, in $ per 1% move of the underlying: gamma (per share) × OI × 100 × spot² × 0.01, signed by the
usual dealer convention (an estimate): customers are net long puts and net short calls, so dealers are long the calls
(+) and short the puts (−). Net GEX > 0: dealers are long gamma and hedge against moves (dampening); < 0: they hedge
with moves (amplifying). The gamma flip is the spot level where the chain's total net GEX, recomputed with each
contract's Black-Scholes gamma at that spot (its IV and time to expiry), crosses zero.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Sequence

import numpy as np

from . import bs
from .chain import ChainArrays

CONTRACT = 100            # shares per contract
MOVE = 0.01               # GEX is $ per 1% move
FLIP_RANGE = 0.20         # the flip is searched within spot ± 20%
FLIP_STEPS = 161          # grid points (0.25% apart)
EXPIRY_SETS = ("all", "near", "week", "30d")


def contract_gex(gamma, oi, spot, is_call):
    """Signed dealer GEX per contract row ($ per 1% move): calls +, puts −. ``spot`` may be an array broadcasting
    against the rows (a grid of hypothetical spots, shape (m, 1))."""
    sign = np.where(np.asarray(is_call, dtype=bool), 1.0, -1.0)
    s = np.asarray(spot, dtype=float)
    return sign * np.asarray(gamma, dtype=float) * np.asarray(oi, dtype=float) * CONTRACT * s * s * MOVE


def select_expiries(expiries: Sequence[date], asof: date, which: str) -> list[date]:
    """The expiries of an expiry set: all; near = 0DTE and 1DTE (at most one business day out); week = through
    Friday of the as-of week (the next Friday on a weekend); 30d = at most 30 calendar days out."""
    if which == "all":
        return list(expiries)
    if which == "near":
        return [e for e in expiries if e >= asof and np.busday_count(asof, e) <= 1]
    if which == "week":
        friday = asof + timedelta(days=(4 - asof.weekday()) % 7)
        return [e for e in expiries if asof <= e <= friday]
    if which == "30d":
        return [e for e in expiries if 0 <= (e - asof).days <= 30]
    raise ValueError(f"unknown expiry set {which!r}")


def by_strike(strike, is_call, gex, oi) -> dict[str, np.ndarray]:
    """Per listed strike (ascending): call_gex, put_gex, net_gex, call_oi, put_oi."""
    k, inv = np.unique(np.asarray(strike, dtype=float), return_inverse=True)
    c = np.asarray(is_call, dtype=bool)
    g, o = np.asarray(gex, dtype=float), np.asarray(oi, dtype=float)
    sums = lambda w: np.bincount(inv, weights=w, minlength=len(k))  # noqa: E731
    call_gex, put_gex = sums(np.where(c, g, 0.0)), sums(np.where(c, 0.0, g))
    return {"strike": k, "call_gex": call_gex, "put_gex": put_gex, "net_gex": call_gex + put_gex,
            "call_oi": sums(np.where(c, o, 0.0)), "put_oi": sums(np.where(c, 0.0, o))}


WALL_RULES = ("sides", "largest")


def walls(call_gex, put_gex, strike=None, spot: float | None = None, rule: str = "sides") -> tuple[int | None, int | None]:
    """(index of the call wall, index of the put wall); None when there is no such strike. ``rule``:
    "sides" (support / resistance): the call wall is the largest positive call GEX at or above ``spot``, the put wall
    the largest negative put GEX at or below it; "largest": the largest of each anywhere in the chain."""
    if rule not in WALL_RULES:
        raise ValueError(f"walls must be one of {', '.join(WALL_RULES)}")
    c, p = np.asarray(call_gex, dtype=float), np.asarray(put_gex, dtype=float)
    if rule == "sides":
        k = np.asarray(strike, dtype=float)
        c, p = np.where(k >= spot, c, 0.0), np.where(k <= spot, p, 0.0)
    cw = int(np.argmax(c)) if len(c) and c.max() > 0 else None
    pw = int(np.argmin(p)) if len(p) and p.min() < 0 else None
    return cw, pw


def net_gex_profile(spots, strike, t, iv, is_call, oi, r: float, q: float) -> np.ndarray:
    """Total net GEX at each hypothetical spot: every contract's Black-Scholes gamma at that spot (its IV and time to
    expiry), signed and scaled as contract_gex."""
    s = np.asarray(spots, dtype=float)[:, None]
    g = bs.gamma(s, np.asarray(strike)[None, :], np.asarray(t)[None, :], r, q, np.asarray(iv)[None, :])
    return contract_gex(g, np.asarray(oi)[None, :], s, np.asarray(is_call)[None, :]).sum(axis=1)


def gamma_flip(spot: float, spots, net) -> float | None:
    """The zero crossing of the net GEX profile nearest ``spot`` (linear between grid points); None without one."""
    x, y = np.asarray(spots, dtype=float), np.asarray(net, dtype=float)
    out: list[float] = [float(xi) for xi, yi in zip(x, y) if yi == 0]
    i = np.nonzero(y[:-1] * y[1:] < 0)[0]
    out += (x[i] - y[i] * (x[i + 1] - x[i]) / (y[i + 1] - y[i])).tolist()
    return min(out, key=lambda v: abs(v - spot)) if out else None


def _gamma_now(ca: ChainArrays) -> np.ndarray:
    """Per-share gamma at the chain's spot: the stored gamma (source or engine-computed), else Black-Scholes from the
    row's IV (NaN without either)."""
    model = np.where(np.isfinite(ca.iv) & (ca.iv > 0), bs.gamma(ca.spot, ca.strike, ca.t, ca.r, ca.q, ca.iv), np.nan)
    return np.where(np.isfinite(ca.gamma), ca.gamma, model)


def exposure(ca: ChainArrays, expiries: Sequence[date], strike_range: float | None, wall_rule: str = "sides") -> dict:
    """GEX of the chain's contracts on ``expiries``: by strike (rows within spot ± ``strike_range``, a fraction;
    None = every stored strike), totals, walls and the gamma flip (all over every strike of those expiries)."""
    spot = ca.spot
    on = np.isin(ca.exp_idx, [ca.expiries.index(e) for e in expiries]) & (ca.oi > 0)
    g = _gamma_now(ca)
    rows = on & np.isfinite(g)
    gex = contract_gex(g[rows], ca.oi[rows], spot, ca.is_call[rows])
    k = by_strike(ca.strike[rows], ca.is_call[rows], gex, ca.oi[rows])
    cw, pw = walls(k["call_gex"], k["put_gex"], k["strike"], spot, wall_rule)
    prof_rows = on & np.isfinite(ca.iv) & (ca.iv > 0)
    grid = spot * np.linspace(1 - FLIP_RANGE, 1 + FLIP_RANGE, FLIP_STEPS)
    prof = net_gex_profile(grid, ca.strike[prof_rows], ca.t[prof_rows], ca.iv[prof_rows], ca.is_call[prof_rows],
                           ca.oi[prof_rows], ca.r, ca.q) if prof_rows.any() else np.zeros(len(grid))
    flip = gamma_flip(spot, grid, prof) if prof_rows.any() else None
    total = float(gex.sum())
    shown = np.ones(len(k["strike"]), bool) if strike_range is None else np.abs(k["strike"] / spot - 1) <= strike_range
    wall = lambda i, key: None if i is None else {"strike": float(k["strike"][i]), "gex": float(k[key][i])}  # noqa: E731
    if flip is not None:
        reason = None
    elif not prof_rows.any():
        reason = "no contract with open interest and an IV on these expiries"
    else:
        reason = f"net GEX does not change sign within ±{FLIP_RANGE:.0%} of spot"
    return {
        "spot": spot,
        "strikes": [{key: float(k[key][i]) for key in k} for i in np.nonzero(shown)[0]],
        "total_net_gex": total, "total_call_gex": float(k["call_gex"].sum()), "total_put_gex": float(k["put_gex"].sum()),
        "regime": None if total == 0 else ("long_gamma" if total > 0 else "short_gamma"),
        "call_wall": wall(cw, "call_gex"), "put_wall": wall(pw, "put_gex"),
        "flip": flip, "flip_pct": None if flip is None else flip / spot - 1, "flip_reason": reason,
        "spot_above_flip": None if flip is None else spot > flip,
        "contracts": int(rows.sum()), "contracts_without_gamma": int((on & ~np.isfinite(g)).sum()),
    }
