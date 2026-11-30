"""The pricing model of an options position: the single leg representation, leg valuation (BSM at a leg's vol model
+ iv_shift; intrinsic once expired), position greeks, and the exact expiry statistics of single-expiry positions.
Shared by the strategy calculator (payoff), the strategy screeners and trade ideas (strategies), backtests and the
portfolio.

Units: ``Leg.qty`` is contracts for options (×100 shares), shares for stock; position $ values = Σ qty · multiplier ·
price. ``linear_profile`` works per share (one contract = 1, stock in units of 100 shares).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Callable, Literal, Sequence

import numpy as np

from . import bs, probability as prob
from .calendar import close_dt, year_fraction_to_expiry

Right = Literal["C", "P"]
OPTION_MULT = 100.0


# ============================================================================ legs / positions
@dataclass(frozen=True)
class Leg:
    kind: Literal["stock", "option"]
    qty: float                       # +long / −short; contracts for options, shares for stock
    right: Right | None = None
    strike: float | None = None
    expiry: date | None = None
    price: float | None = None       # entry price per share
    iv: float | None = None
    mid: float | None = None         # informational (calculator echo)

    @property
    def multiplier(self) -> float:
        return OPTION_MULT if self.kind == "option" else 1.0

    def as_dict(self) -> dict:
        return {"kind": self.kind, "right": self.right, "strike": self.strike, "expiry": self.expiry,
                "qty": self.qty, "price": self.price, "iv": self.iv, "mid": self.mid}


def _fmt_num(x: float) -> str:
    return f"{x:g}" if abs(x - round(x, 4)) < 1e-9 else f"{x:.4f}"


def describe_legs(legs: Sequence[Leg]) -> str:
    """e.g. "-1 C 200 / +1 C 210 2026-12-18"; per-leg expiries when they differ; stock "+100 sh"."""
    opt_exp = {l.expiry for l in legs if l.kind == "option"}
    single = len(opt_exp) == 1
    parts = []
    for l in legs:
        q = f"{'+' if l.qty > 0 else '-'}{_fmt_num(abs(l.qty))}"
        if l.kind == "stock":
            parts.append(f"{q} sh")
        else:
            s = f"{q} {l.right} {_fmt_num(l.strike)}"
            parts.append(s if single else f"{s} {l.expiry.isoformat()}")
    text = " / ".join(parts)
    return f"{text} {next(iter(opt_exp)).isoformat()}" if single else text


def net_cost(legs: Sequence[Leg]) -> float:
    """Entry net debit (+) / credit (−) in dollars."""
    return float(sum(l.qty * l.multiplier * (l.price or 0.0) for l in legs))


LegVol = Callable[[Leg, datetime], float]
"""An option leg's IV (before iv_shift) at a time: the calculator's vol model. Default: the leg's own IV."""


def _own_iv(l: Leg, at: datetime) -> float:
    return l.iv  # type: ignore[return-value]


def leg_sigma(l: Leg, at: datetime, iv_shift: float = 0.0, vol: LegVol | None = None) -> float:
    """The volatility an unexpired option leg is valued with at ``at``: vol(leg, at) (default its own IV) plus
    iv_shift (vol points added to every leg at every date), floored at 1e-4."""
    if l.iv is None:
        raise ValueError(f"leg {l.right} {l.strike} {l.expiry} needs an IV")
    return max((vol or _own_iv)(l, at) + iv_shift, 1e-4)


def value_at(legs: Sequence[Leg], prices, at: datetime, r: float, q: float, iv_shift: float = 0.0,
             vol: LegVol | None = None) -> np.ndarray:
    """Position market value ($) at time ``at`` for each underlying price. Options expiring at or
    before ``at`` take intrinsic value; others BSM at leg_sigma (the leg's own IV + iv_shift by default)."""
    S = np.asarray(prices, dtype=float)
    total = np.zeros_like(S)
    for l in legs:
        if l.kind == "stock":
            total = total + l.qty * S
            continue
        expired = close_dt(l.expiry) <= at
        if expired:
            v = np.maximum(S - l.strike, 0.0) if l.right == "C" else np.maximum(l.strike - S, 0.0)
        else:
            T = year_fraction_to_expiry(l.expiry, at)
            v = bs.price(S, l.strike, T, r, q, leg_sigma(l, at, iv_shift, vol), l.right)
        total = total + l.qty * OPTION_MULT * v
    return total


GREEKS = ("delta", "gamma", "theta", "vega")


def leg_greeks(legs: Sequence[Leg], spot: float, at: datetime, r: float, q: float, iv_shift: float = 0.0,
               vol: LegVol | None = None) -> list[dict]:
    """Per leg position greeks (qty-scaled, units as position_greeks); zeros for an option leg that has expired or
    has no IV."""
    out = []
    for l in legs:
        g = dict.fromkeys(GREEKS, 0.0)
        if l.kind == "stock":
            g["delta"] = l.qty
        elif close_dt(l.expiry) > at and l.iv is not None:
            bg = bs.greeks(spot, l.strike, year_fraction_to_expiry(l.expiry, at), r, q,
                           leg_sigma(l, at, iv_shift, vol), l.right)
            g = {k: float(l.qty * OPTION_MULT * bg[k]) for k in GREEKS}
        out.append(g)
    return out


def position_greeks(legs: Sequence[Leg], spot: float, at: datetime, r: float, q: float,
                    iv_shift: float = 0.0, vol: LegVol | None = None) -> dict:
    """Position totals: delta ($ per $1 = share-equivalents), gamma (per $1), theta ($/day),
    vega ($ per vol pt)."""
    per = leg_greeks(legs, spot, at, r, q, iv_shift, vol)
    return {k: float(sum(g[k] for g in per)) for k in GREEKS}


def upside_shares(legs: Sequence[Leg]) -> float:
    """Shares the position is net long (+) or short (−) as the underlying rises without bound: calls × 100 + stock."""
    return float(sum(l.qty * l.multiplier for l in legs if l.kind == "stock" or l.right == "C"))


# ============================================================================ linear payoff kernel
def linear_profile(K: np.ndarray, is_call: np.ndarray, qty: np.ndarray, stock: float | np.ndarray,
                   debit: np.ndarray, S: float, T: np.ndarray, sigma: np.ndarray, mu: float,
                   sigma_hv: float | None = None) -> dict:
    """Exact expiry profile of single-expiry positions, vectorized over n candidates (per share).

    payoff(x) = Σ_j qty_j·intrinsic_j(x) + stock·x − debit. K (n, L); is_call, qty (L,) or (n, L).
    Returns arrays: max_profit (inf = unlimited), max_loss (inf = unlimited; positive = loss),
    breakevens (n, L+1, NaN-padded, ascending), pop, prob_max_profit (NaN if unlimited), ev_iv,
    ev_hv (NaN if sigma_hv is None).
    """
    K = np.atleast_2d(np.asarray(K, dtype=float))
    n, L = K.shape
    is_call = np.broadcast_to(np.asarray(is_call, bool), (n, L))
    qty = np.broadcast_to(np.asarray(qty, float), (n, L))
    stock = np.broadcast_to(np.asarray(stock, float), (n,))
    debit = np.broadcast_to(np.asarray(debit, float), (n,))
    T = np.broadcast_to(np.asarray(T, float), (n,))
    sigma = np.broadcast_to(np.asarray(sigma, float), (n,))

    x = np.concatenate([np.zeros((n, 1)), np.sort(K, axis=1)], axis=1)          # kinks (n, L+1)
    xx = x[:, :, None]
    intr = np.where(is_call[:, None, :], np.maximum(xx - K[:, None, :], 0.0), np.maximum(K[:, None, :] - xx, 0.0))
    vals = (intr * qty[:, None, :]).sum(axis=2) + stock[:, None] * x - debit[:, None]
    slope = (qty * is_call).sum(axis=1) + stock
    eps = 1e-12
    scale = np.maximum(1.0, np.abs(vals).max(axis=1))
    tol = 1e-9 * scale

    max_profit = np.where(slope > eps, np.inf, vals.max(axis=1))
    max_loss = np.where(slope < -eps, np.inf, -vals.min(axis=1))

    def pa(k):  # P(S_T > k) under IV measure
        return prob.prob_above(S, k, T[:, None], sigma[:, None], mu)

    a, b = vals[:, :-1], vals[:, 1:]
    xa, xb = x[:, :-1], x[:, 1:]
    pos_a, pos_b = a > tol[:, None], b > tol[:, None]
    with np.errstate(divide="ignore", invalid="ignore"):
        xc = np.where(pos_a != pos_b, xa + (xb - xa) * a / (a - b), np.nan)
    v_end, x_end = vals[:, -1], x[:, -1]
    with np.errstate(divide="ignore", invalid="ignore"):
        xc_end = np.where(((v_end > tol) & (slope < -eps)) | ((v_end <= tol) & (slope > eps)),
                          x_end - v_end / slope, np.nan)
    bes = np.concatenate([xc, xc_end[:, None]], axis=1)
    bes = np.sort(bes, axis=1)  # NaNs sort last

    # one vectorized CDF evaluation for kinks, interior crossings and the tail crossing
    allx = np.concatenate([x, np.where(np.isfinite(xc), xc, xa),
                           np.where(np.isfinite(xc_end), xc_end, x_end)[:, None]], axis=1)
    P_all = pa(allx)
    P_x = P_all[:, : L + 1]
    P_a, P_b, P_c = P_x[:, :-1], P_x[:, 1:], P_all[:, L + 1: 2 * L + 1]
    mass = np.where(pos_a & pos_b, P_a - P_b,
                    np.where(pos_a & ~pos_b, P_a - P_c, np.where(~pos_a & pos_b, P_c - P_b, 0.0)))
    P_end, P_cend = P_x[:, -1], P_all[:, -1]
    end_pos = v_end > tol
    end_mass = np.where(end_pos & (slope >= -eps), P_end,
                        np.where(end_pos, P_end - P_cend, np.where(slope > eps, P_cend, 0.0)))
    pop = mass.sum(axis=1) + end_mass

    finite_mp = np.isfinite(max_profit)
    mp = np.where(finite_mp, max_profit, 0.0)[:, None]
    at_max = (np.abs(a - mp) <= tol[:, None]) & (np.abs(b - mp) <= tol[:, None])
    pmax = np.where(at_max, P_a - P_b, 0.0).sum(axis=1)
    pmax += np.where((np.abs(v_end - mp[:, 0]) <= tol) & (np.abs(slope) <= eps), P_end, 0.0)
    pmax = np.where(finite_mp, pmax, np.nan)

    def ev(sig, m):
        fwd = prob.expected_spot(S, T, m)
        ec = prob.expected_call(S, K, T[:, None], sig, m)
        ep = ec - (fwd[:, None] - K)                     # put-call parity of expectations
        return (qty * np.where(is_call, ec, ep)).sum(axis=1) + stock * fwd - debit

    ev_iv = ev(sigma[:, None], mu)
    ev_hv = ev(sigma_hv, 0.0) if sigma_hv is not None else np.full(n, np.nan)
    return {"max_profit": max_profit, "max_loss": max_loss, "breakevens": bes, "pop": pop,
            "prob_max_profit": pmax, "ev_iv": ev_iv, "ev_hv": ev_hv}
