"""Extended-hours quotes of the whole universe (docs/INTEGRATION.md §8 "Extended hours"): while a US extended-hours
session runs (analytics/sessions.py EXTENDED_KINDS), every COLLECT_EVERY_MIN minutes each available server-side source
that can (Questrade: equity quotes, 100 ids per call, ids cached by the sweeps) is asked for the universe and watchlist
symbols; the latest quote per symbol and session kind of a trade date is stored (repo.extended), halt flags too
(repo.halts; a change fires jobs.hooks.on_halt_change). The extended-hours movers reports read them.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime
from typing import Protocol

from ..analytics import sessions
from ..analytics.calendar import NY, now_ny
from ..models import ExtendedQuote
from ..repo import extended as extended_repo
from ..repo import halts as halts_repo
from ..repo import symbols as symbols_repo
from ..repo import user as user_repo
from ..sources import chain_source
from ..analytics import markets
from . import hooks

COLLECT_EVERY_MIN = 5


class ExtendedSource(Protocol):
    name: str

    def unavailable(self) -> str | None: ...

    async def fetch_extended(self, symbols: list[str]) -> list[ExtendedQuote]: ...


def _sources() -> list[ExtendedSource]:
    return [s for s in chain_source.server_sources() if hasattr(s, "fetch_extended")]


def _symbols() -> list[str]:
    """US listings of the watchlists and the universe (the TSX has no extended-hours trading)."""
    return [s for s in dict.fromkeys([*user_repo.watchlist_symbols(), *symbols_repo.universe_symbols(include_unoptionable=True)])
            if markets.market_of(s) is markets.US]


def store(market: str, day: date, quotes: list[ExtendedQuote], source: str) -> tuple[int, list[str]]:
    """Store one collection of session kind `market` of trade date `day`: (rows written, symbols whose halt state
    changed)."""
    n = extended_repo.upsert(market, day, quotes, source)
    changed = halts_repo.record([(q.symbol, q.halted, q.ts) for q in quotes if q.halted is not None], source)
    return n, changed


async def collect(now: datetime | None = None) -> str:
    """One collection round (see module doc); skipped outside the extended-hours windows."""
    now = (now or now_ny()).astimezone(NY)
    w = sessions.window_at(now, "US")
    if w is None or w.kind not in sessions.EXTENDED_KINDS:
        return "skipped: not in a US extended-hours session"
    market = w.kind
    syms = await asyncio.to_thread(_symbols)
    details = []
    for src in _sources():
        why = src.unavailable()
        if why is not None:
            details.append(f"{src.name}: {why}")
            continue
        quotes = await src.fetch_extended(syms)
        n, changed = await asyncio.to_thread(store, market, w.day, quotes, src.name)
        if changed:
            await hooks.fire(hooks.on_halt_change, now.date(), changed)
        label = market if market == "overnight" else f"{market}-market"
        details.append(f"{src.name}: {n} {label} quotes of {len(syms)} symbols")
    return "; ".join(details) or "no source offers extended-hours quotes"
