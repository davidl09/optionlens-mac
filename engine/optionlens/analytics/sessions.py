"""Trading sessions: the one definition of when each market's listings trade (America/New_York; pure, no I/O).

Every rule about session hours lives here; the live quotes (live/session.py), the intraday bars and charts
(analytics/intraday.py), the extended-hours collection (jobs/extended.py, jobs/scheduler.py), the movers reports, the
renderer (through the session the engine sends with each live quote) and the IBKR bridge (through the sessions in
GET /api/ingest/live-wants) all ask it.

A session window belongs to one trade date (`Window.day`, a trading day of the market's calendar, analytics/calendar):
- US listings (NYSE trading days): "overnight" 21:00 the evening before to 04:00 (from trade date US_OVERNIGHT_FROM
  on), "pre" 04:00-09:30, "regular" 09:30 to the close (13:00 on early-close days), "post" the close to 20:00 ET (on
  early-close days too, as before). 20:00-21:00 is a pause (closed).
- Canadian listings (TSX trading days): "regular" 09:30 to the close only (the TSX has no pre-market trading and its
  16:15-17:00 extended session trades at the closing price only, so nothing moves outside the regular session).
Listed options (OPRA, Montréal Exchange) trade in the regular session only.

US 23/5 trading: Nasdaq ("23/5", https://www.nasdaq.com/23-5-trading) and NYSE Arca (overnight session,
https://www.nyse.com/trade/equities/extended-hours-trading) are scheduled to trade US equities Sunday 21:00 to Friday
20:00 ET from Sunday 2026-12-06 21:00 ET, pending SIP readiness. The overnight session starting at 21:00 belongs to the
NEXT trade date (Sunday 21:00 is Monday's), so an overnight session exists only before a trading day: none on the
evening before a holiday or on a Friday evening; one on a holiday's evening before a trading day (as on Sunday).
US_OVERNIGHT_FROM is the first trade date with an overnight session: the one place to move if the launch slips.
Before it the 04:00-20:00 schedule applies (history stays correct). Options and Canadian markets do not change.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal

from .calendar import NY, OPEN
from .markets import MARKETS

Kind = Literal["overnight", "pre", "regular", "post"]
EXTENDED_KINDS: tuple[Kind, ...] = ("overnight", "pre", "post")   # the sessions outside the regular one (stocks only)
US_OVERNIGHT_FROM = date(2026, 12, 7)   # first trade date with a US overnight session (starts 2026-12-06 21:00 ET)
OVERNIGHT_OPEN = time(21, 0)            # on the calendar day before the trade date
PRE_OPEN = time(4, 0)
POST_CLOSE = time(20, 0)
_EXTENDED_MARKETS = frozenset({"US"})               # markets whose listings trade outside the regular session


@dataclass(frozen=True)
class Window:
    """One session of trade date `day`: [start, end) as aware UTC datetimes."""
    kind: Kind
    day: date
    start: datetime
    end: datetime

    def __contains__(self, ts: datetime) -> bool:
        return self.start <= ts < self.end


def _at(d: date, t: time) -> datetime:
    return datetime.combine(d, t, NY).astimezone(timezone.utc)


def windows(day: date, market: str = "US") -> list[Window]:
    """The sessions of trade date `day` in `market`, in time order (none when `day` is not one of its trading days)."""
    cal = MARKETS[market].calendar
    if not cal.is_trading_day(day):
        return []
    open_, close = _at(day, OPEN), _at(day, cal.close_time(day))
    regular = Window("regular", day, open_, close)
    if market not in _EXTENDED_MARKETS:
        return [regular]
    out = [Window("overnight", day, _at(day - timedelta(days=1), OVERNIGHT_OPEN), _at(day, PRE_OPEN))] \
        if day >= US_OVERNIGHT_FROM else []
    return [*out, Window("pre", day, _at(day, PRE_OPEN), open_), regular,
            Window("post", day, close, _at(day, POST_CLOSE))]


def window(day: date, kind: Kind, market: str = "US") -> Window | None:
    """The `kind` session of trade date `day`, or None when there is none."""
    return next((w for w in windows(day, market) if w.kind == kind), None)


def _candidate_days(ts: datetime) -> tuple[date, ...]:
    """The trade dates whose sessions can hold `ts`: its New York date and (an overnight session) the next day."""
    d = ts.astimezone(NY).date()
    return d, d + timedelta(days=1)


def window_at(ts: datetime, market: str = "US") -> Window | None:
    """The session holding `ts`, or None (the market is closed then)."""
    return next((w for d in _candidate_days(ts) for w in windows(d, market) if ts in w), None)


def kind_at(ts: datetime, market: str = "US") -> Kind | None:
    w = window_at(ts, market)
    return w.kind if w else None


def trade_date(ts: datetime, market: str = "US") -> date:
    """The trade date of `ts`: its session's, else (closed) its New York date."""
    w = window_at(ts, market)
    return w.day if w else ts.astimezone(NY).date()


def change_basis(ts: datetime, market: str = "US") -> date:
    """The regular session whose close a quote taken at `ts` changes against: the trading day before its trade date
    (in the overnight session that is the session that just closed, not the one before it)."""
    return MARKETS[market].calendar.prev_trading_day(trade_date(ts, market))


def span(day: date, market: str = "US", extended: bool = True) -> tuple[datetime, datetime] | None:
    """[first start, last end) of trade date `day`'s sessions (only its regular session unless `extended`); None when
    it is not a trading day. A day's sessions are contiguous."""
    ws = [w for w in windows(day, market) if extended or w.kind == "regular"]
    return (ws[0].start, ws[-1].end) if ws else None


def next_start(ts: datetime, market: str = "US") -> datetime:
    """The start of the market's first session after `ts`."""
    d = ts.astimezone(NY).date()
    for _ in range(400):
        for w in windows(d, market):
            if w.start > ts:
                return w.start
        d += timedelta(days=1)
    raise ValueError(f"no {market} session within a year after {ts}")
