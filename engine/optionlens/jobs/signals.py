"""Signal log jobs (services/signal_log.py): `log` every 5 minutes in the US sessions (each symbol's own market sessions
decide what is logged), `nightly` after the end-of-day job (snapshots from new end-of-day archives, judging finished
sessions' walls)."""
from __future__ import annotations

import asyncio
from collections import Counter
from datetime import timedelta

from ..analytics.calendar import now_ny
from ..services import signal_log

LAG = timedelta(seconds=20)   # a slot is logged this long after it ends (its last 1-minute bar has arrived)


async def log() -> str:
    """Log the slot that just ended for every logged symbol."""
    now = now_ny()
    slot = signal_log.slot_of(now - LAG)
    symbols = await asyncio.to_thread(signal_log.symbol_set, now)
    done = Counter()
    for s in symbols:
        done[await asyncio.to_thread(signal_log.log_slot, s, slot)] += 1
    return f"slot {slot:%Y-%m-%d %H:%M}: " + ", ".join(f"{k} {v}" for k, v in sorted(done.items()))


async def nightly() -> str:
    """Rebuild snapshots from end-of-day archives not used yet and judge the sessions that are over."""
    now = now_ny()
    symbols = await asyncio.to_thread(signal_log.symbol_set, now)
    built = 0
    for s in symbols:
        built += await asyncio.to_thread(signal_log.backfill_symbol, s, now.date())
    judged = await asyncio.to_thread(signal_log.score, now)
    return f"backfilled {built} session closes for {len(symbols)} symbols; judged {judged} sessions"
