"""Per-symbol dealer gamma exposure payload (types.ts Gex): analytics.gex over the stored current chain."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import numpy as np

from ..analytics import gex
from ..analytics.calendar import now_ny, year_fraction_to_expiry
from ..analytics.chain import ChainArrays
from .errors import BadRequest
from .symbol_options import expiry_list, parse_expiry, require_chain

RANGES = {"15": 0.15, "25": 0.25, "all": None}   # strike rows shown: spot ± 15% / 25% / every stored strike


def at_spot(ca: ChainArrays, spot: float, now: datetime) -> ChainArrays:
    """The chain re-read at a live ``spot`` and time: every contract's gamma from Black-Scholes at that spot with its
    IV and the time left now (the stored gammas belong to the chain's spot and fetch time; near expiry both matter).
    A contract without an IV keeps its stored gamma: better approximate than dropped from its strike."""
    t = np.array([year_fraction_to_expiry(e, now) for e in ca.expiries], dtype=float)
    has_iv = np.isfinite(ca.iv) & (ca.iv > 0)
    return replace(ca, spot=float(spot), t=t[ca.exp_idx], gamma=np.where(has_iv, np.nan, ca.gamma))


def exposure(symbol: str, expiries: str = "all", range_: str = "15", spot: float | None = None,
             walls: str = "sides") -> dict:
    """GEX by strike, totals, call / put walls and the gamma flip. ``expiries``: all | near (0DTE + 1DTE) | week |
    30d | one listed expiry (YYYY-MM-DD); ``range_``: 15 | 25 | all; ``spot``: the renderer's live underlying price
    (gammas and the flip are then recomputed at it and at the current time; OI stays the stored once-a-day count);
    ``walls``: sides (call wall at/above spot, put wall at/below: resistance / support) | largest (anywhere)."""
    if walls not in gex.WALL_RULES:
        raise BadRequest(f"walls must be one of {', '.join(gex.WALL_RULES)}")
    if range_ not in RANGES:
        raise BadRequest(f"range must be one of {', '.join(RANGES)}")
    if spot is not None and not spot > 0:
        raise BadRequest("spot must be positive")
    ca = require_chain(symbol)
    if spot is not None:
        ca = at_spot(ca, spot, now_ny())
    if expiries in gex.EXPIRY_SETS:
        chosen = gex.select_expiries(ca.expiries, ca.asof_date, expiries)
    else:
        chosen = [parse_expiry(ca, expiries, None)]
    return {"symbol": ca.symbol, "asof": ca.asof, "expiries_filter": expiries, "range": range_,
            "expiries": expiry_list(ca), "selected_expiries": chosen,
            "walls": walls, **gex.exposure(ca, chosen, RANGES[range_], walls)}
