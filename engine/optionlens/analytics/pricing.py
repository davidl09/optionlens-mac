"""The pricing model of an options position: the single leg representation, leg valuation (BSM at a leg's vol model
+ iv_shift; intrinsic once expired), position greeks, and the exact expiry statistics of single-expiry positions.
Shared by the strategy calculator (payoff), the strategy screeners and trade ideas (strategies), backtests and the
portfolio.

Units: ``Leg.qty`` is contracts for options (×100 shares), shares for stock; position $ values = Σ qty · multiplier ·
price. ``linear_profile`` works per share (one contract = 1, stock in units of 100 shares).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Callable, Literal, Sequence

import numpy as np

from . import bs, probability as prob
from .calendar import close_dt, year_fraction_to_expiry
from .vol_forecast import VolForecast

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
def linear_ev(K, is_call, qty, stock, debit, S: float, T, sigma, mu: float) -> np.ndarray:
    """E[Σ_j qty_j·intrinsic_j(S_T) + stock·S_T − debit] in closed form (lognormal, vol sigma (n,), drift mu);
    shapes as linear_profile."""
    T, sig = np.asarray(T, float), np.asarray(sigma, float)
    fwd = prob.expected_spot(S, T, mu)
    ec = prob.expected_call(S, K, T[:, None], sig[:, None], mu)
    ep = ec - (fwd[:, None] - K)                     # put-call parity of expectations
    return (qty * np.where(is_call, ec, ep)).sum(axis=1) + stock * fwd - debit


def _ev_hv(sigma_hv, n: int, ev: Callable[[np.ndarray], np.ndarray]) -> np.ndarray:
    """ev(σ_HV) per row; NaN where σ_HV is unknown (None / NaN: EV(HV) withheld)."""
    if sigma_hv is None:
        return np.full(n, np.nan)
    sig = np.broadcast_to(np.asarray(sigma_hv, float), (n,))
    ok = np.isfinite(sig)
    return np.where(ok, ev(np.where(ok, sig, 1.0)), np.nan)


def linear_profile(K: np.ndarray, is_call: np.ndarray, qty: np.ndarray, stock: float | np.ndarray,
                   debit: np.ndarray, S: float, T: np.ndarray, sigma: np.ndarray, mu: float,
                   sigma_hv: float | np.ndarray | None = None) -> dict:
    """Exact expiry profile of single-expiry positions, vectorized over n candidates (per share).

    payoff(x) = Σ_j qty_j·intrinsic_j(x) + stock·x − debit. K (n, L); is_call, qty (L,) or (n, L).
    Returns arrays: max_profit (inf = unlimited), max_loss (inf = unlimited; positive = loss),
    breakevens (n, L+1, NaN-padded, ascending), pop, prob_max_profit (NaN if unlimited), ev_iv,
    ev_hv (NaN where sigma_hv is None / NaN; sigma_hv scalar or (n,)).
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

    ev_iv = linear_ev(K, is_call, qty, stock, debit, S, T, sigma, mu)
    ev_hv = _ev_hv(sigma_hv, n, lambda sig: linear_ev(K, is_call, qty, stock, debit, S, T, sig, 0.0))
    return {"max_profit": max_profit, "max_loss": max_loss, "breakevens": bes, "pop": pop,
            "prob_max_profit": pmax, "ev_iv": ev_iv, "ev_hv": ev_hv}


# ============================================================================ the expiry model (calculator + screeners)
GRID_POINTS = 201   # lognormal grid of a position with legs beyond expiry_used (±6σ; calculator and screeners alike)
FAR_MULT = 5.0      # the far-right price at which a curve with later legs is evaluated: FAR_MULT × max(spot, strikes)
_EPS = 1e-9


@dataclass(frozen=True)
class Book:
    """n positions valued at ``expiry_used`` (their first option expiry), per share (× OPTION_MULT = $ per contract).

    K, is_call, qty: (n, L) option legs (qty in contracts, +long / −short). tau: (n, L) years from expiry_used's
    16:00 ET to the leg's (0: the leg expires then and is worth intrinsic). sigma: (n, L) the vol a later leg is valued
    with at expiry_used — its LegVol (the earnings crush) + iv_shift; unused where tau == 0. stock: (n,) shares / 100.
    debit: (n,) entry net debit (+) / credit (−) per share.
    """
    K: np.ndarray
    is_call: np.ndarray
    qty: np.ndarray
    tau: np.ndarray
    sigma: np.ndarray
    stock: np.ndarray
    debit: np.ndarray
    r: float
    q: float

    @classmethod
    def of_legs(cls, legs: Sequence[Leg], at: datetime, r: float, q: float, iv_shift: float = 0.0,
                vol: LegVol | None = None) -> "Book":
        """One position (n = 1) valued at ``at`` (expiry_used's close)."""
        opts = [l for l in legs if l.kind == "option"]
        later = [close_dt(l.expiry) > at for l in opts]
        row = lambda xs: np.array([xs], dtype=float).reshape(1, len(opts))  # noqa: E731
        return cls(K=row([l.strike for l in opts]), is_call=row([l.right == "C" for l in opts]).astype(bool),
                   qty=row([l.qty for l in opts]),
                   tau=row([year_fraction_to_expiry(l.expiry, at) if x else 0.0 for l, x in zip(opts, later)]),
                   sigma=row([leg_sigma(l, at, iv_shift, vol) if x else np.nan for l, x in zip(opts, later)]),
                   stock=np.array([sum(l.qty for l in legs if l.kind == "stock") / OPTION_MULT]),
                   debit=np.array([net_cost(legs) / OPTION_MULT]), r=r, q=q)

    @property
    def linear(self) -> bool:
        """Every leg expires at expiry_used: the payoff is piecewise linear (exact statistics)."""
        return not (self.tau > 0).any()

    @property
    def upside(self) -> np.ndarray:
        """Net shares / 100 as the underlying rises without bound (upside_shares)."""
        return (self.qty * self.is_call).sum(axis=1) + self.stock

    def _parts(self, S: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(legs expiring at expiry_used + stock − debit, later legs) at prices S (n, m)."""
        lin = self.stock[:, None] * S - self.debit[:, None]
        later = np.zeros_like(S)
        for j in range(self.K.shape[1]):
            k, c, qn = self.K[:, j:j + 1], self.is_call[:, j:j + 1], self.qty[:, j:j + 1]
            t = self.tau[:, j:j + 1]
            intr = np.where(c, np.maximum(S - k, 0.0), np.maximum(k - S, 0.0))
            if not (t > 0).any():
                lin = lin + qn * intr
                continue
            v = bs.price(S, k, t, self.r, self.q, np.where(t > 0, self.sigma[:, j:j + 1], 1.0), c)
            lin = lin + np.where(t > 0, 0.0, qn * intr)
            later = later + np.where(t > 0, qn * v, 0.0)
        return lin, later

    def pnl(self, S) -> np.ndarray:
        """P/L per share at expiry_used for prices S (n, m)."""
        lin, later = self._parts(np.asarray(S, dtype=float))
        return lin + later


def distribution_iv(atm_iv, front_iv) -> np.ndarray:
    """The IV of the PoP / EV(IV) distribution to expiry_used: that expiry's ATM IV (one distribution for every
    position on the expiry), else the mean IV of the legs expiring then. atm_iv (n,), front_iv (n, L) NaN-padded."""
    front = np.atleast_2d(np.asarray(front_iv, dtype=float))
    ok = np.isfinite(front)
    with np.errstate(divide="ignore", invalid="ignore"):
        mean = np.where(ok.any(axis=1), np.where(ok, front, 0.0).sum(axis=1) / ok.sum(axis=1), np.nan)
    atm = np.broadcast_to(np.asarray(atm_iv, dtype=float), mean.shape)
    return np.where(np.isfinite(atm), atm, mean)


EARNINGS_SUFFIX = "+earnings"
EX_EVENT_FLOOR = 0.25   # an ATM IV's ex-event part is floored at this fraction of it (J larger than the IV holds)


def ex_event_iv(iv, T, event_ahead, event_variance: float | None) -> np.ndarray:
    """The ex-event part of an ATM IV whose horizon T holds the event (``event_ahead``): √(iv² − J/T), floored at
    EX_EVENT_FLOOR·iv; iv unchanged where the event is not ahead or J is unknown."""
    T = np.asarray(T, dtype=float)
    iv = np.broadcast_to(np.asarray(iv, dtype=float), T.shape)
    ahead = np.broadcast_to(np.asarray(event_ahead, dtype=bool), T.shape)
    if event_variance is None:
        return np.array(iv, dtype=float)
    with np.errstate(invalid="ignore", divide="ignore"):
        ex = np.sqrt(np.maximum(iv * iv - float(event_variance) / T, (EX_EVENT_FLOOR * iv) ** 2))
    return np.where(ahead, ex, iv)


def hv_distribution(forecast: VolForecast, T, iv, event_ahead, event_variance: float | None
                    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(σ, basis, forecast_vol) of the EV (forecast) distribution to expiry_used, per row (drift 0).

    The one place EV's volatility comes from: total variance forecast.variance(T, iv_ex)·T, plus the event's J
    (event_vol.EventVol.variance: the market-implied earnings move²) when the earnings reaction falls in
    (now, expiry_used] (``event_ahead``). ``iv``: the ATM IV of each row's horizon (the IV distribution's, before
    any iv_shift); iv_ex = ex_event_iv, so the forecast never counts the event twice. basis: the forecast's method
    (analytics.vol_forecast.METHODS), + "+earnings" with the event. forecast_vol: √ of the forecast variance
    (ex-event). σ NaN / basis None = withheld: no forecast, or the event is ahead and no J."""
    T = np.asarray(T, dtype=float)
    ahead = np.broadcast_to(np.asarray(event_ahead, dtype=bool), T.shape)
    J = np.nan if event_variance is None else float(event_variance)
    var = np.asarray(forecast.variance(T, ex_event_iv(iv, T, ahead, event_variance)), dtype=float)
    with np.errstate(invalid="ignore", divide="ignore"):
        sig = np.where(ahead, np.sqrt(var + J / T), np.sqrt(var))
    ok = np.isfinite(sig)
    basis = np.where(ok, np.where(ahead, forecast.method + EARNINGS_SUFFIX, forecast.method), None).astype(object)
    return np.where(ok, sig, np.nan), basis, np.sqrt(var)


def vol_basis(basis, forecast_vol, horizon_days, iv_ex, hv30) -> dict | None:
    """EvVolBasis (types.ts) of one row: {method, earnings, forecast_vol, horizon (calendar days), iv (the horizon's
    ATM IV, ex-event when the earnings are ahead), hv30}; None when EV (forecast) is withheld (basis None)."""
    if basis is None:
        return None
    f = lambda x: None if x is None or not math.isfinite(x) else float(x)  # noqa: E731
    return {"method": basis.removesuffix(EARNINGS_SUFFIX), "earnings": basis.endswith(EARNINGS_SUFFIX),
            "forecast_vol": f(forecast_vol), "horizon": int(horizon_days), "iv": f(iv_ex), "hv30": f(hv30)}


def expiry_stats(book: Book, spot: float, T, sigma_iv, mu: float, sigma_hv=None, n_grid: int = GRID_POINTS) -> dict:
    """Expiry statistics of each position at expiry_used (per share): max_profit / max_loss (inf = unlimited; loss
    positive), breakevens (n, L+1 NaN-padded), pop, prob_max_profit, ev_iv (lognormal σ sigma_iv, drift mu), ev_hv
    (σ sigma_hv, drift 0; NaN where unknown). The one implementation behind the calculator and the screeners.

    Unlimited profit / loss: exactly when the position is net long / short shares on the upside (Book.upside).
    A book whose legs all expire at expiry_used is piecewise linear: exact (linear_profile). Otherwise later legs are
    valued by BSM at their sigma: PoP from the sign of the P/L on the lognormal grid (n_grid points, ±6σ); EV = the
    closed form of the expiring legs + stock − debit plus the grid integral of the later legs (smooth); max profit /
    loss = the extremes of the P/L at 0, every strike, the grid and FAR_MULT × max(spot, strikes).
    """
    n, L = book.K.shape
    T = np.broadcast_to(np.asarray(T, dtype=float), (n,))
    sigma_iv = np.broadcast_to(np.asarray(sigma_iv, dtype=float), (n,))
    if book.linear:
        return linear_profile(book.K, book.is_call, book.qty, book.stock, book.debit, spot, T, sigma_iv, mu, sigma_hv)
    expiring = np.where(book.tau > 0, 0.0, book.qty)

    def ev(sig, m):
        z, P = prob.grid(spot, T, sig, m, n=n_grid)
        lin_ev = linear_ev(book.K, book.is_call, expiring, book.stock, book.debit, spot, T, sig, m)
        return z, P, lin_ev + prob.ev_on_grid(z, book._parts(P)[1])

    z, P, ev_iv = ev(sigma_iv, mu)
    vals = book.pnl(P)
    pop = prob.pop_ev_on_grid(z, vals)[0]
    ev_hv = _ev_hv(sigma_hv, n, lambda sig: ev(sig, 0.0)[2])
    far = FAR_MULT * np.maximum(spot, book.K.max(axis=1, initial=0.0))
    ends = book.pnl(np.concatenate([np.zeros((n, 1)), book.K, far[:, None]], axis=1))
    y_max = np.maximum(vals.max(axis=1), ends.max(axis=1))
    y_min = np.minimum(vals.min(axis=1), ends.min(axis=1))
    up = book.upside
    pos = vals > 0
    a, b = vals[:, :-1], vals[:, 1:]
    with np.errstate(divide="ignore", invalid="ignore"):
        xc = np.where(pos[:, :-1] != pos[:, 1:], P[:, :-1] + (P[:, 1:] - P[:, :-1]) * a / (a - b), np.nan)
    return {"max_profit": np.where(up > _EPS, np.inf, y_max), "max_loss": np.where(up < -_EPS, np.inf, -y_min),
            "breakevens": np.sort(xc, axis=1)[:, :L + 1], "pop": pop, "prob_max_profit": np.full(n, np.nan),
            "ev_iv": ev_iv, "ev_hv": ev_hv}
