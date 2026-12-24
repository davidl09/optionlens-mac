"""Dealer gamma exposure (GEX) of a stored option chain. Pure and vectorised.

GEX of one contract, in $ per 1% move of the underlying: gamma (per share) × OI × 100 × spot² × 0.01 × the dealer
sign of the contract (an estimate of who is on which side, `dealer_sign`). The default ("naive") convention:
customers are net long puts and net short calls, so dealers are long the calls (+) and short the puts (−). Net GEX > 0:
dealers are long gamma and hedge against moves (dampening); < 0: they hedge with moves (amplifying). The gamma flip
is the spot level where the chain's total net GEX, recomputed with each contract's Black-Scholes gamma at that spot
(its IV and time to expiry), crosses zero.

Contracts with OI but neither a source gamma nor an IV to compute one (no usable quote) are left out and counted
(`contracts_without_gamma`, located by `without_gamma`); no contract is left out for its moneyness.

Dealer sign models (`SIGN_MODELS`; +1 = dealers long the contract, −1 = short, 0 = not attributed):
- naive: calls +1, puts −1 (customers sell calls, buy puts: the classic GEX convention).
- otm_customer: customers BUY out-of-the-money options on both sides (lottery calls, protective puts), so dealers
  are short every OTM contract (calls with strike ≥ spot, puts with strike ≤ spot: −1) and long the in-the-money
  ones (+1: by put-call parity an ITM call is the OTM put of its strike plus stock, the leg customers actually
  bought or sold against; ITM OI is mostly old OTM positions customers have since sold back or rolled).
- covered_call: customers WRITE calls above the money (covered-call / buy-write funds, overwriting) and buy puts:
  calls with strike ≥ spot +1, puts −1, and calls below spot 0. It differs from naive only on in-the-money calls:
  naive counts every call as customer-sold; call writing happens at strikes at/above spot, so ITM call OI (mostly
  bought calls that moved ITM, or parity trades) is not attributed to either side.
- flow: measured, not assumed (analytics/flow.py): dealers take the other side of each contract's customer flow of
  the last two weeks, sorted into buys and sells from successive chain snapshots, where it is one-sided enough;
  other contracts keep the naive side. Needs the chain's flow (ChainArrays.flow_buy / flow_sell): without it, naive.
The sign is set at the current spot (positions do not change side when the price moves), also for the profile.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal, Sequence, get_args

import numpy as np

from . import bs, flow
from .chain import ChainArrays

CONTRACT = 100            # shares per contract
MOVE = 0.01               # GEX is $ per 1% move
FLIP_RANGE = 0.20         # the flip is searched within spot ± 20%
FLIP_STEPS = 161          # grid points (0.25% apart)
EXPIRY_SETS = ("all", "near", "week", "30d")
SignModel = Literal["naive", "otm_customer", "covered_call", "flow"]   # the API's type of a sign model
SIGN_MODELS: tuple[str, ...] = get_args(SignModel)


def dealer_sign(strike, is_call, spot: float, model: str = "naive", flow_bs=None) -> np.ndarray:
    """Per contract: +1 dealers long, −1 dealers short, 0 not attributed (module docstring). ``flow_bs``: (customer
    buys, sells) per contract for the flow model."""
    c, k = np.asarray(is_call, dtype=bool), np.asarray(strike, dtype=float)
    if model == "flow":
        return np.where(c, 1.0, -1.0) if flow_bs is None else flow.dealer_side(flow_bs[0], flow_bs[1], c)
    if model == "naive":
        return np.where(c, 1.0, -1.0)
    if model == "otm_customer":
        return np.where(np.where(c, k >= spot, k <= spot), -1.0, 1.0)
    if model == "covered_call":
        return np.where(c, np.where(k >= spot, 1.0, 0.0), -1.0)
    raise ValueError(f"sign_model must be one of {', '.join(SIGN_MODELS)}")


def signs(ca: ChainArrays, spot: float, model: str) -> np.ndarray:
    """dealer_sign of every chain row (the flow model with the chain's measured flow)."""
    bs_ = None if ca.flow_buy is None or ca.flow_sell is None else (ca.flow_buy, ca.flow_sell)
    return dealer_sign(ca.strike, ca.is_call, spot, model, bs_)


def contract_gex(gamma, oi, spot, is_call=None, sign=None):
    """Signed dealer GEX per contract row ($ per 1% move): ``sign`` (dealer_sign), else naive from ``is_call`` (calls
    +, puts −). ``spot`` may be an array broadcasting against the rows (a grid of hypothetical spots, shape (m, 1))."""
    if sign is None:
        sign = np.where(np.asarray(is_call, dtype=bool), 1.0, -1.0)
    s = np.asarray(spot, dtype=float)
    return np.asarray(sign, dtype=float) * np.asarray(gamma, dtype=float) * np.asarray(oi, dtype=float) \
        * CONTRACT * s * s * MOVE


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


def strike_sums(strike, **columns) -> dict[str, np.ndarray]:
    """Per listed strike (ascending): ``strike`` and each column summed over the strike's contract rows."""
    k, inv = np.unique(np.asarray(strike, dtype=float), return_inverse=True)
    return {"strike": k, **{n: np.bincount(inv, weights=np.asarray(v, dtype=float), minlength=len(k))
                            for n, v in columns.items()}}


def by_strike(strike, is_call, gex, oi) -> dict[str, np.ndarray]:
    """Per listed strike (ascending): call_gex, put_gex, net_gex, call_oi, put_oi."""
    c = np.asarray(is_call, dtype=bool)
    g, o = np.asarray(gex, dtype=float), np.asarray(oi, dtype=float)
    out = strike_sums(strike, call_gex=np.where(c, g, 0.0), put_gex=np.where(c, 0.0, g),
                      call_oi=np.where(c, o, 0.0), put_oi=np.where(c, 0.0, o))
    return {"strike": out["strike"], "call_gex": out["call_gex"], "put_gex": out["put_gex"],
            "net_gex": out["call_gex"] + out["put_gex"], "call_oi": out["call_oi"], "put_oi": out["put_oi"]}


WALL_RULES = ("sides", "largest")


def walls(call_gex, put_gex, strike=None, spot: float | None = None, rule: str = "sides") -> tuple[int | None, int | None]:
    """(index of the call wall, index of the put wall); None when there is no such strike. ``rule``:
    "sides" (support / resistance): the call wall is the largest call GEX (by size: with the naive signs the largest
    positive) at or above ``spot``, the put wall the largest put GEX (naive: the most negative) at or below it;
    "largest": the largest of each anywhere in the chain."""
    if rule not in WALL_RULES:
        raise ValueError(f"walls must be one of {', '.join(WALL_RULES)}")
    c, p = np.asarray(call_gex, dtype=float), np.asarray(put_gex, dtype=float)
    if rule == "sides":
        k = np.asarray(strike, dtype=float)
        c, p = np.where(k >= spot, c, 0.0), np.where(k <= spot, p, 0.0)
    c, p = np.abs(c), np.abs(p)
    cw = int(np.argmax(c)) if len(c) and c.max() > 0 else None
    pw = int(np.argmax(p)) if len(p) and p.max() > 0 else None
    return cw, pw


def flip_grid(spot: float) -> np.ndarray:
    """The hypothetical spots the flip is searched on: spot ± FLIP_RANGE in FLIP_STEPS points."""
    return spot * np.linspace(1 - FLIP_RANGE, 1 + FLIP_RANGE, FLIP_STEPS)


def gamma_grid(spots, strike, t, iv, r: float, q: float) -> np.ndarray:
    """(m spots × n contracts) Black-Scholes gamma of each contract (its IV and years to expiry) at each spot; 0 for a
    contract without time or IV. bs.gamma's formula with the per-contract terms computed once (the grid is large)."""
    s = np.asarray(spots, dtype=float)
    k, t, v = (np.asarray(x, dtype=float).reshape(-1) for x in (strike, t, iv))
    live = (t > 0) & (v > 0) & (k > 0)
    tl, vl = np.where(live, t, 1.0), np.where(live, v, 1.0)
    b = vl * np.sqrt(tl)
    a = (r - q + 0.5 * vl * vl) * tl - np.log(np.where(live, k, 1.0))
    # in place on one (m × n) buffer: x = d1/√2, then φ(d1)·e^(-qT)/(σ√T)/s (a grid this size is memory-bound)
    x = np.log(s)[:, None] + a[None, :]
    x *= (np.sqrt(0.5) / b)[None, :]
    np.square(x, out=x)
    np.negative(x, out=x)
    np.exp(x, out=x)
    x *= (np.where(live, np.exp(-q * tl), 0.0) / (b * np.sqrt(2 * np.pi)))[None, :]
    x /= s[:, None]
    return x


NEGLIGIBLE_D1 = 12.0      # φ(12) ≈ 2e-32: a contract this many σ from every grid spot adds no gamma there


def _reaches(spots, strike, t, iv, r: float, q: float) -> np.ndarray:
    """Per contract: has gamma anywhere on ``spots`` (|d1| < NEGLIGIBLE_D1 at the grid spot nearest its strike, with
    its drift's room), so a far strike's all-but-zero column is left out of the grid."""
    s = np.asarray(spots, dtype=float)
    k, t, v = (np.asarray(x, dtype=float) for x in (strike, t, iv))
    with np.errstate(divide="ignore", invalid="ignore"):
        b = v * np.sqrt(t)
        near = np.clip(k, s.min(), s.max())
        d1 = (np.abs(np.log(near / k)) - np.abs((r - q + 0.5 * v * v) * t)) / b
    return ~(d1 >= NEGLIGIBLE_D1)


def profile(spots, grid, weight) -> np.ndarray:
    """Total net GEX at each spot of a gamma_grid: Σ gamma × weight (dealer sign × OI) × 100 × spot² × 0.01."""
    s = np.asarray(spots, dtype=float)
    return (grid @ np.asarray(weight, dtype=float)) * CONTRACT * s * s * MOVE


def net_gex_profile(spots, strike, t, iv, is_call, oi, r: float, q: float, sign=None) -> np.ndarray:
    """Total net GEX at each hypothetical spot: every contract's Black-Scholes gamma at that spot (its IV and time to
    expiry), signed (``sign``, else naive) and scaled as contract_gex."""
    sg = np.where(np.asarray(is_call, dtype=bool), 1.0, -1.0) if sign is None else np.asarray(sign, dtype=float)
    return profile(spots, gamma_grid(spots, strike, t, iv, r, q), sg * np.asarray(oi, dtype=float))


@dataclass(frozen=True)
class Profiles:
    """The flip grid's gamma of every chain row that has an IV and time left (computed once per request; each expiry
    set, OI case and sign model is then one matrix-vector product)."""
    grid: np.ndarray        # hypothetical spots
    rows: np.ndarray        # bool per chain row: a column of `gamma`
    gamma: np.ndarray       # (len(grid), rows.sum())

    @classmethod
    def of(cls, ca: ChainArrays) -> "Profiles":
        grid = flip_grid(ca.spot)
        rows = np.isfinite(ca.iv) & (ca.iv > 0) & (ca.t > 0) & _reaches(grid, ca.strike, ca.t, ca.iv, ca.r, ca.q)
        return cls(grid, rows, gamma_grid(grid, ca.strike[rows], ca.t[rows], ca.iv[rows], ca.r, ca.q))

    def net(self, weight) -> np.ndarray:
        """The net GEX profile for per-chain-row weights (dealer sign × OI; 0 = left out)."""
        return profile(self.grid, self.gamma, np.asarray(weight, dtype=float)[self.rows])

    def flip(self, spot: float, weight) -> tuple[float | None, str | None]:
        """(flip, why none) of the weighted rows."""
        w = np.asarray(weight, dtype=float)
        if not (self.rows & (w != 0)).any():
            return None, "no contract with open interest and an IV on these expiries"
        f = gamma_flip(spot, self.grid, self.net(w))
        return f, None if f is not None else f"net GEX does not change sign within ±{FLIP_RANGE:.0%} of spot"


def gamma_flip(spot: float, spots, net) -> float | None:
    """The zero crossing of the net GEX profile nearest ``spot`` (linear between grid points); None without one."""
    x, y = np.asarray(spots, dtype=float), np.asarray(net, dtype=float)
    out: list[float] = [float(xi) for xi, yi in zip(x, y) if yi == 0]
    i = np.nonzero(y[:-1] * y[1:] < 0)[0]
    out += (x[i] - y[i] * (x[i + 1] - x[i]) / (y[i + 1] - y[i])).tolist()
    return min(out, key=lambda v: abs(v - spot)) if out else None


def transition_zone(flips) -> list[float] | None:
    """[lowest, highest] of the flips that exist (the band the gamma regime changes in), None without any."""
    xs = [f for f in flips if f is not None]
    return [min(xs), max(xs)] if xs else None


def gamma_clock(prices, elapsed, strike, t, iv, weight, r: float, q: float) -> np.ndarray:
    """(times × prices) total net GEX with each contract's years to expiry shrunk by ``elapsed`` (years from now;
    a contract expired by then has no gamma): how the gamma map changes toward the close."""
    p = np.asarray(prices, dtype=float)
    t = np.asarray(t, dtype=float)
    return np.array([profile(p, gamma_grid(p, strike, np.maximum(t - e, 0.0), iv, r, q), weight)
                     for e in np.asarray(elapsed, dtype=float)]).reshape(len(elapsed), len(p))


def gamma_now(ca: ChainArrays) -> np.ndarray:
    """Per-share gamma at the chain's spot: the stored gamma (source or engine-computed), else Black-Scholes from the
    row's IV (NaN without either)."""
    model = np.where(np.isfinite(ca.iv) & (ca.iv > 0), bs.gamma(ca.spot, ca.strike, ca.t, ca.r, ca.q, ca.iv), np.nan)
    return np.where(np.isfinite(ca.gamma), ca.gamma, model)


def exposure(ca: ChainArrays, expiries: Sequence[date], strike_range: float | None, wall_rule: str = "sides",
             sign_model: str = "naive", oi=None, profiles: Profiles | None = None) -> dict:
    """GEX of the chain's contracts on ``expiries``: by strike (rows within spot ± ``strike_range``, a fraction;
    None = every stored strike), totals, walls and the gamma flip (all over every strike of those expiries), with the
    dealer signs of ``sign_model`` and per-row open interest ``oi`` (default: the chain's). ``profiles``: a
    Profiles.of(ca) to share between calls."""
    spot = ca.spot
    oi_ = ca.oi if oi is None else np.asarray(oi, dtype=float)
    on = np.isin(ca.exp_idx, [ca.expiries.index(e) for e in expiries]) & (oi_ > 0)
    sign = signs(ca, spot, sign_model)
    g = gamma_now(ca)
    rows = on & np.isfinite(g)
    gex = contract_gex(g[rows], oi_[rows], spot, sign=sign[rows])
    k = by_strike(ca.strike[rows], ca.is_call[rows], gex, oi_[rows])
    cw, pw = walls(k["call_gex"], k["put_gex"], k["strike"], spot, wall_rule)
    prof = profiles or Profiles.of(ca)
    flip, reason = prof.flip(spot, np.where(on, sign * oi_, 0.0))
    total = float(gex.sum())
    shown = np.ones(len(k["strike"]), bool) if strike_range is None else np.abs(k["strike"] / spot - 1) <= strike_range
    wall = lambda i, key: None if i is None else {"strike": float(k["strike"][i]), "gex": float(k[key][i])}  # noqa: E731
    return {
        "spot": spot,
        "strikes": [{key: float(k[key][i]) for key in k} for i in np.nonzero(shown)[0]],
        "total_net_gex": total, "total_call_gex": float(k["call_gex"].sum()), "total_put_gex": float(k["put_gex"].sum()),
        "regime": None if total == 0 else ("long_gamma" if total > 0 else "short_gamma"),
        "call_wall": wall(cw, "call_gex"), "put_wall": wall(pw, "put_gex"),
        "flip": flip, "flip_pct": None if flip is None else flip / spot - 1, "flip_reason": reason,
        "spot_above_flip": None if flip is None else spot > flip,
        "contracts": int(rows.sum()), "contracts_without_gamma": int((on & ~np.isfinite(g)).sum()),
        "without_gamma": without_gamma(ca, on & ~np.isfinite(g), oi_[on].sum(), oi_),
    }


def without_gamma(ca: ChainArrays, miss: np.ndarray, oi_total: float, oi) -> dict:
    """Where the contracts left out of GEX are (``miss``: OI > 0 but neither a source gamma nor an IV to compute one,
    i.e. no usable quote; nothing is excluded for moneyness): their share of the selected OI, how many are in / out
    of the money, how many lie within ±5% of spot, and the nearest one's distance (fraction of spot)."""
    k, c = ca.strike[miss], ca.is_call[miss]
    dist = np.abs(k / ca.spot - 1)
    itm = np.where(c, k < ca.spot, k > ca.spot)
    return {"oi_share": float(oi[miss].sum() / oi_total) if oi_total > 0 else 0.0,
            "itm": int(itm.sum()), "otm": int((~itm).sum()), "within_5pct": int((dist <= 0.05).sum()),
            "nearest_pct": float(dist.min()) if dist.size else None}
