"""The underlying's price at a past moment, for the IV rule (analytics/iv_rule.py): a delayed option quote is paired
with the underlying price of the minute it was current, never with the price now.

The close of the symbol's 1-minute bar of that minute (stored candles, stored live bars or the live bars not stored
yet), else of the latest bar that started within LOOKBACK before it; None when no bar covers it (the caller falls
back as the rule says: the chain's own underlying quote, the current price only for a real-time quote)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .. import live
from ..models import normalize_symbol
from ..repo import intraday as intraday_repo

LOOKBACK = timedelta(minutes=5)


def underlying_at(symbol: str, at: datetime) -> float | None:
    """Blocking. The underlying's price at `at` (aware), or None (module doc)."""
    sym = normalize_symbol(symbol)
    minute = at.replace(second=0, microsecond=0)
    rows = [(r["ts"] if r["ts"].tzinfo else r["ts"].replace(tzinfo=timezone.utc), r["close"])
            for r in intraday_repo.bars(sym, "1m", minute - LOOKBACK, minute)]
    rows += [(b.ts, b.close) for b in live.pending_bars(sym) if minute - LOOKBACK <= b.ts <= minute]
    best = max((r for r in rows if r[1] is not None and r[1] > 0), key=lambda r: r[0], default=None)
    return float(best[1]) if best is not None else None
