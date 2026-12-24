"""How old a chain's open interest is, and an intraday band for it. Pure functions.

Open interest is a once-a-day count: OCC publishes each session's closing OI early the next morning, and the chain
sources (IBKR, Questrade, CBOE) report that figure all day. So the OI in a chain fetched at time f is as of the
regular close of the trading day before d, where d is f's New York date when f is at/after OCC_PUBLISHED, else the
day before; rolled forward to a trading day (a weekend fetch reads Friday's OI). The chain's `volume` belongs to the
session of its quotes (iv_rule.session_start): only when that session is after the OI's date is it trading the OI does
not include yet.

Intraday band per contract: [max(0, OI − volume), OI + volume] (every contract traded today closed / opened a
position), midpoint the reported OI. Without volume after the OI date the band is the OI itself.

No source offers intraday OI: OCC counts positions once per session. What a reader of levels built on it needs is
`warning`: when the stored chain's OI is older than the latest OI already published (the chain predates the morning
update: levels move at the next chain fetch), or when today's volume, not in the OI yet, puts a level in a range.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta

import numpy as np

from .calendar import NY, TradingCalendar
from .iv_rule import session_start

OCC_PUBLISHED = time(7, 0)


def oi_asof(fetched: datetime, cal: TradingCalendar) -> datetime:
    """The regular close the OI of a chain fetched at ``fetched`` is from."""
    ts = fetched.astimezone(NY)
    d = ts.date() if ts.time() >= OCC_PUBLISHED else ts.date() - timedelta(days=1)
    if not cal.is_trading_day(d):
        d = cal.next_trading_day(d)
    day = cal.prev_trading_day(d)
    return datetime.combine(day, cal.close_time(day), NY)


def volume_is_new(fetched: datetime, oi_at: datetime, cal: TradingCalendar) -> bool:
    """Whether the chain's volume is from a session after the OI's date (trading the OI does not hold yet)."""
    return session_start(fetched, cal).date() > oi_at.astimezone(NY).date()


def band(oi, volume, new_volume: bool) -> tuple[np.ndarray, np.ndarray]:
    """(low, high) OI per contract."""
    o = np.asarray(oi, dtype=float)
    v = np.nan_to_num(np.asarray(volume, dtype=float)) if new_volume else np.zeros(o.shape)
    return np.maximum(o - v, 0.0), o + v


def warning(oi_at: datetime, latest_oi_at: datetime, ranges: dict[str, list[float] | None]) -> str | None:
    """One sentence on how far levels built on this OI can be trusted, or None when the OI is the latest published and
    today's volume cannot move any level. ``oi_at``: the chain's OI close (oi_asof of its fetch); ``latest_oi_at``:
    oi_asof of now; ``ranges``: {level name: [min, max] over the OI band} (a range of zero width moves nothing)."""
    day = f"{oi_at.astimezone(NY):%Y-%m-%d}"
    if oi_at < latest_oi_at:
        return (f"Open interest is from the {day} close, but the {latest_oi_at.astimezone(NY):%Y-%m-%d} close's is "
                "already published: these levels will move when the chain is next fetched.")
    moving = [f"{name} {lo:,.2f}–{hi:,.2f}" for name, r in ranges.items() if r and (lo := r[0]) != (hi := r[1])]
    if not moving:
        return None
    return (f"Open interest is from the {day} close and leaves out today's trading; with today's volume opening or "
            f"closing positions: {', '.join(moving)}. The next session's OI settles them.")
