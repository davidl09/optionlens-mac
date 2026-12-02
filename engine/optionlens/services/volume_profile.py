"""Volume at price: GET /api/symbol/{sym}/volume-profile?range=… (docs/INTEGRATION.md §5 "Volume profile").

The bars behind a range are the finest the engine stores for its whole window, whatever interval the chart shows, so
the profile does not change with the chart's interval: 1m bars for 1d and 5d (kept 10 days), 5m for 1m (kept 60 days),
15m for 3m (kept a year), loaded exactly as GET /bars?interval=… loads them (missing spans fetched, live-built bars
after the source's newest one, regular hours unless extended). Ranges from 6m on use daily bars: a day's volume spread
over its whole range is a coarse approximation (`approximate`). Intraday spans no engine-side source could fill come
back as `missing`, as from /bars, so the desktop app can ask the IBKR bridge for them.

`start` / `end` narrow it to the bars of a window of the range (the part of the chart in view): bars starting at or
after `start` and at or before `end` (ISO times for intraday ranges, dates for daily ones; either may be left open).
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone

from ..analytics import volume_profile as vp
from . import context as ctx
from . import intraday
from .errors import BadRequest
from .symbol import RANGES, range_start

DEFAULT_BINS = vp.DEFAULT_BINS
INTRADAY_INTERVAL = {"1d": "1m", "5d": "1m", "1m": "5m", "3m": "15m"}


def _of(rows: list[dict], bins: int) -> dict:
    return vp.profile([r["low"] for r in rows], [r["high"] for r in rows], [r["close"] for r in rows],
                      [r["open"] for r in rows], [r["volume"] or 0 for r in rows], bins)


def _daily_rows(symbol: str, rng: str) -> tuple[str, list[dict]]:
    """The daily bars of `rng` (today's from the live quote), a missing open/high/low taken as the close."""
    sym = ctx.ensure_known(symbol)["symbol"]
    return sym, [{"date": b.date, "close": b.close, **{k: v if v is not None else b.close for k, v in
                                                  (("open", b.open), ("high", b.high), ("low", b.low))},
             "volume": b.volume} for b in ctx.load_bars(sym, range_start(rng))]


def _bound(value: str | None, daily: bool) -> datetime | date | None:
    if value is None or value == "":
        return None
    try:
        if daily:
            return date.fromisoformat(value[:10])
        t = datetime.fromisoformat(value)
    except ValueError:
        raise BadRequest(f"start / end must be ISO {'dates' if daily else 'times'}: {value!r}") from None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _within(rows: list[dict], key: str, start: str | None, end: str | None) -> list[dict]:
    """The rows whose `key` (their start) lies in [start, end]."""
    daily = key == "date"
    a, b = _bound(start, daily), _bound(end, daily)
    return [r for r in rows if (a is None or r[key] >= a) and (b is None or r[key] <= b)]


async def profile(symbol: str, rng: str, extended: bool = False, bins: int = DEFAULT_BINS,
                  now: datetime | None = None, start: str | None = None, end: str | None = None) -> dict:
    """VolumeProfile (types.ts) of `symbol` over `rng` (or its `start`..`end` window), in `bins` equal price bins."""
    if rng not in INTRADAY_INTERVAL and rng not in RANGES:
        raise BadRequest(f"range must be one of {', '.join(dict.fromkeys([*INTRADAY_INTERVAL, *RANGES]))}")
    if not vp.MIN_BINS <= bins <= vp.MAX_BINS:
        raise BadRequest(f"bins must be between {vp.MIN_BINS} and {vp.MAX_BINS}")
    if rng in INTRADAY_INTERVAL:
        interval = INTRADAY_INTERVAL[rng]
        se = await intraday.load(symbol, interval, rng, extended, now or datetime.now(timezone.utc))
        sym, rows = se.symbol, se.shown
        meta = {"interval": interval, "approximate": False, "extended": extended,
                "sources": intraday.source_summary(rows)[0],
                "missing": [{"start": a, "end": b} for a, b in se.missing], "problem": se.problem}
    else:
        sym, rows = await asyncio.to_thread(_daily_rows, symbol, rng)
        meta = {"interval": "1d", "approximate": True, "extended": False, "sources": [], "missing": [], "problem": None}
    key = "date" if meta["interval"] == "1d" else "ts"
    rows = _within(rows, key, start, end)
    return {"symbol": sym, "range": rng, **meta, "bars": len(rows), "start": rows[0][key] if rows else None,
            "end": rows[-1][key] if rows else None, "value_area_share": vp.VALUE_AREA_SHARE,
            **await asyncio.to_thread(_of, rows, bins)}
