"""The session VWAP of symbols now (docs/INTEGRATION.md §5 "VWAP"): the quote's `vwap`, "% vs VWAP", the report
columns, alerts on them, MCP and the live patches all read it from here.

- The rule is analytics/intraday.day_vwap (typical price × volume of the 1m bars), over the symbol's stored 1m bars
  (the candle source's) followed by the live-built ones after the source's newest bar (stored and not yet stored),
  as the 1m chart shows them.
- Anchor (intraday.vwap_anchor): `vwap` is the regular-session VWAP of the latest trade date whose regular session has
  started (in the pre-market and overnight session: the session that last closed, as the regular-hours chart shows);
  `vwap_extended` counts every session of the latest trade date from its first one (the extended-hours chart's).
- A VWAP needs the 1m bars from where it starts counting: a fetched 1m span (the source's candles) holding that start,
  or live bars aggregated since before it (live/bars.py tracked_since). Otherwise it is None, never the VWAP of part
  of a session. Coverage: symbols whose 1m candles were fetched (a 1m chart, or `refresh` below) or that are live —
  on screen, or in the background (holdings, watchlists, recently viewed symbols, live/background.py).
- `refresh` (the live hub's VWAP loop) also fetches the 1m candles of live symbols whose bars do not reach back to the
  anchor, or leave a hole before the live bars (the candles lag ~15 min), at most every FILL_EVERY per symbol.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable

from .. import live
from ..analytics import intraday
from ..analytics.markets import market_of
from ..repo import intraday as repo
from . import intraday as intraday_svc

log = logging.getLogger("optionlens.vwap")

KINDS: tuple[tuple[str, bool], ...] = (("vwap", False), ("vwap_extended", True))   # field, extended
FILL_EVERY = timedelta(minutes=3)
_STEP = timedelta(minutes=1)
_filled_at: dict[str, datetime] = {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class _State:
    values: dict[str, float | None]
    complete: bool          # the 1m bars reach back to every anchor with no hole before the live ones


def _covers(spans: list[intraday.Span], since: datetime | None, start: datetime) -> bool:
    return (since is not None and since <= start) or any(a <= start < b for a, b in spans)


def _states(symbols: Iterable[str], now: datetime) -> dict[str, _State]:
    """Blocking (bulk reads)."""
    syms = sorted(set(symbols))
    if not syms:
        return {}
    anchors = {s: {k: intraday.vwap_anchor(now, ext, market_of(s).code)[1] for k, ext in KINDS} for s in syms}
    spans = repo.spans_of(syms, "1m")
    since = {s: live.tracked_since(s) for s in syms}
    ok = {s: {k: _covers(spans.get(s, []), since[s], a) for k, a in anchors[s].items()} for s in syms}
    need = [s for s in syms if any(ok[s].values())]
    stored = repo.bars_of(need, "1m", min(min(anchors[s].values()) for s in need), now) if need else {}
    out = {}
    for s in syms:
        values: dict[str, float | None] = dict.fromkeys(anchors[s])
        if s not in need:
            out[s] = _State(values, False)
            continue
        rows = stored.get(s, [])
        source = [r for r in rows if r["source"] != repo.LIVE]
        start = min(anchors[s].values())
        live_rows = intraday_svc.with_pending([r for r in rows if r["source"] == repo.LIVE], (start, now),
                                              live.pending_bars(s))
        series = intraday.with_live(source, live_rows, "1m")
        market = market_of(s).code
        for k, ext in KINDS:
            if ok[s][k]:
                values[k] = intraday.session_vwap(series, now, ext, market)
        # the source's bars (or fetched spans) must reach the live ones: else the candles' lag is a hole
        reach = max([b for _, b in spans.get(s, [])] + ([source[-1]["ts"] + _STEP] if source else []), default=None)
        joined = since[s] is None or since[s] <= start or (reach is not None and reach >= since[s])
        out[s] = _State(values, all(ok[s].values()) and joined)
    return out


def session_vwaps(symbols: Iterable[str], now: datetime | None = None) -> dict[str, dict[str, float | None]]:
    """Blocking. {symbol: {vwap, vwap_extended}} (None where not covered, module doc), in a few bulk reads whatever
    the number of symbols: only symbols with 1m bars are read."""
    return {s: st.values for s, st in _states(symbols, now or _now()).items()}


def session_vwap(symbol: str, now: datetime | None = None) -> float | None:
    """Blocking. The symbol's `vwap` (the regular-session VWAP, module doc) or None."""
    return session_vwaps([symbol], now)[symbol]["vwap"]


async def refresh(symbols: list[str], now: datetime | None = None) -> dict[str, dict[str, float | None]]:
    """The live symbols' session VWAPs (live/hub.py patches them); first fetches the 1m candles of those whose bars
    are not complete (module doc), each at most every FILL_EVERY."""
    now = now or _now()
    states = await asyncio.to_thread(_states, symbols, now)
    due = [s for s, st in states.items() if not st.complete and now - _filled_at.get(s, datetime.min.replace(
        tzinfo=timezone.utc)) >= FILL_EVERY]
    for s in due:
        _filled_at[s] = now
        try:   # the regular view's 1D window holds both anchors (the last regular session's day and the latest one)
            await intraday_svc.ensure(s, "1m", intraday.window("1d", now, False, market_of(s).code), now)
        except Exception:  # noqa: BLE001 - tried again after FILL_EVERY; the VWAP stays None meanwhile
            log.exception("vwap: fetching the 1m candles of %s failed", s)
    if due:
        states = await asyncio.to_thread(_states, symbols, now)
    return {s: st.values for s, st in states.items()}
