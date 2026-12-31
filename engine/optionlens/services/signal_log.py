"""The signal log (docs/INTEGRATION.md §5 "Signal log"): the 5-minute logger, the backfill from end-of-day archives and
the judging of logged walls once their session is over. Writes repo/gex_log.py; read by services/signal_score.py.

- Symbols (`symbol_set`): SPY, QQQ, IWM, then the symbols whose GEX was requested in the last GEX_USE_WINDOW (the Gamma
  exposure tab and the chart's gamma chips, most recent first), then watchlist symbols; beyond the core only symbols
  with a stored chain; at most MAX_SYMBOLS. The live hub keeps them in its background set (live/background.py) so
  their 1-minute bars are built.
- Slots (`log_slot`): every 5 minutes in each live session of the symbol's market (US: overnight, pre, regular,
  post; the slot [ts − 5 min, ts) decides the session). Always: the underlying's spot and its 1-minute bars of the
  slot (spot = the last bar's close, else a stored quote from the slot). Option-derived levels only in the regular
  session (options trade only then) and only from a stored chain fetched within CHAIN_MAX_AGE: per sign model (naive
  and the most recently requested one) and expiry set (near / week / all), services/symbol_gex.snapshot over the
  chain re-read at the slot's spot and time (`at_spot`), and per expiry set the GEX by strike near the spot
  (services/gex_heatmap.slot_strikes). Nothing is fetched. One write per symbol and slot (a slot
  already logged is skipped).
- Backfill (`backfill_symbol`): one snapshot per session close from each stored end-of-day archive (option_eod) of the
  last SIGNAL_RETENTION_DAYS, at the archive's underlying price and the close, origin "backfill" (daily resolution;
  no wall status). The nightly job keeps adding each new archive.
- Judging (`score`): once a session is over, every logged wall and its controls (analytics/wall_events.py): live
  walls on the logged 5-minute slots' bars of their session, backfilled walls on the next session's finest stored
  bars (1m, 5m, 15m, 1h; else its daily bar).
- Cash-out basis: the first regular-session slot whose chain was fetched after the open stores every contract's price
  (iv_rule.quote_price) as the session's profit basis.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import numpy as np

from ..analytics import gex, iv_rule, oi_estimate, sessions
from ..analytics.calendar import NY, OPEN, close_dt
from ..analytics.chain import ChainArrays
from ..analytics.markets import calendar_for, market_of
from ..analytics.vol import atm_iv_by_expiry
from ..analytics.wall_events import Bar, Wall, judge
from ..repo import bars as bars_repo
from ..repo import gex_log
from ..repo import intraday as intraday_repo
from ..repo import options as options_repo
from ..repo import quotes as quotes_repo
from ..repo import user as user_repo
from . import context as ctx
from . import intraday as intraday_svc
from . import gex_heatmap, symbol_gex

CORE = ("SPY", "QQQ", "IWM")
MAX_SYMBOLS = 40
GEX_USE_WINDOW = timedelta(days=7)
USE_RECORD_INTERVAL_S = 3600          # a symbol's GEX use is written at most this often (per sign model)
SLOT = timedelta(minutes=5)
CHAIN_MAX_AGE = timedelta(hours=2)
ATM_IV_MIN_DAYS = 7                   # atm_iv: the first expiry at least this many days out
SIGNAL_RETENTION_DAYS = 365
LIVE, BACKFILL = "live", "backfill"
FILTERS = symbol_gex.FLIP_SETS        # near, week, all
INTRADAY_INTERVALS = ("1m", "5m", "15m", "1h")   # backfilled walls are judged on the finest stored
BARS_WAIT = timedelta(days=3)         # a backfilled session waits this long for the next session's bars

_used: dict[tuple[str, str], datetime] = {}


def slot_of(ts: datetime) -> datetime:
    """The 5-minute slot boundary at or before ts (aware New York)."""
    t = ts.astimezone(NY)
    return t.replace(minute=t.minute - t.minute % 5, second=0, microsecond=0)


def note_use(symbol: str, sign_model: str, now: datetime | None = None) -> None:
    """The user requested the symbol's GEX (throttled per symbol and sign model)."""
    now = now or datetime.now(timezone.utc)
    last = _used.get((symbol, sign_model))
    if last is None or (now - last).total_seconds() >= USE_RECORD_INTERVAL_S:
        _used[(symbol, sign_model)] = now
        gex_log.record_view(symbol, sign_model, now)


def sign_models() -> tuple[str, ...]:
    """naive and the sign model of the most recent GEX request (the user's choice) when it differs."""
    last = gex_log.last_sign_model()
    return ("naive",) if last in (None, "naive") else ("naive", last)


def symbol_set(now: datetime) -> list[str]:
    """The logged symbols (module docstring)."""
    served = set(options_repo.served_symbols())
    extra = [s for s in (*gex_log.viewed_since(now - GEX_USE_WINDOW), *user_repo.watchlist_symbols()) if s in served]
    return list(dict.fromkeys((*CORE, *extra)))[:MAX_SYMBOLS]


# ----------------------------------------------------------------------------- one slot
def _bar_context(symbol: str, slot: datetime) -> dict | None:
    """The underlying in [slot − 5 min, slot): spot and OHLC of its 1m bars, else a quote stamped in the slot."""
    rows = intraday_svc.stored_1m(symbol, (slot - SLOT, slot - timedelta(microseconds=1)))
    if rows:
        return {"spot": float(rows[-1]["close"]), "open": float(rows[0]["open"]),
                "high": max(float(r["high"]) for r in rows), "low": min(float(r["low"]) for r in rows),
                "close": float(rows[-1]["close"]), "bars": len(rows)}
    q = quotes_repo.get_quote(symbol)
    if q is None or not q.price or not (slot - SLOT <= q.ts <= slot + SLOT):
        return None
    return {"spot": float(q.price), "open": None, "high": None, "low": None, "close": None, "bars": 0}


def _atm_iv(ca: ChainArrays, day: date) -> float | None:
    return next((r["atm_iv"] for r in atm_iv_by_expiry(ca)
                 if r["atm_iv"] is not None and (r["expiry"] - day).days >= ATM_IV_MIN_DAYS), None)


def _levels(ca: ChainArrays, now: datetime, bars: list[dict], status: bool) -> list[dict]:
    prof = gex.Profiles.of(ca)
    out = []
    for sm in sign_models():
        for f in FILTERS:
            lv = symbol_gex.snapshot(ca, now, f, sm, prof, bars)
            if not status:
                lv["call_wall_status"] = lv["put_wall_status"] = None
            out.append({**lv, "sign_model": sm, "filter": f})
    return out


def _chain_fields(ca: ChainArrays, now: datetime, step: float | None) -> dict:
    oi_at = oi_estimate.oi_asof(ca.asof, calendar_for(ca.symbol))
    return {"chain_asof": ca.asof, "oi_age_hours": (now - oi_at).total_seconds() / 3600, "strike_step": step,
            "atm_iv": _atm_iv(ca, now.astimezone(NY).date())}


def _store_basis(ca: ChainArrays, day: date) -> None:
    price, _, _ = iv_rule.quote_price(ca.bid, ca.ask, ca.last)
    ok = np.isfinite(price) & np.array([o is not None for o in ca.osi], dtype=bool)
    gex_log.write_basis(day, ca.symbol, {ca.osi[i]: float(price[i]) for i in np.nonzero(ok)[0]}, ca.asof)


def log_slot(symbol: str, slot: datetime) -> str:
    """Log one symbol's slot ending at ``slot`` (module docstring). Returns what was logged: "levels" | "spot" |
    "closed" (no live session) | "logged" (already) | "no price"."""
    market = market_of(symbol).code
    kind = sessions.live_kind_at(slot - timedelta(seconds=1), market)
    if kind is None:
        return "closed"
    if gex_log.has_slot(symbol, slot, LIVE):
        return "logged"
    bar = _bar_context(symbol, slot)
    if bar is None:
        return "no price"
    row = {"symbol": symbol, "ts": slot, "origin": LIVE, "session": kind, **bar, "logged_at": datetime.now(timezone.utc),
           "chain_asof": None, "oi_age_hours": None, "strike_step": None, "atm_iv": None}
    levels: list[dict] = []
    strikes: list[dict] = []
    ca0 = ctx.load_chain_arrays(symbol, ensure_fresh=False) if kind == "regular" else None
    if ca0 is not None and slot - CHAIN_MAX_AGE <= ca0.asof:
        ca, priced = symbol_gex.both_at_spot(ca0, bar["spot"], slot)
        levels = _levels(ca, slot, symbol_gex.session_bars(symbol, slot), status=True)
        strikes = gex_heatmap.slot_strikes(ca, slot)
        row.update(_chain_fields(priced, slot, levels[0]["strike_step"]))
        day = sessions.trade_date(slot - timedelta(seconds=1), market)
        if ca0.asof >= datetime.combine(day, OPEN, NY) and not gex_log.has_basis(day, symbol):
            _store_basis(ctx.all_roots(ca0), day)
    for lv in levels:
        lv.pop("strike_step")
    gex_log.write_slot(row, levels, strikes)
    return "levels" if levels else "spot"


# ----------------------------------------------------------------------------- backfill
def backfill_symbol(symbol: str, today: date) -> int:
    """Snapshots at each stored end-of-day archive's close not rebuilt yet (last SIGNAL_RETENTION_DAYS). Returns
    snapshots written."""
    have = gex_log.slot_days(symbol, BACKFILL)
    since = today - timedelta(days=SIGNAL_RETENTION_DAYS)
    n = 0
    for day in options_repo.eod_dates(symbol):
        if day < since or day in have or day > today:
            continue
        ca0 = ctx.eod_chain_arrays(symbol, day)
        if ca0 is None or not ca0.spot or not np.isfinite(ca0.spot):
            continue
        at = close_dt(day)
        ca, priced = symbol_gex.both_at_spot(ca0, ca0.spot, at)
        levels = _levels(ca, at, [], status=False) if (ca.oi > 0).any() else []
        row = {"symbol": symbol, "ts": at, "origin": BACKFILL, "session": "close", "spot": float(ca.spot),
               "open": None, "high": None, "low": None, "close": None, "bars": 0,
               "logged_at": datetime.now(timezone.utc), "chain_asof": None, "oi_age_hours": None,
               "strike_step": None, "atm_iv": None}
        if levels:
            row.update(_chain_fields(priced, at, levels[0]["strike_step"]))
        for lv in levels:
            lv.pop("strike_step")
        gex_log.write_slot(row, levels)
        n += 1
    return n


# ----------------------------------------------------------------------------- judging walls
def _walls(rows: list[dict]) -> list[Wall]:
    out = []
    for r in rows:
        for side in ("call", "put"):
            k = r[f"{side}_wall"]
            if k is not None:
                out.append(Wall(side, float(k), r["ts"], r[f"{side}_wall_strength"], float(r["spot"]),
                                float(r["strike_step"] or 0.0)))
    return out


def _slot_bars(symbol: str, start: datetime, end: datetime) -> list[Bar]:
    """The logged live slots of a regular session as 5-minute bars (a slot without 1m bars: its spot)."""
    rows = gex_log.slots(symbol, LIVE, start, end, session="regular")
    return [Bar(r["ts"] - SLOT, *((r["open"], r["high"], r["low"], r["close"]) if r["bars"] else (r["spot"],) * 4))
            for r in rows]


def _next_session_bars(symbol: str, day: date, now: datetime) -> tuple[list[Bar], str] | None:
    """The regular session after ``day``: its finest stored bars and their resolution; None while it is not over (or
    its bars may still come)."""
    market = market_of(symbol).code
    nxt = calendar_for(symbol).next_trading_day(day)
    w = sessions.window(nxt, "regular", market)
    if w is None or now < w.end:
        return None
    for iv in INTRADAY_INTERVALS:
        rows = intraday_repo.bars(symbol, iv, w.start, w.end - timedelta(microseconds=1))
        if rows and rows[0]["ts"] <= w.start + timedelta(minutes=30) and rows[-1]["ts"] >= w.end - timedelta(hours=1):
            return [Bar(r["ts"], r["open"], r["high"], r["low"], r["close"]) for r in rows], iv
    d = bars_repo.get_bars(symbol, nxt, nxt)
    if len(d["close"]):
        o, h, lo, c = (float(d[k][0]) for k in ("open", "high", "low", "close"))
        if np.isfinite([o, h, lo]).all():
            return [Bar(w.start, o, h, lo, c)], "1d"
    return ([], "1d") if now >= w.end + BARS_WAIT else None


def score_session(symbol: str, day: date, origin: str, now: datetime) -> bool:
    """Judge one snapshot session's walls once its bars are complete. Returns whether it was judged."""
    market = market_of(symbol).code
    if origin == LIVE:
        w = sessions.window(day, "regular", market)
        if w is None:
            gex_log.write_events(symbol, day, origin, [], now)
            return True
        if now < w.end:
            return False
        bars, resolution = _slot_bars(symbol, w.start, w.end), "5m"
        start, end = w.start, w.end
    else:
        got = _next_session_bars(symbol, day, now)
        if got is None:
            return False
        bars, resolution = got
        start = end = close_dt(day)
    rows = gex_log.session_levels(symbol, origin, start, end)
    events = []
    for (sm, f) in sorted({(r["sign_model"], r["filter"]) for r in rows}):
        for e in judge(_walls([r for r in rows if r["sign_model"] == sm and r["filter"] == f]), bars):
            events.append({"sign_model": sm, "filter": f, "side": e.side, "strike": e.strike, "control": e.control,
                           "strength": e.strength, "strength_bucket": e.strength_bucket,
                           "registered_at": e.registered_at, "tested_at": e.tested_at, "outcome": e.outcome,
                           "resolution": resolution})
    gex_log.write_events(symbol, day, origin, events, now)
    return True


def score(now: datetime) -> int:
    """Judge every logged session that is over and not judged yet. Returns sessions judged."""
    return sum(score_session(sym, day, origin, now) for origin in (LIVE, BACKFILL)
               for sym, day in gex_log.unscored(origin))

