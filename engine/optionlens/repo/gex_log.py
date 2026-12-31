"""The signal log tables (schema.sql "Signal log"): gex_slots, gex_levels, gex_strikes, gex_wall_events, gex_scored, gex_views,
gex_basis. Timestamps in and out are aware (stored naive UTC)."""
from __future__ import annotations

from datetime import date, datetime
from typing import Mapping, Sequence

import numpy as np

from .. import db
from ._sql import columns, insert_arrow, query, scalar, utc_naive

SLOT_COLS = ("symbol", "ts", "origin", "session", "spot", "open", "high", "low", "close", "bars", "chain_asof",
             "oi_age_hours", "strike_step", "atm_iv", "logged_at")
LEVEL_COLS = ("symbol", "ts", "origin", "sign_model", "filter", "total_net_gex", "flip",
              "call_wall", "call_wall_gex", "call_wall_strength", "call_wall_status",
              "put_wall", "put_wall_gex", "put_wall_strength", "put_wall_status",
              "vanna_total", "charm_per_hour", "charm_to_close", "vanna_down5", "vanna_up5")
STRIKE_COLS = ("symbol", "ts", "filter", "strikes", "call_gex", "put_gex", "call_flow", "put_flow", "totals")
EVENT_COLS = ("symbol", "day", "origin", "sign_model", "filter", "side", "strike", "control", "strength",
              "strength_bucket", "registered_at", "tested_at", "outcome", "resolution")


def _naive(row: Mapping) -> dict:
    return {k: utc_naive(v) if isinstance(v, datetime) else v for k, v in row.items()}


def _cols(rows: Sequence[Mapping], names: Sequence[str]) -> dict[str, list]:
    rows = [_naive(r) for r in rows]
    return {c: [r.get(c) for r in rows] for c in names}


# ----------------------------------------------------------------------------- slots and levels
def has_slot(symbol: str, ts: datetime, origin: str) -> bool:
    return bool(scalar("SELECT count(*) FROM gex_slots WHERE symbol = ? AND ts = ? AND origin = ?",
                       [symbol, utc_naive(ts), origin]))


def write_slot(slot: Mapping, levels: Sequence[Mapping], strikes: Sequence[Mapping] = ()) -> None:
    """Replace one slot (symbol, ts, origin), its levels and (a live slot) its GEX by strike per expiry set."""
    key = [slot["symbol"], utc_naive(slot["ts"]), slot["origin"]]
    with db.write() as cur:
        cur.execute("DELETE FROM gex_slots WHERE symbol = ? AND ts = ? AND origin = ?", key)
        cur.execute("DELETE FROM gex_levels WHERE symbol = ? AND ts = ? AND origin = ?", key)
        insert_arrow(cur, "gex_slots", _cols([slot], SLOT_COLS))
        if levels:
            insert_arrow(cur, "gex_levels", _cols([{**lv, "symbol": slot["symbol"], "ts": slot["ts"],
                                                    "origin": slot["origin"]} for lv in levels], LEVEL_COLS))
        if strikes:
            cur.execute("DELETE FROM gex_strikes WHERE symbol = ? AND ts = ?", key[:2])
            insert_arrow(cur, "gex_strikes", _cols([{**s, "symbol": slot["symbol"], "ts": slot["ts"]} for s in strikes],
                                                   STRIKE_COLS))


def strike_rows(symbol: str, filter_: str, start: datetime, end: datetime) -> list[dict]:
    """The logged GEX by strike of one expiry set with start < ts <= end, by ts, with the chain's fetch time."""
    return query("SELECT k.*, s.spot, s.chain_asof FROM gex_strikes k JOIN gex_slots s ON s.symbol = k.symbol "
                 "AND s.ts = k.ts AND s.origin = 'live' WHERE k.symbol = ? AND k.filter = ? AND k.ts > ? AND k.ts <= ? "
                 "ORDER BY k.ts", [symbol, filter_, utc_naive(start), utc_naive(end)])


def slot_days(symbol: str, origin: str) -> set[date]:
    """New York dates of the symbol's slots of one origin."""
    return {r["d"] for r in query("SELECT DISTINCT CAST(timezone('America/New_York', timezone('UTC', ts)) AS DATE) d "
                                  "FROM gex_slots WHERE symbol = ? AND origin = ?", [symbol, origin])}


def slots(symbol: str, origin: str, start: datetime, end: datetime, session: str | None = None) -> list[dict]:
    """The symbol's slots of one origin with start < ts <= end (and one session kind), by ts."""
    return query("SELECT * FROM gex_slots WHERE symbol = ? AND origin = ? AND ts > ? AND ts <= ? "
                 "AND (?::VARCHAR IS NULL OR session = ?) ORDER BY ts",
                 [symbol, origin, utc_naive(start), utc_naive(end), session, session])


_JOINED = ("SELECT s.symbol, s.ts, s.origin, s.session, s.spot, s.open, s.high, s.low, s.close, s.bars, s.chain_asof, "
           "s.oi_age_hours, s.strike_step, s.atm_iv, " + ", ".join(f"l.{c}" for c in LEVEL_COLS[3:]) +
           " FROM gex_slots s JOIN gex_levels l USING (symbol, ts, origin)"
           " WHERE l.sign_model = ? AND l.filter = ?")


def levels(symbol: str | None, sign_model: str, filter_: str, start: datetime | None = None,
           end: datetime | None = None, origin: str | None = None) -> list[dict]:
    """Slots with their levels of one sign model and expiry set, by (symbol, ts); symbol None: every symbol."""
    return query(_JOINED + " AND (?::VARCHAR IS NULL OR s.symbol = ?) AND (?::TIMESTAMP IS NULL OR s.ts >= ?)"
                 " AND (?::TIMESTAMP IS NULL OR s.ts <= ?) AND (?::VARCHAR IS NULL OR s.origin = ?)"
                 " ORDER BY s.symbol, s.ts, s.origin",
                 [sign_model, filter_, symbol, symbol, utc_naive(start), utc_naive(start), utc_naive(end),
                  utc_naive(end), origin, origin])


def session_levels(symbol: str, origin: str, start: datetime, end: datetime) -> list[dict]:
    """Every sign model's and expiry set's levels of the symbol's slots with start <= ts <= end, by ts."""
    return query(_JOINED.replace(" WHERE l.sign_model = ? AND l.filter = ?", " WHERE true") +
                 " AND s.symbol = ? AND s.origin = ? AND s.ts >= ? AND s.ts <= ? ORDER BY s.ts",
                 [symbol, origin, utc_naive(start), utc_naive(end)])


def level_columns(sign_model: str, filter_: str) -> dict[str, np.ndarray]:
    """levels() of every symbol as columns (the scorecard's input), by origin, symbol and ts, with `ny` = ts in New
    York wall-clock time."""
    return columns(_JOINED.replace(" FROM gex_slots", ", timezone('America/New_York', timezone('UTC', s.ts)) AS ny"
                                                     " FROM gex_slots") + " ORDER BY s.origin, s.symbol, s.ts",
                   [sign_model, filter_])


def has_any(symbol: str | None = None) -> bool:
    return bool(scalar("SELECT count(*) FROM gex_levels WHERE ?::VARCHAR IS NULL OR symbol = ?", [symbol, symbol]))


def level_counts(sign_model: str, filter_: str) -> dict[str, int]:
    """Logged slots with levels per origin."""
    return {r["origin"]: r["n"] for r in query("SELECT origin, count(*) n FROM gex_levels WHERE sign_model = ? "
                                               "AND filter = ? GROUP BY origin", [sign_model, filter_])}


# ----------------------------------------------------------------------------- wall events
def unscored(origin: str) -> list[tuple[str, date]]:
    """(symbol, New York date) of the logged slots with levels of `origin` whose session is not judged yet."""
    return [(r["symbol"], r["d"]) for r in query(
        "SELECT DISTINCT symbol, CAST(timezone('America/New_York', timezone('UTC', ts)) AS DATE) d FROM gex_levels "
        "WHERE origin = ? EXCEPT SELECT symbol, day FROM gex_scored WHERE origin = ? ORDER BY 1, 2",
        [origin, origin])]


def write_events(symbol: str, day: date, origin: str, events: Sequence[Mapping], at: datetime) -> None:
    """Replace the judged walls of one snapshot session and mark it judged."""
    with db.write() as cur:
        cur.execute("DELETE FROM gex_wall_events WHERE symbol = ? AND day = ? AND origin = ?", [symbol, day, origin])
        cur.execute("INSERT OR REPLACE INTO gex_scored VALUES (?, ?, ?, ?)", [symbol, day, origin, utc_naive(at)])
        if events:
            insert_arrow(cur, "gex_wall_events", _cols([{**e, "symbol": symbol, "day": day, "origin": origin}
                                                        for e in events], EVENT_COLS))


def wall_outcomes(sign_model: str, filter_: str) -> list[dict]:
    """Tested walls and controls with an outcome (held / broken): symbol, origin, control, strength_bucket, outcome,
    resolution."""
    return query("SELECT symbol, origin, control, strength_bucket, outcome, resolution FROM gex_wall_events "
                 "WHERE sign_model = ? AND filter = ? AND outcome IN ('held', 'broken') AND strength_bucket IS NOT NULL",
                 [sign_model, filter_])


def scored_version() -> tuple:
    """Changes whenever another session is judged."""
    r = query("SELECT count(*) n, max(scored_at) latest FROM gex_scored")[0]
    return r["n"], r["latest"]


def hold_counts(sign_model: str, filter_: str) -> list[dict]:
    """Per symbol and strength bucket: held and tested (held + broken) logged walls (no controls)."""
    return query("SELECT symbol, strength_bucket, count(*) FILTER (WHERE outcome = 'held') held, count(*) n "
                 "FROM gex_wall_events WHERE sign_model = ? AND filter = ? AND NOT control "
                 "AND outcome IN ('held', 'broken') AND strength_bucket IS NOT NULL GROUP BY 1, 2",
                 [sign_model, filter_])


# ----------------------------------------------------------------------------- GEX use
def record_view(symbol: str, sign_model: str, at: datetime) -> None:
    with db.write() as cur:
        cur.execute("INSERT OR REPLACE INTO gex_views VALUES (?, ?, ?)", [symbol, utc_naive(at), sign_model])


def viewed_since(since: datetime) -> list[str]:
    """Symbols whose GEX was requested at/after `since`, most recent first."""
    return [r["symbol"] for r in query("SELECT symbol FROM gex_views WHERE viewed_at >= ? ORDER BY viewed_at DESC, "
                                       "symbol", [utc_naive(since)])]


def last_sign_model() -> str | None:
    """The sign model of the most recent GEX request."""
    return scalar("SELECT sign_model FROM gex_views ORDER BY viewed_at DESC LIMIT 1")


# ----------------------------------------------------------------------------- cash-out basis
def has_basis(day: date, symbol: str) -> bool:
    return bool(scalar("SELECT count(*) FROM gex_basis WHERE day = ? AND symbol = ?", [day, symbol]))


def write_basis(day: date, symbol: str, prices: Mapping[str, float], at: datetime) -> int:
    rows = [{"day": day, "symbol": symbol, "osi": o, "price": p, "fetched_at": at} for o, p in prices.items()]
    with db.write() as cur:
        cur.execute("DELETE FROM gex_basis WHERE day = ? AND symbol = ?", [day, symbol])
        return insert_arrow(cur, "gex_basis", _cols(rows, ("day", "symbol", "osi", "price", "fetched_at")))


def basis(day: date, symbol: str) -> tuple[dict[str, float], datetime | None]:
    """({osi: price}, at) of the session's basis ({} and None without one)."""
    rows = query("SELECT osi, price, fetched_at FROM gex_basis WHERE day = ? AND symbol = ?", [day, symbol])
    return {r["osi"]: r["price"] for r in rows}, (rows[0]["fetched_at"] if rows else None)


# ----------------------------------------------------------------------------- retention
def prune(before: datetime, basis_before: date, views_before: datetime, strikes_before: datetime) -> int:
    """Delete slots, levels and judged walls older than `before`, bases before `basis_before`, GEX uses before
    `views_before` and GEX by strike before `strikes_before`. Returns rows deleted."""
    b = utc_naive(before)
    d = b.date()
    n = 0
    with db.write() as cur:
        for sql, arg in (("DELETE FROM gex_slots WHERE ts < ?", b), ("DELETE FROM gex_levels WHERE ts < ?", b),
                         ("DELETE FROM gex_wall_events WHERE day < ?", d), ("DELETE FROM gex_scored WHERE day < ?", d),
                         ("DELETE FROM gex_basis WHERE day < ?", basis_before),
                         ("DELETE FROM gex_strikes WHERE ts < ?", utc_naive(strikes_before)),
                         ("DELETE FROM gex_views WHERE viewed_at < ?", utc_naive(views_before))):
            n += cur.execute(sql, [arg]).fetchone()[0]
    return n

