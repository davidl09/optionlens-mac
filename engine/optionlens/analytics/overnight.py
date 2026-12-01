"""Quotes of the US overnight session (US 23/5 trading, analytics/sessions.py): the two rules every live patch and
every stored quote follow (pure; live/hub.py applies them to patches, repo/quotes.py to every stored quote).

- Change basis: an overnight quote belongs to the NEXT trade date, so its change / change_pct / prev_close are
  measured against the regular close of the session that just closed (sessions.change_basis), never the source's own
  previous close (Questrade's prevDayClosePrice, IBKR's close tick: until the venue rolls its day they can still be the
  session before). The basis is the stored close (daily bars) or the regular-hours price observed for that session
  (repo/regular_closes.py); without one the change is unknown (None), never stale.
- Stale trades: a quote taken in the overnight session whose last trade happened before that session (e.g. IBKR's
  frozen post-market values) is no overnight tick: its price fields are dropped (bid / ask stay).
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Mapping

from . import sessions

CHANGE_FIELDS = ("change", "change_pct", "prev_close")
TRADE_FIELDS = ("price", "change", "change_pct", "prev_close", "open", "high", "low", "volume", "vwap")


def basis_day(at: datetime, market: str) -> date | None:
    """The regular session an overnight quote taken at `at` changes against; None outside the overnight session."""
    w = sessions.window_at(at, market)
    return sessions.change_basis(at, market) if w is not None and w.kind == "overnight" else None


def rebased(fields: Mapping[str, Any], basis: float | None) -> dict[str, Any]:
    """`fields` with its change against `basis` (explicit None for every change field without a basis or price)."""
    p = fields.get("price")
    if p is None or not basis:
        return {**fields, **dict.fromkeys(CHANGE_FIELDS)}
    ch = p - basis
    return {**fields, "prev_close": basis, "change": ch, "change_pct": ch / basis}


def stale_trade(last_trade_at: datetime | None, at: datetime, market: str) -> bool:
    """Whether a quote taken at `at` in the overnight session reports a last trade from before that session."""
    w = sessions.window_at(at, market)
    return w is not None and w.kind == "overnight" and last_trade_at is not None and last_trade_at not in w


def without_trade(fields: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in fields.items() if k not in TRADE_FIELDS}
