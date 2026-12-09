"""/api/market/overview."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query

from ..services import market, signal_score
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
async def scorecard(expiries: Literal["near", "week", "all"] = "all",
                    sign_model: Literal["naive", "otm_customer", "covered_call"] = "naive"):
    """SignalScorecard: each logged dealer-positioning signal judged against chance, per symbol and pooled."""
    return await respond(signal_score.scorecard, expiries, sign_model)
