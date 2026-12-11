"""Dealer vanna and charm exposure and the hedge flows they imply. Pure and vectorised.

Every figure uses the dealer signs of analytics/gex.py (`weight` = dealer sign × open interest per contract), the
contract multiplier (100) and each contract's Black-Scholes greeks at its IV and its years to the 16:00 ET close of
expiry measured from now (one `t` for GEX, vanna and charm: services/symbol_gex.at_spot). Dealer delta in shares =
weight × delta × 100; in $ × spot.

- Vanna exposure ($): the change of dealers' $-delta for a 1 vol-point DROP of every IV:
  weight × dDelta/dσ × (−0.01) × 100 × spot.
- Charm exposure ($ per hour): the change of dealers' $-delta as one calendar hour passes (spot and IVs unchanged):
  weight × dDelta/dt × (1 / (365 × 24)) × 100 × spot. Calendar time, as every year fraction in the engine; a 0DTE
  contract's t is its minutes to the close, so its charm is per hour of that.
- Hedge flow ($): dealers trade back to delta-neutral, so flow = −(change of dealers' delta) × spot. Positive = dealers
  BUY the underlying, negative = they sell.
- charm_path: the cumulative hedge flow from now to a horizon (the session's close) with spot and IVs held: the
  integral of charm, taken exactly on a time grid (dealer delta re-read at each step), so the steps add up to
  delta(horizon) − delta(now); a 0DTE contract reaches its intrinsic delta at the close.
- vanna_flows: the hedge flow of an instant IV change of N vol points on every contract (full Black-Scholes
  revaluation, not the linear vanna; IV floored at MIN_IV). N < 0 is a drop.
- event_vanna_flow: the hedge flow when a scheduled event's variance comes out of the IVs (analytics/event_vol: each
  contract whose life contains the event goes from sqrt(b² + J/τ) to its base b at the event instant).
"""
from __future__ import annotations

import numpy as np

from . import bs
from .event_vol import EventVol, split_legs, vol_at
from .gex import CONTRACT

HOUR = 1.0 / (365.0 * 24.0)        # one calendar hour in years
VOL_POINT = 0.01
IV_SHOCKS = (-10, -5, -1, 1, 5, 10)   # vol points: the vanna flows reported
MIN_IV = 0.01


def _f(x) -> np.ndarray:
    return np.asarray(x, dtype=float)


def vanna_exposure(spot: float, strike, t, iv, r: float, q: float, weight) -> np.ndarray:
    """Per contract: change of dealer $-delta for a 1 vol-point IV drop."""
    return _f(weight) * _f(bs.vanna(spot, strike, t, r, q, iv)) * (-VOL_POINT) * CONTRACT * spot


def charm_exposure(spot: float, strike, t, iv, r: float, q: float, is_call, weight) -> np.ndarray:
    """Per contract: change of dealer $-delta per calendar hour passing."""
    return _f(weight) * _f(bs.charm(spot, strike, t, r, q, iv, is_call)) * HOUR * CONTRACT * spot


def _dealer_delta(spot: float, strike, t, iv, r: float, q: float, is_call, weight) -> np.ndarray:
    return _f(weight) * _f(bs.delta(spot, strike, t, r, q, iv, is_call)) * CONTRACT


def vanna_flows(spot: float, strike, t, iv, r: float, q: float, is_call, weight, shocks=IV_SHOCKS) -> list[dict]:
    """[{iv_change_pts, flow}]: the dealers' hedge flow ($, + = buy) of each IV change."""
    iv = _f(iv)
    now = _dealer_delta(spot, strike, t, iv, r, q, is_call, weight).sum()
    out = []
    for pts in shocks:
        moved = _dealer_delta(spot, strike, t, np.maximum(iv + pts * VOL_POINT, MIN_IV), r, q, is_call, weight).sum()
        out.append({"iv_change_pts": pts, "flow": float(-(moved - now) * spot)})
    return out


def charm_path(spot: float, strike, t, iv, r: float, q: float, is_call, weight, horizon: float,
               step: float) -> tuple[np.ndarray, np.ndarray]:
    """(elapsed years, cumulative hedge flow $) at 0, step, 2·step, … and ``horizon`` (years from now), spot and IVs
    held. A contract whose expiry is reached on the way is at its intrinsic delta from then on."""
    t = _f(t)
    elapsed = np.unique(np.append(np.arange(0.0, max(horizon, 0.0), step), max(horizon, 0.0)))
    # every step at once: (steps × contracts)
    deltas = _dealer_delta(spot, strike, np.maximum(np.atleast_1d(t)[None, :] - elapsed[:, None], 0.0), iv, r, q, is_call,
                           weight).reshape(len(elapsed), -1).sum(axis=1)
    return elapsed, -(deltas - deltas[0]) * spot


def event_vanna_flow(spot: float, strike, t, iv, r: float, q: float, is_call, weight, ev: EventVol,
                     until_event: float) -> float:
    """Hedge flow ($, + = buy) when ``ev``'s variance leaves the IVs at its instant, ``until_event`` years from now:
    every contract still alive then is revalued at that time from its pre-event IV to its post-event (base) IV."""
    t, iv = _f(t), _f(iv)
    alive = t > until_event
    tau = np.where(alive, t - until_event, 1.0)
    w = np.where(alive, _f(weight), 0.0)
    pre = vol_at(iv, np.where(alive, t, 1.0), tau, alive, False, ev)
    post = vol_at(iv, np.where(alive, t, 1.0), tau, alive, True, ev)
    before = _dealer_delta(spot, strike, tau, pre, r, q, is_call, w).sum()
    after = _dealer_delta(spot, strike, tau, post, r, q, is_call, w).sum()
    return float(-(after - before) * spot)


def iv_after_event(iv, T, ev: EventVol) -> np.ndarray:
    """The IV an expiry (ATM IV ``iv``, ``T`` years now → expiry, its life containing the event) is left with once the
    event is behind: its base (event_vol.split_legs; floored as there)."""
    base, _, _ = split_legs(iv, T, ev)
    return base
