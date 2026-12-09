"""Gamma walls in the session: strength, distance, status from today's price action and a plain zone description.
Pure functions.

Sides: the call wall (at/above spot) acts as resistance, the put wall (at/below spot) as support (analytics/gex.walls
"sides"). "Beyond" a wall is above the call wall / below the put wall.

Status (constants below; evaluated over today's regular-session 1-minute closes in order, then the live spot):
- testing: price within max(TESTING_PCT of the wall, TESTING_STEP_FRACTION × the strike step) of the wall.
- held: the wall was tested and price then moved back away from it by ≥ HELD_AWAY_PCT on the defended side, without a
  1-minute close beyond it.
- broken: a 1-minute close beyond the wall by ≥ BROKEN_PCT (stays broken until price is back at the wall on the side
  it defends: testing again).
- approaching: none of the above holds now, price is within APPROACH_PCT of the wall on the defended side and is
  closer to it than APPROACH_MINUTES ago.
- away: otherwise (also when no session bars are known and the spot is not at the wall).
Strength = |wall GEX| / Σ|GEX| over every contract of the chosen expiries; bucket ≥ 15% strong, ≥ 5% moderate, else
weak (the bucket phase-2 hold rates are kept per).
The zone text names the gamma regime beyond the wall from the net GEX profile ZONE_PROBE_PCT past it, never a fixed
assumption.
"""
from __future__ import annotations

from typing import Sequence

import numpy as np

TESTING_PCT = 0.0010
TESTING_STEP_FRACTION = 0.25
APPROACH_PCT = 0.005
APPROACH_MINUTES = 15
HELD_AWAY_PCT = 0.0025
BROKEN_PCT = 0.0010
ZONE_PROBE_PCT = 0.005
STRENGTH_BUCKETS = ((0.15, "strong"), (0.05, "moderate"), (0.0, "weak"))
STATUSES = ("approaching", "testing", "held", "broken", "away")


def strike_step(strikes: Sequence[float], spot: float) -> float:
    """The usual strike spacing near spot: the median gap between listed strikes within ±10% of it (all strikes when
    fewer than two are there); 0 without two strikes."""
    k = np.unique(np.asarray(strikes, dtype=float))
    near = k[np.abs(k / spot - 1) <= 0.10]
    k = near if len(near) >= 2 else k
    return float(np.median(np.diff(k))) if len(k) >= 2 else 0.0


def strength_bucket(strength: float | None) -> str | None:
    if strength is None:
        return None
    return next(name for lo, name in STRENGTH_BUCKETS if strength >= lo)


def beyond(side: str, wall: float, p: float) -> float:
    """Signed fraction past the wall: > 0 beyond it, < 0 on the side it defends."""
    return (p - wall) / wall if side == "call" else (wall - p) / wall


def band(wall: float, step: float) -> float:
    """The testing band around a wall: max(TESTING_PCT of it, TESTING_STEP_FRACTION × the strike step)."""
    return max(TESTING_PCT * wall, TESTING_STEP_FRACTION * step)


def status(side: str, wall: float, closes: Sequence[float], spot: float, step: float,
           close_ago: float | None) -> str:
    """The wall's status (module docstring). ``closes``: today's 1-minute closes in time order; ``close_ago``: the
    close APPROACH_MINUTES ago (None when unknown)."""
    b = band(wall, step)

    def at_wall(p: float, state: str) -> bool:     # after a break, only a return to the defended side re-tests it
        return abs(p - wall) <= b and not (state == "broken" and beyond(side, wall, p) > 0)

    state = "away"
    for p in closes:
        if beyond(side, wall, p) >= BROKEN_PCT:
            state = "broken"
        elif at_wall(p, state):
            state = "testing"
        elif state == "testing" and beyond(side, wall, p) <= -HELD_AWAY_PCT:
            state = "held"
    if at_wall(spot, state):
        state = "testing"
    elif state == "testing" and beyond(side, wall, spot) <= -HELD_AWAY_PCT:
        state = "held"
    if state in ("testing", "broken"):
        return state
    x = beyond(side, wall, spot)
    if -APPROACH_PCT <= x < 0 and close_ago is not None and beyond(side, wall, close_ago) < x:
        return "approaching"
    return state


def regime_beyond(side: str, wall: float, grid, profile) -> str | None:
    """long_gamma / short_gamma of the net GEX profile ZONE_PROBE_PCT past the wall (None: flat or off the grid)."""
    x = wall * (1 + ZONE_PROBE_PCT if side == "call" else 1 - ZONE_PROBE_PCT)
    g = np.asarray(grid, dtype=float)
    if not len(g) or x < g[0] or x > g[-1]:
        return None
    v = float(np.interp(x, g, np.asarray(profile, dtype=float)))
    return None if v == 0 else ("long_gamma" if v > 0 else "short_gamma")


def zone_text(side: str, wall: float, beyond: str | None) -> str:
    """e.g. "715: support until broken; below it, dealers are short gamma — moves speed up"."""
    role, where = ("resistance", "above") if side == "call" else ("support", "below")
    what = {"short_gamma": "dealers are short gamma — moves speed up",
            "long_gamma": "dealers are long gamma — moves are damped"}.get(beyond or "", "dealer gamma is about flat")
    return f"{wall:g}: {role} until broken; {where} it, {what}"
