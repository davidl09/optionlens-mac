"""Intraday bars: GET /api/symbol/{sym}/bars?interval=… (docs/INTEGRATION.md §5 "Intraday bars").

Bars are stored per (symbol, interval) with the spans already fetched (repo.intraday); a request fetches only the
missing spans, from the server-side candle source (Questrade) when it is available. Spans no source here could fill
are answered as `missing`: the desktop app then asks the IBKR bridge, which pushes them to
POST /api/ingest/intraday-bars (`store_pushed`). Concurrent requests for the same series share one fetch.

Live bars: the source's candles end minutes before now (Questrade's ~15 min, even on a real-time account), so the 1m
bars the live subsystem builds from the quotes of a symbol while it is live (live/bars.py, stored as source "live",
not yet stored ones from memory) follow the source's newest bar, aggregated to the interval shown. A source's candle
replaces them; a fetched span is only stored up to where live bars alone cover it (asked for again until the source
has those minutes). `lag_s`: how far the source's newest bar ends before now; `gaps`: the holes the chart marks
(analytics/intraday.chart_gaps: the candles' lag before the first live bar, unfilled missing spans).
"""
from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol

from .. import live
from ..analytics import intraday, markets, sessions
from ..models import IntradayBar, normalize_symbol
from ..net import FetchError
from ..repo import intraday as repo
from ..sources import chain_source
from ..sources.chain_source import NotListed
from . import context as ctx
from .errors import BadRequest

Span = intraday.Span
MAX_PUSH_BARS = 20_000
MAX_PUSH_SPANS = 100


class CandleSource(Protocol):
    name: str

    def unavailable(self) -> str | None: ...

    async def fetch_candles(self, symbol: str, interval: str, start: datetime, end: datetime) -> list[IntradayBar]: ...


_locks: dict[tuple[str, str], asyncio.Lock] = {}


def _candle_sources() -> list[CandleSource]:
    """The configured server-side chain sources that also serve candles (Questrade)."""
    return [s for s in chain_source.server_sources() if hasattr(s, "fetch_candles")]


def with_pending(stored: list[dict], want: Span, pending: list[IntradayBar]) -> list[dict]:
    """Stored live 1m bars with the not yet stored `pending` ones in `want` (ascending; a pending bar replaces the
    stored one of its start)."""
    rows = {r["ts"]: r for r in stored}
    for b in pending:
        if want[0] <= b.ts <= want[1]:
            rows[b.ts] = {"ts": b.ts, "open": b.open, "high": b.high, "low": b.low, "close": b.close,
                          "volume": b.volume, "source": repo.LIVE, "delayed": False}
    return [rows[t] for t in sorted(rows)]


def _live_rows(symbol: str, want: Span, pending: list[IntradayBar]) -> list[dict]:
    """The live 1m bars of `symbol` in `want`: stored ones and the not yet stored `pending` ones (ascending)."""
    return with_pending(repo.live_bars(symbol, *want), want, pending)


def stored_1m(symbol: str, want: Span) -> list[dict]:
    """The 1m bars of `symbol` in `want` already here (a source's, then the live-built ones after its newest), without
    fetching anything: for views that read the session so far (wall status, services/symbol_gex.py)."""
    stored = repo.bars(symbol, "1m", *want)
    source = [r for r in stored if r["source"] != repo.LIVE]
    return intraday.with_live(source, _live_rows(symbol, want, live.pending_bars(symbol)), "1m")


def _store(symbol: str, interval: str, bars: list[IntradayBar], spans: list[Span], source: str,
           delayed: bool | None, now: datetime, pending: list[IntradayBar]) -> int:
    """Stores bars and the parts of `spans` that are settled: older than intraday.RECENT, and not where only live
    bars cover them (`pending`: the live bars not stored yet)."""
    settled = []
    for s, e in spans:
        end = intraday.settled(e, now)
        live_ts = [r["ts"] for r in _live_rows(symbol, (s, e), pending)]
        if (cut := intraday.live_only_from((s, e), (b.ts for b in bars), live_ts, interval)) is not None:
            end = min(end, cut)
        settled.append((s, end))
    return repo.store(symbol, interval, bars, [(s, e) for s, e in settled if e > s], source, delayed, now,
                      now - intraday.RETENTION[interval])


def _gaps(symbol: str, interval: str, want: Span) -> list[Span]:
    """Spans of `want` not fetched yet that hold session hours."""
    market = markets.market_of(symbol).code
    return [g for g in intraday.missing(repo.spans(symbol, interval), want) if intraday.session_windows(g, market)]


async def _fill(symbol: str, interval: str, gaps: list[Span], now: datetime) -> tuple[list[Span], str | None]:
    """Fetches `gaps` from the first available candle source. -> (spans left unfilled, why)."""
    sources = _candle_sources()
    if not sources:
        return gaps, None
    usable = [s for s in sources if s.unavailable() is None]
    if not usable:
        s = sources[0]
        return gaps, f"{s.name}: {s.unavailable()}"
    src = usable[0]
    for i, (a, b) in enumerate(gaps):
        try:
            bars = await src.fetch_candles(symbol, interval, a, b)
        except NotListed:
            return gaps[i:], f"{src.name} does not list {symbol}"
        except FetchError as e:
            return gaps[i:], f"{src.name}: {getattr(e, 'reason', None) or e}"
        await asyncio.to_thread(_store, symbol, interval, bars, [(a, b)], src.name,
                                getattr(src, "last_delayed", None), now, live.pending_bars(symbol))
    return [], None


def source_summary(rows: list[dict]) -> tuple[list[str], bool | None]:
    """Sources of the bars (most bars first) and whether they are delayed (null: unknown or mixed)."""
    sources = [s for s, _ in Counter(r["source"] for r in rows).most_common()]
    flags = {r["delayed"] for r in rows}
    return sources, flags.pop() if len(flags) == 1 else None


async def ensure(symbol: str, interval: str, want: Span, now: datetime) -> tuple[list[Span], str | None]:
    """Fetches the parts of `want` not stored yet (one fetch per series at a time). -> (spans no engine-side source
    could fill, why)."""
    async with _locks.setdefault((symbol, interval), asyncio.Lock()):
        gaps = await asyncio.to_thread(_gaps, symbol, interval, want)
        return await _fill(symbol, interval, gaps, now) if gaps else ([], None)


@dataclass(frozen=True)
class Series:
    """The bars of one series for a window: what bars() and the volume profile build on."""
    symbol: str
    want: Span
    source: list[dict]          # the candle source's bars (ascending)
    rows: list[dict]            # `source` followed by the live-built bars (intraday.with_live), every hour
    shown: list[dict]           # `rows` of the hours asked for (regular hours unless extended)
    missing: list[Span]         # spans no engine-side source could fill
    problem: str | None


async def load(symbol: str, interval: str, rng: str, extended: bool, now: datetime) -> Series:
    """The bars of `rng` at `interval` (any stored interval, not only the ones the chart offers for `rng`): the spans
    not stored yet fetched first, the live-built bars after the source's newest one."""
    sym = (await asyncio.to_thread(ctx.ensure_known, symbol))["symbol"]
    market = markets.market_of(sym).code
    want = intraday.window(rng, now, extended, market)
    missing, problem = await ensure(sym, interval, want, now)
    stored = await asyncio.to_thread(repo.bars, sym, interval, *want)
    source = [r for r in stored if r["source"] != repo.LIVE]
    live_rows = await asyncio.to_thread(_live_rows, sym, want, live.pending_bars(sym))
    rows = intraday.with_live(source, live_rows, interval)
    shown = rows if extended else [r for r in rows if intraday.is_regular(r["ts"], market)]
    return Series(sym, want, source, rows, shown, missing, problem)


async def bars(symbol: str, interval: str, rng: str, extended: bool, now: datetime | None = None) -> dict:
    """IntradayBars (types.ts) of `symbol`: bars of `rng` at `interval`, every session with `extended`, else regular
    hours only."""
    try:
        intraday.check(interval, rng)
    except ValueError as e:
        raise BadRequest(str(e)) from e
    now = now or datetime.now(timezone.utc)
    se = await load(symbol, interval, rng, extended, now)
    sym, want, source, rows, shown, missing = se.symbol, se.want, se.source, se.rows, se.shown, se.missing
    market = markets.market_of(sym).code
    sources, delayed = source_summary(shown)
    first_live = rows[len(source)]["ts"] if len(rows) > len(source) else None
    gaps = intraday.chart_gaps([r["ts"] for r in shown], source[-1]["ts"] if source else None, first_live, missing,
                               interval, now, extended, market)
    vwap = intraday.day_vwap(shown, extended, market)
    kinds = [sessions.kind_at(r["ts"], market) for r in shown]
    return {
        "symbol": sym, "interval": interval, "range": rng, "extended": extended,
        "start": want[0], "end": want[1],
        # the shown bars include overnight-session ones (the chart's note names the sessions shown)
        "has_overnight": "overnight" in kinds,
        # where the newest bar's trade date ends: live candles from then on start a new day VWAP
        "trade_date_end": intraday.trade_date_end(shown[-1]["ts"], market) if shown else None,
        # each bar's session (sessions.kind_at: overnight / pre / regular / post): charts shade the non-regular ones
        "bars": [{**{k: r[k] for k in ("ts", "open", "high", "low", "close", "volume")}, "vwap": v, "session": kind}
                 for r, v, kind in zip(shown, vwap, kinds)],
        # the engine computes every VWAP (intraday.day_vwap): 'computed' whenever there is one
        "vwap_source": "computed" if any(v is not None for v in vwap) else None,
        "sources": sources, "delayed": delayed,
        "missing": [{"start": a, "end": b} for a, b in missing], "problem": se.problem,
        "gaps": [{"start": a, "end": b, "kind": k} for k, (a, b) in gaps],
        "lag_s": _lag_s(source, interval, now),
    }


def _lag_s(source: list[dict], interval: str, now: datetime) -> int | None:
    """Seconds from the end of the source's newest bar to `now` (null without source bars)."""
    if not source:
        return None
    end = source[-1]["ts"] + timedelta(seconds=intraday.INTERVAL_S[interval])
    return max(0, round((now - end).total_seconds()))


def store_pushed(body: dict, now: datetime | None = None) -> dict:
    """POST /api/ingest/intraday-bars: bars a client fetched for `spans` (the bridge, from IBKR)."""
    interval = body["interval"]
    if interval not in intraday.INTERVAL_S:
        raise BadRequest(f"interval must be one of {', '.join(intraday.INTERVAL_S)}")
    sym = normalize_symbol(body["symbol"])
    spans = [(s["start"], s["end"]) for s in body["spans"]]
    if any(e <= s for s, e in spans):
        raise BadRequest("every span needs start < end")
    bars = [IntradayBar(b["ts"], b["open"], b["high"], b["low"], b["close"],
                        int(b["volume"]) if b.get("volume") is not None else None) for b in body["bars"]]
    n = _store(sym, interval, bars, spans, body["source"], body.get("delayed"), now or datetime.now(timezone.utc),
               live.pending_bars(sym))
    return {"stored": n, "symbol": sym}
