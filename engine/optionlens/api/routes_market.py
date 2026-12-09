"""/api/market/overview."""
from __future__ import annotations

from fastapi import APIRouter, Query

from ..services import market, symbol_gex
from .deps import respond

router = APIRouter(prefix="/api", tags=["market"])


@router.get("/market/overview")
async def overview():
    return await respond(market.overview)


@router.get("/market/events")
async def events(from_: str | None = Query(None, alias="from"), to: str | None = None):
    """MacroEvents: FOMC statements and CPI releases on days in [from, to] (YYYY-MM-DD; default today → +90 days)."""
    return await respond(market.events, from_, to)


@router.get("/signals/scorecard")
async def scorecard():
    """SignalScorecard: validation statistics of the logged dealer-positioning signals (not collected yet)."""
    return await respond(symbol_gex.scorecard)
