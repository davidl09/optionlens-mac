"""Per-symbol dealer gamma exposure payload (types.ts Gex): analytics.gex over the stored current chain."""
from __future__ import annotations

from ..analytics import gex
from .errors import BadRequest
from .symbol_options import expiry_infos, parse_expiry, require_chain

RANGES = {"15": 0.15, "25": 0.25, "all": None}   # strike rows shown: spot ± 15% / 25% / every stored strike


def exposure(symbol: str, expiries: str = "all", range_: str = "15") -> dict:
    """GEX by strike, totals, call / put walls and the gamma flip. ``expiries``: all | near (0DTE + 1DTE) | week |
    30d | one listed expiry (YYYY-MM-DD); ``range_``: 15 | 25 | all."""
    if range_ not in RANGES:
        raise BadRequest(f"range must be one of {', '.join(RANGES)}")
    ca = require_chain(symbol)
    if expiries in gex.EXPIRY_SETS:
        chosen = gex.select_expiries(ca.expiries, ca.asof_date, expiries)
    else:
        chosen = [parse_expiry(ca, expiries, None)]
    return {"symbol": ca.symbol, "asof": ca.asof, "expiries_filter": expiries, "range": range_,
            "expiries": expiry_infos(ca), "selected_expiries": chosen,
            **gex.exposure(ca, chosen, RANGES[range_])}
