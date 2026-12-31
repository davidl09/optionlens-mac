"""The gamma heatmap (types.ts GexHeatmap; docs/INTEGRATION.md §5 "Gamma heatmap"): one session's GEX by strike every
5 minutes, each column at that time's own price.

A column is `logged` when the signal logger stored the slot's GEX by strike (services/signal_log.py: the chain, IVs and
flow of that moment), else `rebuilt` when the slot's price is known: from the day's chain (`_day_chain`), its open
interest (the session's: it is published once a day) and IVs held for the whole day, at the slot's price and time.
A slot without a price, or a day without a chain, stays empty. The slot ending at the close is left out: its expiring
contracts are gone, so it would show another set of contracts than the day's other columns.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import date, datetime, timedelta

import numpy as np

from ..analytics import flow, gex, iv_rule, oi_estimate, sessions
from ..analytics.calendar import NY
from ..analytics.chain import ChainArrays
from ..analytics.markets import calendar_for, market_of
from ..models import normalize_symbol
from ..repo import gex_log
from ..repo import intraday as intraday_repo
from ..repo import options as options_repo
from . import context as ctx
from . import intraday as intraday_svc
from . import symbol_gex
from .errors import BadRequest
from .symbol_options import require_chain

SLOT = timedelta(minutes=5)
RANGES = {"1": 0.01, "2": 0.02, "3": 0.03}   # strike rows: the day's price range widened by this much ...
MIN_SIDE = 8                                 # ... and at least this many strikes beyond it on either side
LOGGED_RANGE, LOGGED_SIDE = 0.06, 12         # strikes logged per slot: spot ± 6%, at least 12 on either side
STRIKES_RETENTION_DAYS = 90
DAYS_BACK, DAYS_MAX = 45, 20                 # days offered: the newest DAYS_MAX with a chain of the last DAYS_BACK days
ONE_MINUTE_DAYS = timedelta(days=8)          # older sessions: 5-minute bars (1-minute ones are kept 10 days)
FETCH_AFTER = timedelta(minutes=20)          # a slot without a price this old has its bars fetched (candles lag ~15 min)
LOGGED, REBUILT = "logged", "rebuilt"


# ----------------------------------------------------------------------------- one time
def strike_gex(ca: ChainArrays, at: datetime, which: str) -> dict | None:
    """GEX by strike of an expiry set at the chain's spot (``ca``: symbol_gex.at_spot): the gex_strikes columns
    (schema.sql) over every strike. None without a contract with open interest and gamma."""
    if which not in gex.EXPIRY_SETS and date.fromisoformat(which) not in ca.expiries:
        return None                       # a single expiry this day's chain does not list
    g = gex.gamma_now(ca)
    on = symbol_gex.in_expiries(ca, symbol_gex.expiry_set(ca, which, at)) & (ca.oi > 0) & np.isfinite(g)
    if not on.any():
        return None
    size = gex.contract_gex(g[on], ca.oi[on], ca.spot, sign=1.0)
    c, k = ca.is_call[on], ca.strike[on]
    measured = ca.flow_buy is not None and bool((flow.attributed(ca.flow_buy, ca.flow_sell) & on).any())
    by_flow = size * gex.signs(ca, ca.spot, "flow")[on]
    out = gex.strike_sums(k, call_gex=np.where(c, size, 0), put_gex=np.where(c, 0, size),
                          call_flow=np.where(c, by_flow, 0), put_flow=np.where(c, 0, by_flow))
    totals = [float((size * gex.signs(ca, ca.spot, m)[on]).sum()) if m != "flow" or measured else None
              for m in gex.SIGN_MODELS]
    return {"strikes": out.pop("strike"), **out, "totals": totals}


def _window(strikes: np.ndarray, lo: float, hi: float, pct: float, side: int) -> np.ndarray:
    """Which of the ascending strikes lie in [lo, hi] widened by `pct`, with at least `side` strikes beyond each end."""
    i, j = np.searchsorted(strikes, lo), np.searchsorted(strikes, hi, side="right")
    n = np.arange(len(strikes))
    return ((strikes >= lo * (1 - pct)) & (strikes <= hi * (1 + pct))) | ((n >= i - side) & (n < j + side))


def slot_strikes(ca: ChainArrays, slot: datetime) -> list[dict]:
    """The gex_strikes rows of a live slot (services/signal_log.py), one per logged expiry set."""
    out = []
    for f in symbol_gex.FLIP_SETS:
        s = strike_gex(ca, slot, f)
        if s is None:
            continue
        near = _window(s["strikes"], ca.spot, ca.spot, LOGGED_RANGE, LOGGED_SIDE)
        out.append({"filter": f, "totals": s["totals"],
                    **{k: s[k][near].tolist() for k in ("strikes", "call_gex", "put_gex", "call_flow", "put_flow")}})
    return out


def _net(s: dict, spot: float, model: str) -> np.ndarray:
    """Net GEX per strike of a strike_gex / gex_strikes row under a sign model."""
    if model == "flow":
        return np.asarray(s["call_flow"], dtype=float) + np.asarray(s["put_flow"], dtype=float)
    k = np.asarray(s["strikes"], dtype=float)
    return (np.asarray(s["call_gex"], dtype=float) * gex.dealer_sign(k, np.ones(len(k), bool), spot, model)
            + np.asarray(s["put_gex"], dtype=float) * gex.dealer_sign(k, np.zeros(len(k), bool), spot, model))


# ----------------------------------------------------------------------------- the day
def _session(symbol: str, day: date) -> sessions.Window | None:
    return sessions.window(day, "regular", market_of(symbol).code)


def _latest_day(symbol: str, now: datetime) -> date:
    """The newest session with a finished 5-minute slot."""
    cal, d = calendar_for(symbol), now.astimezone(NY).date()
    w = _session(symbol, d)
    return d if w is not None and now >= w.start + SLOT else cal.prev_trading_day(d)


def _slots(w: sessions.Window, now: datetime) -> list[datetime]:
    """The ends of the session's finished 5-minute slots, without the one ending at the close."""
    n = int((w.end - w.start) / SLOT)
    return [t for i in range(1, n) if (t := w.start.astimezone(NY) + i * SLOT) <= now]


def _prices(symbol: str, w: sessions.Window, slots: list[datetime]) -> dict[datetime, float]:
    """The underlying at each slot's end: its last stored 1-minute (else 5-minute) close, else the price the signal log recorded."""
    out = {t: r["spot"] for r in gex_log.slots(symbol, "live", w.start, w.end) if (t := r["ts"].astimezone(NY)) in slots}
    span = (w.start, w.end - timedelta(microseconds=1))
    for b in (*intraday_repo.bars(symbol, "5m", *span), *intraday_svc.stored_1m(symbol, span)):   # 1m last: finer
        t = w.start + SLOT * ((b["ts"] - w.start) // SLOT + 1)
        if t in slots:
            out[t] = float(b["close"])       # ascending bars: the slot's last one stays
    return out


async def fill_bars(symbol: str, day: date | None) -> None:
    """Fetch the session's bars when slots old enough to have them lack a price (the app was not running)."""
    sym, now = normalize_symbol(symbol), symbol_gex.now_ny()
    w = _session(sym, day or _latest_day(sym, now))
    if w is None or w.start >= now:
        return
    old = [t for t in _slots(w, now) if t <= now - FETCH_AFTER]
    have = await asyncio.to_thread(_prices, sym, w, old)
    if len(have) < len(old):
        await intraday_svc.ensure(sym, "1m" if now - w.start < ONE_MINUTE_DAYS else "5m", (w.start, min(w.end, now)), now)


def _day_chain(symbol: str, day: date, current: ChainArrays, latest: bool) -> ChainArrays | None:
    """The chain a session is rebuilt from, every root (ctx.all_roots): its end-of-day archive, else the current chain
    when it was fetched in that session (or, for the `latest` session, whatever is stored: the same chain the Gamma
    exposure tab reads). A contract without an IV there (one that expired that day has none at the close) takes the
    previous archive's."""
    ca = ctx.eod_chain_arrays(symbol, day)
    if ca is None:
        fetched_in = iv_rule.session_start(current.asof, calendar_for(symbol)).date()
        if fetched_in != day and not (latest and fetched_in < day):
            return None
        ca = current
    ca = ctx.all_roots(ca)
    prior = options_repo.prior_eod_date(day, symbol)
    before = ctx.eod_chain_arrays(symbol, prior) if prior else None
    if before is not None:
        before = ctx.all_roots(before)
        iv = dict(zip(before.osi, before.iv))
        ok = np.isfinite(ca.iv) & (ca.iv > 0)
        ca = replace(ca, iv=np.where(ok, ca.iv, np.array([iv.get(o, np.nan) for o in ca.osi], dtype=float)))
    return ca


def _days(symbol: str, latest: date) -> list[date]:
    since = latest - timedelta(days=DAYS_BACK)
    have = {latest, *options_repo.eod_dates(symbol), *gex_log.slot_days(symbol, "live")}
    cal = calendar_for(symbol)
    return sorted((d for d in have if since <= d <= latest and cal.is_trading_day(d)), reverse=True)[:DAYS_MAX]


def heatmap(symbol: str, day: date | None = None, expiries: str = "near", sign_model: str = "naive",
            range_: str = "2") -> dict:
    """GexHeatmap (types.ts); module docstring. ``expiries``: as symbol_gex.exposure, chosen as of each time (near = the
    options expiring that day and the next); ``range_``: RANGES."""
    if range_ not in RANGES:
        raise BadRequest(f"range must be one of {', '.join(RANGES)}")
    if sign_model not in gex.SIGN_MODELS:
        raise BadRequest(f"sign_model must be one of {', '.join(gex.SIGN_MODELS)}")
    now = symbol_gex.now_ny()
    current = require_chain(symbol)
    sym, cal = current.symbol, calendar_for(current.symbol)
    latest = _latest_day(sym, now)
    day = day or latest
    w = _session(sym, day)
    if w is None or day > latest:
        raise BadRequest(f"{day} is not a finished or running session")
    slots = _slots(w, now)
    prices = _prices(sym, w, slots)
    logged = {r["ts"].astimezone(NY): r for r in gex_log.strike_rows(sym, expiries, w.start, w.end)} \
        if expiries in symbol_gex.FLIP_SETS else {}
    base = _day_chain(sym, day, current, day == latest) if any(t in prices and t not in logged for t in slots) else None
    if expiries not in gex.EXPIRY_SETS:
        symbol_gex.expiry_set(current, expiries, now)       # an unknown expiry: 4xx
    bs_ = None if base is None else symbol_gex.customer_flow(base, w.start, day)

    cols: list[dict] = []
    rows: list[tuple[np.ndarray, np.ndarray] | None] = []
    naive, by_flow = gex.SIGN_MODELS.index("naive"), gex.SIGN_MODELS.index("flow")
    for t in slots:
        s, source, spot, asof = logged.get(t), LOGGED, prices.get(t), None
        if s is not None:
            spot, asof = float(s["spot"]), s["chain_asof"]
        elif base is not None and spot is not None:
            s, source, asof = strike_gex(symbol_gex.at_spot(base, spot, t, bs_), t, expiries), REBUILT, base.asof
        rows.append(None if s is None else (np.asarray(s["strikes"], dtype=float), _net(s, spot, sign_model)))
        tot = s["totals"] if s else [None] * len(gex.SIGN_MODELS)
        cols.append({"at": t, "spot": spot, "source": source if s else None, "chain_asof": asof if s else None,
                     "oi_stale": bool(s) and oi_estimate.oi_asof(asof, cal) < oi_estimate.oi_asof(t, cal),
                     "total_net_gex": tot[gex.SIGN_MODELS.index(sign_model)], "total_naive": tot[naive],
                     "total_flow": tot[by_flow]})

    strikes = np.unique(np.concatenate([r[0] for r in rows if r is not None] or [np.zeros(0)]))
    seen = [c["spot"] for c in cols if c["source"]]
    if len(strikes):
        strikes = strikes[_window(strikes, min(seen), max(seen), RANGES[range_], MIN_SIDE)]
    net = []
    for r in rows:
        at = {} if r is None else dict(zip(r[0].tolist(), r[1].tolist()))
        net.append([None if (v := at.get(k)) is None else float(round(v)) for k in strikes.tolist()])
    reason = None
    if not len(strikes):
        reason = ("no price of this session is stored" if not prices else
                  "no option chain of this day is stored" if base is None else
                  "no open interest on these expiries")
    return {"symbol": sym, "day": day, "days": _days(sym, latest), "evaluated_at": now, "expiries_filter": expiries,
            "sign_model": sign_model, "range": range_, "reason": reason, "strikes": strikes.tolist(), "columns": cols,
            "net_gex": net}
