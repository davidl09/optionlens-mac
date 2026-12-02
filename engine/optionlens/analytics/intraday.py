"""Intraday bars: intervals, ranges, sessions and the time windows to fetch (pure, no I/O).

A range is a number of trade dates (1d, 5d) or calendar months (1m, 3m) ending now. Sources are always asked for
every session of the symbol's market (analytics/sessions.py: the one definition of the hours), so one stored series
serves both the regular-hours view and the extended-hours view; `is_regular` filters on read. Times are aware datetimes
(UTC inside, New York for session rules). Session rules take the market code of the symbol (analytics/markets.py).
"""
from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime, time, timedelta, timezone
from typing import Iterable

from . import sessions
from .calendar import NY, TradingCalendar
from .markets import MARKETS

INTERVAL_S: dict[str, int] = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600}
# The intervals each range offers (the first is its default): a sensible number of bars on screen.
RANGE_INTERVALS: dict[str, tuple[str, ...]] = {
    "1d": ("1m", "5m", "15m"), "5d": ("5m", "15m", "1h"), "1m": ("15m", "1h"), "3m": ("1h",),
}
RETENTION = {"1m": timedelta(days=10), "5m": timedelta(days=60), "15m": timedelta(days=365), "1h": timedelta(days=365)}
# Bars this close to now are asked for again on the next request (the current bar is still forming, and a delayed
# feed delivers the last minutes late), so a stored span never claims them.
RECENT = timedelta(minutes=20)
# chart_gaps: a hole after the source's newest bar counts as its candles' lag only when it starts this recently (else
# nothing traded, or the source stopped); a hole no source could fill is marked from this length (shorter ones are
# minutes without a trade between live-built bars).
LAG_GAP_MAX = timedelta(minutes=45)
MISSING_GAP_MIN = timedelta(minutes=5)

Span = tuple[datetime, datetime]


def check(interval: str, rng: str) -> None:
    """ValueError unless `interval` is offered for `rng`."""
    if rng not in RANGE_INTERVALS:
        raise ValueError(f"range must be one of {', '.join(RANGE_INTERVALS)}")
    if interval not in RANGE_INTERVALS[rng]:
        raise ValueError(f"interval {interval} is not offered for range {rng} (use {', '.join(RANGE_INTERVALS[rng])})")


def _sessions_back(today: date, n: int, cal: TradingCalendar) -> date:
    d = today
    for _ in range(n - 1):
        d = cal.prev_trading_day(d)
    return d


def _months_back(d: date, months: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 - months, 12)
    return date(y, m + 1, min(d.day, monthrange(y, m + 1)[1]))


def latest_trade_date(now: datetime, extended: bool, market: str = "US") -> date:
    """The newest trade date whose first session (only the regular one unless `extended`) has started by `now`."""
    d = now.astimezone(NY).date() + timedelta(days=1)
    while (sp := sessions.span(d, market, extended)) is None or sp[0] > now:
        d -= timedelta(days=1)
    return d


def window(rng: str, now: datetime, extended: bool, market: str = "US") -> Span:
    """[start, end] of `rng` as of `now`: from the first trade date's first session (extended hours included: one
    stored series serves both views) to now. The latest trade date is the newest one whose first session (in the view
    asked for) has started. In the overnight session the extended view keeps the trade date before it as well, so 1D
    covers 2 trade dates (the day that just closed plus the night so far) and 5D covers 6, as the regular view still
    shows that day."""
    cal = MARKETS[market].calendar
    last = latest_trade_date(now, extended, market)
    if rng in ("1d", "5d"):
        n = int(rng[0]) + (extended and sessions.kind_at(now, market) == "overnight")
        first = _sessions_back(last, n, cal)
    else:
        first = cal.add_trading_days(_months_back(last, int(rng[0])), 0)
    return sessions.span(first, market)[0], now.astimezone(timezone.utc)  # type: ignore[index]


def trade_date_end(ts: datetime, market: str = "US") -> datetime:
    """The end of the last session of `ts`'s trade date (where its day VWAP stops counting)."""
    sp = sessions.span(sessions.trade_date(ts, market), market)
    return sp[1] if sp else ts


def is_regular(ts: datetime, market: str = "US") -> bool:
    """Whether a bar starting at `ts` is in the regular session."""
    return sessions.kind_at(ts, market) == "regular"


def missing(covered: Iterable[Span], want: Span) -> list[Span]:
    """Parts of `want` no span of `covered` contains."""
    out: list[Span] = []
    cursor, end = want
    for s, e in sorted(covered):
        if e <= cursor:
            continue
        if s >= end:
            break
        if s > cursor:
            out.append((cursor, s))
        cursor = max(cursor, e)
        if cursor >= end:
            break
    if cursor < end:
        out.append((cursor, end))
    return out


def session_windows(span: Span, market: str = "US", extended: bool = True) -> list[Span]:
    """The trade dates' session hours inside `span` (every session, or the regular ones unless `extended`), one span per
    trade date: the hours between them (nights, weekends and holidays) have no bars."""
    s, e = span
    cal = MARKETS[market].calendar
    out = []
    for d in cal.trading_days(s.astimezone(NY).date(), e.astimezone(NY).date() + timedelta(days=1)):
        lo, hi = sessions.span(d, market, extended)  # type: ignore[misc]
        a, b = max(s, lo), min(e, hi)
        if a < b:
            out.append((a, b))
    return out


def request_windows(span: Span, interval: str, max_bars: int, market: str = "US") -> list[Span]:
    """Request windows covering the session hours of `span`, each holding at most `max_bars` bars of `interval`
    (consecutive days are grouped; a day longer than the limit is cut)."""
    step = timedelta(seconds=INTERVAL_S[interval])
    out: list[Span] = []
    cur: Span | None = None
    bars = 0
    for a, b in session_windows(span, market):
        while a < b:
            n = -(-(b - a) // step)
            if cur is not None and bars + n <= max_bars:
                cur, bars = (cur[0], b), bars + n
                break
            if cur is not None:
                out.append(cur)
            if n <= max_bars:
                cur, bars = (a, b), n
                break
            cut = a + step * max_bars
            out.append((a, cut))
            cur, a = None, cut
    if cur is not None:
        out.append(cur)
    return out


def settled(end: datetime, now: datetime) -> datetime:
    """Up to when a fetch that ended at `end` (as of `now`) may count as stored for good (see RECENT)."""
    return min(end, now - RECENT)


def in_sessions(ts: datetime, market: str = "US") -> bool:
    """Whether `ts` is inside one of the market's sessions (where sources have bars)."""
    return sessions.window_at(ts, market) is not None


def bucket(ts: datetime, interval: str, grid: datetime | None = None) -> datetime:
    """Start of the `interval` bar holding `ts`: on the grid of the bar starting at `grid` within the same New York
    day (a source's bars may start at 09:30), else on the New York clock (1h bars at whole hours)."""
    step = timedelta(seconds=INTERVAL_S[interval])
    if grid is not None and grid <= ts and grid.astimezone(NY).date() == ts.astimezone(NY).date():
        return grid + (ts - grid) // step * step
    ny = ts.astimezone(NY)
    midnight = datetime.combine(ny.date(), time(0), NY)
    return (midnight + (ny.replace(tzinfo=None) - midnight.replace(tzinfo=None)) // step * step).astimezone(timezone.utc)


def aggregate(rows: list[dict], interval: str, grid: datetime | None = None) -> list[dict]:
    """1m bar rows (ascending; ts, open, high, low, close, volume, ...) -> rows of `interval` (see `bucket`)."""
    out: dict[datetime, dict] = {}
    for r in rows:
        t = bucket(r["ts"], interval, grid)
        b = out.get(t)
        if b is None:
            out[t] = {**r, "ts": t}
            continue
        vols = [v for v in (b["volume"], r["volume"]) if v is not None]
        b.update(high=max(b["high"], r["high"]), low=min(b["low"], r["low"]), close=r["close"],
                 volume=sum(vols) if vols else None, vwap=None)   # a merged bar has no VWAP of its own
    return list(out.values())


def with_live(source: list[dict], live_1m: list[dict], interval: str) -> list[dict]:
    """A source's bars of `interval` (ascending) followed by the live-built bars after its newest one: live 1m bars
    aggregated to `interval` on the source's grid. A source's bar always wins: live bars only bridge the minutes the
    source has not answered yet (its candles lag), and never fill a gap inside the source's bars."""
    newest = source[-1]["ts"] if source else None
    live = aggregate(live_1m, interval, newest)
    return source + [r for r in live if newest is None or r["ts"] > newest]


def live_only_from(span: Span, source_ts: Iterable[datetime], live_ts: Iterable[datetime],
                   interval: str) -> datetime | None:
    """Where the part of a fetched `span` that only live bars cover starts (one bar early, on the source's grid), so
    that it is asked for again until the source has its own bars there; None when no live bar follows the source's
    newest bar in `span`."""
    s, e = span
    step = timedelta(seconds=INTERVAL_S[interval])
    newest = max((t for t in source_ts if s <= t <= e), default=None)
    after = newest + step if newest is not None else s
    first = min((t for t in live_ts if after <= t <= e), default=None)
    if first is None:
        return None
    return max(s, bucket(first, interval, newest) - step)


def chart_gaps(bars_ts: Iterable[datetime], source_newest: datetime | None, first_live: datetime | None,
               missing_spans: list[Span], interval: str, now: datetime, extended: bool,
               market: str = "US") -> list[tuple[str, Span]]:
    """The holes a chart marks instead of collapsing them, ascending: parts of the hours shown (`extended` or regular
    sessions; nights, weekends and holidays are never holes) without a bar (`bars_ts`: the shown bars' starts), each at
    least one bar long:
    - ("lag", span): after the source's newest bar (`source_newest`) up to the first live-built bar after it
      (`first_live`) or the bar forming now, starting within LAG_GAP_MAX of `now`: minutes the source has not answered
      yet (its candles arrive late) and no live bar covers; never inside a missing span;
    - ("missing", span): parts of `missing_spans` (no source could fill them), at least MISSING_GAP_MIN long."""
    step = timedelta(seconds=INTERVAL_S[interval])
    covered = [(t, t + step) for t in bars_ts]

    def holes(span: Span) -> list[Span]:
        return [h for w in session_windows(span, market, extended) for h in missing(covered, w)]
    out = [("missing", h) for sp in missing_spans for h in holes(sp) if h[1] - h[0] >= max(step, MISSING_GAP_MIN)]
    if source_newest is not None:
        lag = (source_newest + step, first_live or bucket(now, interval, source_newest))
        if lag[1] > lag[0]:
            out += [("lag", h) for part in missing(missing_spans, lag) for h in holes(part)
                    if h[1] - h[0] >= step and h[0] >= now - LAG_GAP_MAX]
    return sorted(out, key=lambda g: g[1])


def day_vwap(bars: list[dict], extended: bool = False, market: str = "US") -> list[float | None]:
    """The session VWAP after each bar (ascending bars {ts, high, low, close, volume}) — the one VWAP rule
    (docs/INTEGRATION.md §5 "VWAP"): per trade date (sessions.trade_date), Σ(typical price × volume) / Σ volume over
    its bars so far, typical price = (high + low + close) / 3. Regular-hours bars only (None for the others) unless
    `extended`: then every bar counts, the trade date's VWAP starting at its first bar (its first session's, as charts
    with extended hours draw it). None before any volume.
    A source's own VWAP fields are never used: Questrade's candle `VWAP` is not the candle's own average (summed per
    bar it lags the session VWAP: it behaves as the running session VWAP) and its quote `VWAP` reads as the last
    price."""
    out: list[float | None] = []
    day = None
    pv = vol = 0.0
    ws: list[sessions.Window] = []          # the sessions of the last bar's trade date (looked up once per date)
    for b in bars:
        ts = b["ts"]
        w = next((x for x in ws if ts in x), None)
        if w is None:
            w = sessions.window_at(ts, market)
            ws = sessions.windows(w.day, market) if w else []
        if not extended and (w is None or w.kind != "regular"):
            out.append(None)
            continue
        d = w.day if w else sessions.trade_date(ts, market)
        if d != day:
            day, pv, vol = d, 0.0, 0.0
        v = b.get("volume")
        if v:
            pv, vol = pv + (b["high"] + b["low"] + b["close"]) / 3.0 * v, vol + v
        out.append(pv / vol if vol > 0 else None)
    return out


def vwap_anchor(now: datetime, extended: bool, market: str = "US") -> tuple[date, datetime]:
    """The trade date whose VWAP is current at `now` and where it starts counting: the latest trade date whose first
    session (the regular one unless `extended`) has started (the one a 1D chart of that view ends with), from its
    regular session's start, or with `extended` from its first session's."""
    d = latest_trade_date(now, extended, market)
    return d, sessions.span(d, market, extended)[0]  # type: ignore[index]


def session_vwap(bars: list[dict], now: datetime, extended: bool, market: str = "US") -> float | None:
    """The current session VWAP at `now` (vwap_anchor) over ascending `bars`: day_vwap's last value of that trade
    date's bars; None without volume."""
    d, _ = vwap_anchor(now, extended, market)
    start, end = sessions.span(d, market)  # type: ignore[misc]
    vals = day_vwap([b for b in bars if start <= b["ts"] < end and b["ts"] <= now], extended, market)
    return next((v for v in reversed(vals) if v is not None), None)
