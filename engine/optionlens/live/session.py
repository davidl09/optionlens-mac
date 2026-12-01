"""The live-quote view of a market's session (analytics/sessions.py is the one definition of the hours):
"regular" (stocks and options live), "extended" (pre-market / after-hours: stock quotes only), "overnight" (the US
overnight session: stock quotes only), else "closed"."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from ..analytics import sessions
from ..analytics.calendar import NY

Session = Literal["regular", "extended", "overnight", "closed"]


def session_at(ts: datetime, market: str = "US") -> Session:
    kind = sessions.live_kind_at(ts, market)
    if kind is None:
        return "closed"
    return "extended" if kind in ("pre", "post") else kind


def options_trade(session: Session) -> bool:
    """Whether listed options trade in `session` (the regular session only, in every market)."""
    return session == "regular"


def next_live_start(ts: datetime, market: str = "US") -> datetime:
    """When live quotes of `market` next start after a closed moment `ts` (its next session's start, New York time)."""
    return sessions.next_start(ts, market).astimezone(NY)
