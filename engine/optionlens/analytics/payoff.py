"""Strategy calculator engine behind POST /api/calc/strategy (CalcResult, SPEC §8 calculator).

The caller resolves each Leg's price (default mid) and IV (default contract IV). Curves are P/L in
dollars (value − entry cost). The expiry curve is taken at the nearest option expiry (expiry_used): legs expiring
then are worth intrinsic; later legs are valued with BSM at 16:00 ET that day at their vol model (+ iv_shift).
Max profit / loss, PoP and EV are pricing.expiry_stats of that curve — the same model as the strategy screeners and
trade ideas: IV measure σ = ``atm_iv`` (the ATM IV of expiry_used; None: the mean IV of the legs expiring then)
+ iv_shift, drift r − q; forecast measure (EV (forecast), key ev_hv; drift 0) pricing.hv_distribution: the volatility
``forecast`` to expiry_used (analytics/vol_forecast.py; default trailing ``hv30``) at the ATM IV before iv_shift, plus
the market-implied earnings variance J of ``event`` when the earnings reaction falls in (now, expiry_used] (ev_hv_basis
"<method>+earnings"); ev_vol_basis: pricing.vol_basis.

``vol`` (pricing.LegVol) is the IV model: default each leg's own IV at every date; event_vol.CrushVol models the
earnings IV crush. ``reaction``: the next earnings reaction session; ``event``: its estimate (event_vol.EventVol).
When the reaction falls in (now, expiry_used] and there is no estimate, EV (forecast) is not computed and ev_hv_reason says
so. Per leg: iv_eval / iv_expiry = the volatility the leg is valued with at the evaluation date / at expiry_used
(incl. iv_shift; None when expired then or stock) and the leg's position greeks. vega_by_expiry: Σ leg vega per
expiry (sums to greeks.vega).
"""
from __future__ import annotations

import math
from datetime import date, datetime
from typing import Sequence

import numpy as np

from .calendar import NY, close_dt, year_fraction_to_expiry
from .event_vol import EventVol, event_ahead
from .vol_forecast import VolForecast
from .pricing import (GREEKS, OPTION_MULT, Book, Leg, LegVol, distribution_iv, ex_event_iv, expiry_stats, hv_distribution,
                      leg_greeks, leg_sigma, net_cost, upside_shares, value_at, vol_basis)

TABLE_ROWS = 15


def _pnl_fn(legs: Sequence[Leg], at: datetime, r: float, q: float, shift: float, cost: float, vol: LegVol | None):
    return lambda S: value_at(legs, S, at, r, q, shift, vol) - cost


def _sigma_at(l: Leg, at: datetime | None, shift: float, vol: LegVol | None) -> float | None:
    if l.kind != "option" or l.iv is None or at is None or close_dt(l.expiry) <= at:
        return None
    return float(leg_sigma(l, at, shift, vol))


MIN_HALF = 0.02           # options: the default range is at least spot ± 2%
STOCK_HALF = 0.20         # stock only: spot ± 20%
STRIKE_MARGIN = 1.5       # the range reaches 1.5× the farthest strike's distance from spot


def default_range(opts: Sequence[Leg], spot: float, now: datetime, iv_shift: float, hv30: float | None) -> tuple[float, float]:
    """The P/L chart's default price range, sized to the position: spot ± the largest of 3σ√T to the last expiry, 1.5×
    the farthest strike's distance and 2% (a 0DTE butterfly gets a few dollars around its strikes, not ±20%); stock
    only: ±20%."""
    if not opts:
        half = STOCK_HALF
    else:
        ivs = [l.iv + iv_shift for l in opts if l.iv is not None]
        sig = float(np.mean(ivs)) if ivs else (hv30 or 0.0)
        T = year_fraction_to_expiry(max(l.expiry for l in opts), now)
        reach = max(abs(l.strike / spot - 1.0) for l in opts) * STRIKE_MARGIN
        half = max(MIN_HALF, 3.0 * sig * math.sqrt(T), reach)
    return max(spot * (1.0 - half), spot * 0.01), spot * (1.0 + half)


def _breakevens(x: np.ndarray, y: np.ndarray) -> list[float]:
    out = []
    pos = y > 0
    for i in np.nonzero(pos[:-1] != pos[1:])[0]:
        a, b = y[i], y[i + 1]
        out.append(float(x[i] + (x[i + 1] - x[i]) * a / (a - b)))
    return out


def calculate(legs: Sequence[Leg], spot: float, now: datetime, r: float, q: float, *,
              hv30: float | None = None, iv_shift: float = 0.0, eval_date: date | None = None,
              price_range: tuple[float, float] | None = None, points: int = 121,
              atm_iv: float | None = None, asof: datetime | None = None, vol: LegVol | None = None,
              reaction: date | None = None, event: EventVol | None = None,
              forecast: VolForecast | None = None) -> dict:
    """CalcResult (types.ts). ``legs`` must carry price; option legs need iv unless expired."""
    legs = list(legs)
    forecast = forecast or VolForecast.trailing(hv30)
    hv30 = hv30 if hv30 is not None else forecast.hv30
    cost = net_cost(legs)
    opts = [l for l in legs if l.kind == "option"]
    first_exp = min((l.expiry for l in opts), default=None)
    exp_at = close_dt(first_exp) if first_exp else None

    if price_range is None:
        price_range = default_range(opts, spot, now, iv_shift, hv30)
    lo, hi = price_range
    prices = np.linspace(lo, hi, max(int(points), 2))

    eval_at = now if eval_date is None or eval_date <= now.astimezone(NY).date() else close_dt(eval_date)
    pnl_today = _pnl_fn(legs, now, r, q, iv_shift, cost, vol)
    pnl_eval = _pnl_fn(legs, eval_at, r, q, iv_shift, cost, vol)
    book = Book.of_legs(legs, exp_at, r, q, iv_shift, vol) if exp_at else None
    pnl_exp = (lambda S: book.pnl(np.asarray(S, dtype=float)[None, :])[0] * OPTION_MULT) if book else pnl_today

    strikes = np.array(sorted({l.strike for l in opts}), dtype=float)
    dense = np.unique(np.concatenate([np.linspace(lo, hi, 2001), strikes[(strikes >= lo) & (strikes <= hi)]]))
    max_profit = max_loss = pop = ev_iv = ev_hv = ev_hv_basis = ev_hv_reason = ev_vol_basis = None
    if book is not None:
        T = year_fraction_to_expiry(first_exp, now)
        front = [[l.iv for l in opts if l.expiry == first_exp and l.iv is not None] or [np.nan]]
        iv0 = float(distribution_iv(np.nan if atm_iv is None else atm_iv, front)[0])
        sig = max(iv0 + iv_shift, 1e-4)
        ahead = event_ahead(reaction, now, first_exp)
        J = event.variance if event else None
        hv_sig, basis, fc_vol = hv_distribution(forecast, np.array([T]), np.array([iv0]), ahead, J)
        st = expiry_stats(book, spot, np.array([T]), np.array([sig]), r - q, hv_sig)
        fin = lambda x: None if not np.isfinite(x) else float(x) * OPTION_MULT  # noqa: E731
        max_profit, max_loss = fin(st["max_profit"][0]), fin(st["max_loss"][0])
        pop, ev_iv, ev_hv = float(st["pop"][0]), fin(st["ev_iv"][0]), fin(st["ev_hv"][0])
        ev_hv_basis = basis[0]
        days = (first_exp - now.astimezone(NY).date()).days
        ev_vol_basis = vol_basis(basis[0], float(fc_vol[0]), days,
                                 float(ex_event_iv(np.array([iv0]), np.array([T]), ahead, J)[0]), hv30)
        if ev_hv is None:
            ev_hv_reason = (f"Earnings react {reaction.isoformat()}, before {first_exp.isoformat()}: "
                            "the volatility forecast holds no earnings move" if ahead and J is None else
                            "No volatility forecast: needs 30 days of price history")
    else:   # stock only: the P/L is linear in the price, unlimited both ways
        net = upside_shares(legs)
        y = np.array([pnl_today(np.array([0.0]))[0]])
        max_profit = None if net > 1e-6 else float(y[0])
        max_loss = None if net < -1e-6 else float(-y[0])

    y_exp, y_eval, y_today = pnl_exp(prices), pnl_eval(prices), pnl_today(prices)
    tprices = np.linspace(lo, hi, TABLE_ROWS)
    table = [{"price": float(p), "change_pct": float(p / spot - 1.0), "pnl_expiry": float(a), "pnl_eval": float(b)}
             for p, a, b in zip(tprices, pnl_exp(tprices), pnl_eval(tprices))]
    greeks = leg_greeks(legs, spot, now, r, q, iv_shift, vol)
    out_legs, by_exp = [], {}
    for l, g in zip(legs, greeks):
        d = l.as_dict()
        d["price"] = float(l.price or 0.0)
        d["iv_eval"] = _sigma_at(l, eval_at, iv_shift, vol)
        d["iv_expiry"] = _sigma_at(l, exp_at, iv_shift, vol)
        d["greeks"] = g
        if l.kind == "option":
            by_exp[l.expiry] = by_exp.get(l.expiry, 0.0) + g["vega"]
        out_legs.append(d)
    return {
        "spot": float(spot), "asof": asof, "legs": out_legs, "cost": cost,
        "prices": prices.tolist(), "pnl_expiry": y_exp.tolist(), "pnl_eval": y_eval.tolist(),
        "pnl_today": y_today.tolist(), "breakevens": _breakevens(dense, pnl_exp(dense)),
        "max_profit": max_profit, "max_loss": max_loss, "pop": pop, "ev_iv": ev_iv, "ev_hv": ev_hv,
        "ev_hv_basis": ev_hv_basis, "ev_vol_basis": ev_vol_basis, "ev_hv_reason": ev_hv_reason,
        "greeks": {k: float(sum(g[k] for g in greeks)) for k in GREEKS},
        "vega_by_expiry": [{"expiry": e, "vega": v} for e, v in sorted(by_exp.items())], "table": table,
        "expiry_used": first_exp,
    }
