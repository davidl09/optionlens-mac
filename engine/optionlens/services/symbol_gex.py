"""Per-symbol dealer positioning (types.ts Gex, GexCashout, GexClock; docs/INTEGRATION.md §5 "Dealer positioning"):
analytics/gex.py (GEX, walls, flip, sign models), analytics/dealer_flows.py (vanna, charm, hedge flows),
analytics/walls.py (wall status; hold rates from services/signal_score.py), analytics/oi_estimate.py (OI age and
band), analytics/cashout.py and the event mode (analytics/event_vol.py over analytics/macro_events.py or the symbol's
earnings) over the stored current chain.

One clock: every figure is evaluated at `now` (the request time; tests pin `now_ny`) with each contract's years to
the 16:00 ET close of its expiry from then (`at_spot`), at the live `spot` the page passes, else the chain's spot.
Expiries that closed before now are left out. An index's AM- and PM-settled contracts of one day both count
(ctx.all_roots), the AM ones until they settle at that day's open; ATM IVs come from the PM ones.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

import numpy as np

from ..analytics import bs, dealer_flows as df, event_vol, flow, gex, iv_rule, macro_events, oi_estimate, sessions
from ..analytics import cashout as co
from ..analytics import walls as wl
from ..analytics.calendar import NY, OPEN, TradingCalendar, close_dt, now_ny
from ..analytics.chain import ChainArrays
from ..analytics.markets import calendar_for, market_of
from ..analytics.roots import PM_ROOTS, am_settled
from ..analytics.vol import atm_iv_by_expiry
from ..models import normalize_symbol
from ..repo import gex_log
from ..repo import flow as flow_repo
from ..repo import options as options_repo
from ..repo import symbols as symbols_repo
from . import context as ctx
from . import intraday as intraday_svc
from . import signal_score
from .errors import BadRequest
from .symbol_options import expiry_list, parse_expiry, require_chain

RANGES = {"15": 0.15, "25": 0.25, "all": None}   # strike rows shown: spot ± 15% / 25% / every stored strike
FLIP_SETS = ("near", "week", "all")
MACRO_KINDS = ("index", "etf")                    # symbols whose scheduled vol events are macro ones
YEAR = 365.0 * 86400.0
CHARM_STEP = timedelta(minutes=5)                 # charm flow integration step (longer horizons: CHARM_MAX_STEPS)
CHARM_MAX_STEPS = 78                              # one regular session of 5-minute steps
PATH_EVERY = 3                                    # charm path: every 3rd step (15 minutes)
CLOCK_STEP_TIME = timedelta(minutes=15)           # gamma clock time step
CLOCK_RANGE, CLOCK_STEP = 0.03, 0.0025            # gamma clock prices: spot ± 3% in 0.25% steps
CASHOUT_MAX = 50
VANNA_LOGGED = (-5, 5)                            # the logged vanna flows: IV change in vol points


def at_spot(ca: ChainArrays, spot: float, now: datetime,
            flow_bs: tuple[np.ndarray, np.ndarray] | None = None) -> ChainArrays:
    """The chain re-read at ``spot`` and ``now``: every contract's years to its expiry's 16:00 ET close from now (0 once
    closed) and its gamma from Black-Scholes at that spot with its IV (the stored gammas belong to the chain's spot and
    fetch time; near expiry both matter). A contract without an IV keeps its stored gamma. AM-settled index contracts
    that have settled hold no position any more: no OI, no volume. ``flow_bs``: customer_flow already read."""
    t = np.array([iv_rule.years_to_expiry(e, now) for e in ca.expiries], dtype=float)
    has_iv = np.isfinite(ca.iv) & (ca.iv > 0)
    buy, sell = customer_flow(ca, now) if flow_bs is None else flow_bs
    gone = _settled(ca, now)
    return replace(ca, spot=float(spot), t=t[ca.exp_idx], gamma=np.where(has_iv, np.nan, ca.gamma),
                   oi=np.where(gone, 0.0, ca.oi), volume=np.where(gone, 0.0, ca.volume), flow_buy=buy, flow_sell=sell)


def _settled(ca: ChainArrays, at: datetime) -> np.ndarray:
    """Per chain row: an AM-settled index contract that has settled by `at`."""
    if ca.symbol not in PM_ROOTS:
        return np.zeros(len(ca), dtype=bool)
    return np.array([am_settled(o, ca.expiries[i], at) for o, i in zip(ca.osi, ca.exp_idx)], dtype=bool)


def customer_flow(ca: ChainArrays, now: datetime, before: date | None = None) -> tuple[np.ndarray, np.ndarray]:
    """(customer buys, sells) per chain row over the flow.FLOW_WINDOW_DAYS to now, or to the day before `before`
    (repo/flow.py; NaN: none recorded)."""
    since = now.astimezone(NY).date() - timedelta(days=flow.FLOW_WINDOW_DAYS)
    got = flow_repo.window(ca.symbol, since, before)
    for o, old in ctx.old_codes(ca).items() if got else ():     # flow recorded before AM contracts had their own code
        if old in got:
            b, s = got.get(o, (0.0, 0.0))
            got[o] = (b + got[old][0], s + got[old][1])
    pairs = [got.get(o, (np.nan, np.nan)) for o in ca.osi]
    a = np.array(pairs, dtype=float).reshape(len(pairs), 2)
    return a[:, 0], a[:, 1]


def _validate(range_: str = "15", walls: str = "sides", sign_model: str = "naive", spot: float | None = None) -> None:
    if walls not in gex.WALL_RULES:
        raise BadRequest(f"walls must be one of {', '.join(gex.WALL_RULES)}")
    if range_ not in RANGES:
        raise BadRequest(f"range must be one of {', '.join(RANGES)}")
    if sign_model not in gex.SIGN_MODELS:
        raise BadRequest(f"sign_model must be one of {', '.join(gex.SIGN_MODELS)}")
    if spot is not None and not spot > 0:
        raise BadRequest("spot must be positive")


def _load(symbol: str, spot: float | None, now: datetime) -> tuple[ChainArrays, ChainArrays]:
    ca = require_chain(symbol)
    return both_at_spot(ca, ca.spot if spot is None else spot, now)


def both_at_spot(ca: ChainArrays, spot: float, now: datetime) -> tuple[ChainArrays, ChainArrays]:
    """at_spot of (every contract, the ones per-expiry prices and IVs are read from) of a stored chain `ca`: the same
    object unless an index lists AM and PM contracts of one day (ctx.all_roots)."""
    priced, full = at_spot(ca, spot, now), ctx.all_roots(ca)
    return priced if full is ca else at_spot(full, spot, now), priced


def _alive(ca: ChainArrays, now: datetime) -> list[date]:
    return [e for e in ca.expiries if close_dt(e) > now]


def expiry_set(ca: ChainArrays, which: str, now: datetime) -> list[date]:
    """The unexpired expiries of an expiry set (gex.select_expiries as of now) or of one listed expiry."""
    alive = _alive(ca, now)
    if which in gex.EXPIRY_SETS:
        return gex.select_expiries(alive, now.astimezone(NY).date(), which)
    d = parse_expiry(ca, which, None)
    return [d] if d in alive else []


def in_expiries(ca: ChainArrays, expiries: list[date]) -> np.ndarray:
    return np.isin(ca.exp_idx, [ca.expiries.index(e) for e in expiries])


def _modelled(ca: ChainArrays) -> np.ndarray:
    """Rows Black-Scholes can value now: an IV and time left."""
    return np.isfinite(ca.iv) & (ca.iv > 0) & (ca.t > 0)


def session_close(now: datetime, cal: TradingCalendar) -> datetime:
    """The regular close of the session now is in or before: today's while it has not closed, else the next trading
    day's."""
    ts = now.astimezone(NY)
    d = ts.date()
    if not (cal.is_trading_day(d) and ts.time() < cal.close_time(d)):
        d = cal.next_trading_day(d)
    return datetime.combine(d, cal.close_time(d), NY)


def _years(a: datetime, b: datetime) -> float:
    return max((b - a).total_seconds(), 0.0) / YEAR


def _diff(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else a - b


def _span(*xs: float | None) -> list[float] | None:
    v = [x for x in xs if x is not None]
    return [min(v), max(v)] if v else None


def _levels(e: dict) -> dict:
    return {"total_net_gex": e["total_net_gex"], "flip": e["flip"],
            "call_wall": e["call_wall"]["strike"] if e["call_wall"] else None,
            "put_wall": e["put_wall"]["strike"] if e["put_wall"] else None}


def _by_strike(strike, **cols) -> dict[tuple[str, float], float]:
    k = gex.strike_sums(strike, **cols)
    return {(name, float(x)): float(v) for name in cols for x, v in zip(k["strike"], k[name])}


def session_bars(symbol: str, now: datetime) -> list[dict]:
    """Today's regular-session 1m bars so far (stored and live; nothing is fetched)."""
    w = sessions.window(now.astimezone(NY).date(), "regular", market_of(symbol).code)
    if w is None or now <= w.start:
        return []
    return intraday_svc.stored_1m(symbol, (w.start, min(now, w.end)))


def _walls_detail(out: dict, ca: ChainArrays, sel: _Selection, prof: gex.Profiles, bars: list[dict],
                  now: datetime) -> dict:
    spot = ca.spot
    g = gex.gamma_now(ca)
    rows = sel.on & np.isfinite(g)
    total_abs = float(np.abs(gex.contract_gex(g[rows], ca.oi[rows], spot, sign=sel.sign[rows])).sum())
    net = prof.net(sel.weight)
    step = wl.strike_step(ca.strike, spot)
    closes = [float(b["close"]) for b in bars]
    cutoff = now - timedelta(minutes=wl.APPROACH_MINUTES + 1)     # bars are stamped with their start
    ago = next((float(b["close"]) for b in reversed(bars) if b["ts"] <= cutoff), None)

    def one(side: str, w: dict | None) -> dict | None:
        if w is None:
            return None
        k = w["strike"]
        strength = abs(w["gex"]) / total_abs if total_abs > 0 else None
        beyond = wl.regime_beyond(side, k, prof.grid, net)
        return {"strike": k, "gex": w["gex"], "distance": k - spot, "distance_pct": k / spot - 1,
                "strength": strength, "strength_bucket": wl.strength_bucket(strength),
                "status": wl.status(side, k, closes, spot, step, ago), "beyond_regime": beyond,
                "zone": wl.zone_text(side, k, beyond), "hold_rate": None}

    return {"call": one("call", out["call_wall"]), "put": one("put", out["put_wall"]), "strike_step": step,
            "bars": len(bars)}


def _event(ca: ChainArrays, priced: ChainArrays, now: datetime, alive: list[date], m: np.ndarray,
           weight: np.ndarray) -> dict | None:
    """The next scheduled vol event inside the chain's unexpired expiries: a macro one (index / ETF) or earnings."""
    if not alive:
        return None
    row = symbols_repo.get_symbol(ca.symbol)
    term = atm_iv_by_expiry(priced)
    if row and row.get("kind") in MACRO_KINDS:
        ev = macro_events.next_after(now, close_dt(alive[-1]))
        if ev is None:
            return None
        head = {"kind": ev.kind, "name": ev.name, "at": ev.at, "source": ev.source, "confirmed": ev.confirmed}
        est, why = event_vol.estimate(term, ev.day, ev.at, label=ev.kind.upper())
    else:
        reaction, est, why = event_vol.chain_event(priced, now)
        if reaction is None or event_vol.event_instant(reaction) > close_dt(alive[-1]):
            return None
        head = {"kind": "earnings", "name": "Earnings reaction", "at": event_vol.event_instant(reaction),
                "source": None, "confirmed": True}
    if est is None:
        return {**head, "implied_move": None, "variance": None, "base_iv": None, "method": None,
                "expiries_used": None, "reason": why, "iv_drop": [], "vanna_flow": None}
    drops = []
    for r in term:
        if r["atm_iv"] is None or r["t"] <= 0 or r["expiry"] not in alive or r["expiry"] < head["at"].date():
            continue
        after = float(df.iv_after_event(r["atm_iv"], r["t"], est))
        drops.append({"expiry": r["expiry"], "atm_iv": r["atm_iv"], "iv_after": after,
                      "drop_pts": (r["atm_iv"] - after) * 100})
    flow = df.event_vanna_flow(ca.spot, ca.strike[m], ca.t[m], ca.iv[m], ca.r, ca.q, ca.is_call[m], weight[m], est,
                               _years(now, head["at"]))
    return {**head, "implied_move": est.move, "variance": est.variance, "base_iv": est.base_iv, "method": est.method,
            "expiries_used": list(est.expiries), "reason": None, "iv_drop": drops, "vanna_flow": flow}


@dataclass(frozen=True)
class _Selection:
    """The contracts of an expiry set with open interest under a sign model: `on` per chain row, `sign` (dealer sign),
    `weight` (sign × OI where on, else 0) and `m` (on and Black-Scholes can value it now)."""
    on: np.ndarray
    sign: np.ndarray
    weight: np.ndarray
    m: np.ndarray


def _select(ca: ChainArrays, chosen: list[date], sign_model: str) -> _Selection:
    sign = gex.signs(ca, ca.spot, sign_model)
    on = in_expiries(ca, chosen) & (ca.oi > 0)
    return _Selection(on, sign, np.where(on, sign * ca.oi, 0.0), on & _modelled(ca))


def _greeks_args(ca: ChainArrays, sel: _Selection) -> tuple:
    """(spot, strike, t, iv, r, q, is_call, weight) of the modelled contracts: dealer_flows' arguments."""
    m = sel.m
    return ca.spot, ca.strike[m], ca.t[m], ca.iv[m], ca.r, ca.q, ca.is_call[m], sel.weight[m]


def _charm_to_close(ca: ChainArrays, sel: _Selection, now: datetime) -> tuple[datetime, float, np.ndarray, np.ndarray]:
    """(until, horizon in years, elapsed years, cumulative flow $) of the charm hedge flow from now to the session's
    close (dealer_flows.charm_path, CHARM_STEP steps, at most CHARM_MAX_STEPS)."""
    close = session_close(now, calendar_for(ca.symbol))
    horizon = _years(now, close)
    step = max(CHARM_STEP.total_seconds() / YEAR, horizon / CHARM_MAX_STEPS)
    elapsed, cum = df.charm_path(*_greeks_args(ca, sel), horizon, step)
    return close, horizon, elapsed, cum


def snapshot(ca: ChainArrays, now: datetime, which: str, sign_model: str, prof: gex.Profiles,
             bars: list[dict]) -> dict:
    """One expiry set's logged levels (services/signal_log.py), the same figures as exposure() with walls = sides:
    total net GEX, flip, walls with GEX / strength / status (over `bars`, the session's 1m bars so far), vanna and
    charm totals, the charm flow to the close and the vanna flows of a −5 / +5 vol-point IV change. ``ca``: at_spot."""
    chosen = expiry_set(ca, which, now)
    out = gex.exposure(ca, chosen, 0.0, "sides", sign_model, profiles=prof)
    sel = _select(ca, chosen, sign_model)
    args = _greeks_args(ca, sel)
    s, K, t, iv, r, q, c, w = args
    _, _, _, cum = _charm_to_close(ca, sel, now)
    vf = {x["iv_change_pts"]: x["flow"] for x in df.vanna_flows(*args, shocks=VANNA_LOGGED)}
    wd = _walls_detail(out, ca, sel, prof, bars, now)
    wall = lambda side, key: wd[side][key] if wd[side] else None  # noqa: E731
    return {"total_net_gex": out["total_net_gex"], "flip": out["flip"],
            **{f"{side}_wall{suffix}": wall(side, key) for side in ("call", "put")
               for suffix, key in (("", "strike"), ("_gex", "gex"), ("_strength", "strength"), ("_status", "status"))},
            "strike_step": wd["strike_step"],
            "vanna_total": float(df.vanna_exposure(s, K, t, iv, r, q, w).sum()),
            "charm_per_hour": float(df.charm_exposure(s, K, t, iv, r, q, c, w).sum()),
            "charm_to_close": float(cum[-1]), "vanna_down5": vf[VANNA_LOGGED[0]], "vanna_up5": vf[VANNA_LOGGED[1]]}


def hold_filter(expiries: str) -> str:
    """The logged expiry set whose wall hold rates a request's expiries use: itself when logged, else all."""
    return expiries if expiries in FLIP_SETS else "all"


def exposure(symbol: str, expiries: str = "all", range_: str = "15", spot: float | None = None,
             walls: str = "sides", sign_model: str = "naive") -> dict:
    """Gex (types.ts): GEX by strike, totals, walls and flip plus vanna / charm, hedge flows, the flip band, OI age
    and band, the sign model's shift, wall detail and the next event. ``expiries``: all | near (0DTE + 1DTE) | week |
    30d | one listed expiry (YYYY-MM-DD); ``range_``: 15 | 25 | all; ``spot``: the live underlying price (else the
    chain's); ``walls``: sides | largest; ``sign_model``: gex.SIGN_MODELS."""
    _validate(range_, walls, sign_model, spot)
    now = now_ny()
    ca, priced = _load(symbol, spot, now)
    s = ca.spot
    chosen = expiry_set(ca, expiries, now)
    prof = gex.Profiles.of(ca)
    out = gex.exposure(ca, chosen, RANGES[range_], walls, sign_model, profiles=prof)
    sel = _select(ca, chosen, sign_model)
    args = _greeks_args(ca, sel)
    _, K, t, iv, _, _, c, w = args
    vanna_c = df.vanna_exposure(s, K, t, iv, ca.r, ca.q, w)
    charm_c = df.charm_exposure(s, K, t, iv, ca.r, ca.q, c, w)

    cal = calendar_for(ca.symbol)
    oi_at = oi_estimate.oi_asof(ca.asof, cal)
    new_vol = oi_estimate.volume_is_new(ca.asof, oi_at, cal)
    lo, hi = oi_estimate.band(ca.oi, ca.volume, new_vol)
    inb = in_expiries(ca, chosen) & (hi > 0) & np.isfinite(gex.gamma_now(ca))    # the contracts the GEX rows count
    cb = ca.is_call[inb]
    extra = {**_by_strike(K, net_vanna=vanna_c, net_charm=charm_c),
             **_by_strike(ca.strike[inb], call_oi_low=np.where(cb, lo[inb], 0), call_oi_high=np.where(cb, hi[inb], 0),
                          put_oi_low=np.where(cb, 0, lo[inb]), put_oi_high=np.where(cb, 0, hi[inb]))}
    cols = ("net_vanna", "net_charm", "call_oi_low", "call_oi_high", "put_oi_low", "put_oi_high")
    out["strikes"] = [{**r, **{k: extra.get((k, r["strike"]), 0.0) for k in cols}} for r in out["strikes"]]

    flips = {name: prof.flip(s, _select(ca, expiry_set(ca, name, now), sign_model).weight)[0] for name in FLIP_SETS}
    flips["selected"] = out["flip"]
    lv = _levels(gex.exposure(ca, chosen, None, walls, sign_model, oi=lo, profiles=prof))
    hv = _levels(gex.exposure(ca, chosen, None, walls, sign_model, oi=hi, profiles=prof))
    av = _levels(out)
    nv = av if sign_model == "naive" else _levels(gex.exposure(ca, chosen, None, walls, "naive", profiles=prof))

    band = {"volume_counted": new_vol, "low": lv, "high": hv,
            **{f"{k}_range": _span(lv[k], av[k], hv[k]) for k in ("flip", "call_wall", "put_wall")}}
    latest_oi = oi_estimate.oi_asof(now, cal)

    close, horizon, elapsed, cum = _charm_to_close(ca, sel, now)
    keep = sorted({*range(0, len(elapsed), PATH_EVERY), len(elapsed) - 1})
    detail = _walls_detail(out, ca, sel, prof, session_bars(ca.symbol, now), now)
    hf = hold_filter(expiries)
    for side in ("call", "put"):
        if detail[side]:
            detail[side]["hold_rate"] = signal_score.hold_rate(ca.symbol, detail[side]["strength_bucket"], sign_model, hf)
    return {
        "symbol": ca.symbol, "asof": ca.asof, "evaluated_at": now, "expiries_filter": expiries, "range": range_,
        "expiries": expiry_list(priced, ca), "selected_expiries": chosen, "walls": walls, "sign_model": sign_model, **out,
        "vanna": {"total": float(vanna_c.sum())},
        "charm": {"total_per_hour": float(charm_c.sum())},
        "flows": {
            "charm_to_close": {"flow": float(cum[-1]), "until": close, "hours": horizon * YEAR / 3600,
                               "path": [{"at": now + timedelta(seconds=float(elapsed[i]) * YEAR),
                                         "flow": float(cum[i])} for i in keep]},
            "vanna": df.vanna_flows(*args),
        },
        "flips": flips, "transition_zone": gex.transition_zone(flips.values()),
        "oi_asof": oi_at, "oi_age_hours": (now - oi_at).total_seconds() / 3600,
        "oi_stale": oi_at < latest_oi,
        "oi_warning": oi_estimate.warning(oi_at, latest_oi, {"flip": band["flip_range"],
                                                             "call wall": band["call_wall_range"],
                                                             "put wall": band["put_wall_range"]}),
        "oi_band": band,
        "model_shift": {k: _diff(av[k], nv[k]) for k in ("flip", "call_wall", "put_wall")},
        "flow_coverage": _flow_coverage(ca, sel) if sign_model == "flow" else None,
        "walls_detail": detail,
        "event": _event(ca, priced, now, _alive(ca, now), sel.m, sel.weight),
    }


def _flow_coverage(ca: ChainArrays, sel: _Selection) -> dict:
    """The flow model's reach on the selected open interest: the share whose dealer side is measured (the rest is
    naive), the contracts measured and the window."""
    measured = flow.attributed(ca.flow_buy, ca.flow_sell) & sel.on
    oi = float(ca.oi[sel.on].sum())
    return {"oi_share": float(ca.oi[measured].sum()) / oi if oi > 0 else None, "contracts": int(measured.sum()),
            "window_days": flow.FLOW_WINDOW_DAYS}


def cashout(symbol: str, expiries: str = "all", n: int = 10, spot: float | None = None,
            sign_model: str = "naive") -> dict:
    """GexCashout (types.ts): the contracts traded today ranked by the closing-flow risk score (analytics/cashout.py),
    top ``n``. Profit basis: each contract's price in the session's first logged chain fetched after the open
    (services/signal_log.py), else the previous session's archived close (option_eod), by the IV rule's prices."""
    _validate(sign_model=sign_model, spot=spot)
    if not 1 <= n <= CASHOUT_MAX:
        raise BadRequest(f"n must be 1-{CASHOUT_MAX}")
    now = now_ny()
    ca, _ = _load(symbol, spot, now)
    s = ca.spot
    chosen = expiry_set(ca, expiries, now)
    rows = in_expiries(ca, chosen) & (ca.volume > 0)
    cal = calendar_for(ca.symbol)
    price, _, _ = iv_rule.quote_price(ca.bid, ca.ask, ca.last)
    session = iv_rule.session_start(ca.asof, cal).date()
    by, basis_at = gex_log.basis(session, ca.symbol)
    kind, basis_day = ("session_snapshot", session) if by else ("prev_close", None)
    if not by:
        basis_day = options_repo.prior_eod_date(session, ca.symbol)
        if basis_day is not None:
            eod = options_repo.eod_for_date(basis_day, [ca.symbol])
            p, _, _ = iv_rule.quote_price(eod["bid"], eod["ask"], eod["last"])
            by = dict(zip(eod["osi"].tolist(), p.tolist()))
    basis = np.array([by.get(o, np.nan) for o in ca.osi], dtype=float)
    sign = gex.signs(ca, s, sign_model)
    model = _modelled(ca)
    delta = np.where(model, np.asarray(bs.delta(s, ca.strike, np.where(model, ca.t, 1.0), ca.r, ca.q,
                                                np.where(model, ca.iv, 0.2), ca.is_call), dtype=float), ca.delta)
    vo = co.vol_oi(ca.volume, ca.oi)
    profit = co.customer_profit(sign, price, basis)
    score = co.score(vo, ca.strike, s, profit)
    flow = co.unwind_flow(sign, ca.volume, ca.oi, np.nan_to_num(delta), s)
    itm = np.where(ca.is_call, ca.strike < s, ca.strike > s)
    idx = np.nonzero(rows)[0]
    idx = idx[np.argsort(-score[idx], kind="stable")][:n]
    num = lambda x: float(x) if np.isfinite(x) else None  # noqa: E731
    items = [{"osi": ca.osi[i], "expiry": ca.expiries[ca.exp_idx[i]], "strike": float(ca.strike[i]),
              "right": "C" if ca.is_call[i] else "P", "volume": float(ca.volume[i]), "oi": float(ca.oi[i]),
              "vol_oi": num(vo[i]), "moneyness": float(ca.strike[i] / s - 1), "itm": bool(itm[i]),
              "distance": float(ca.strike[i] - s), "price": num(price[i]), "basis_price": num(basis[i]),
              "profit_pct": num(profit[i]), "dealer_sign": float(sign[i]), "delta": num(delta[i]),
              "unwind_flow": num(flow[i]), "score": float(score[i]),
              "text": co.sentence(float(ca.strike[i]), bool(ca.is_call[i]), float(ca.volume[i]), float(vo[i]),
                                  bool(itm[i]), num(profit[i]), float(sign[i]), float(np.nan_to_num(flow[i])))}
             for i in idx]
    return {"symbol": ca.symbol, "asof": ca.asof, "evaluated_at": now, "spot": s, "expiries_filter": expiries,
            "selected_expiries": chosen, "sign_model": sign_model,
            "basis": {"kind": kind if basis_day else None, "date": basis_day, "at": basis_at}, "items": items}


def clock(symbol: str, expiries: str = "near", spot: float | None = None, sign_model: str = "naive") -> dict:
    """GexClock (types.ts): net GEX on a price × time grid (spot ± 3% in 0.25% steps; from now, or the session's open
    when the session is ahead, to its close in 15-minute steps), each contract's time to expiry shrinking with the
    clock; the flip per time row (on the price axis, null without a crossing there)."""
    _validate(sign_model=sign_model, spot=spot)
    now = now_ny()
    ca, _ = _load(symbol, spot, now)
    s = ca.spot
    chosen = expiry_set(ca, expiries, now)
    close = session_close(now, calendar_for(ca.symbol))
    t0 = max(now, datetime.combine(close.date(), OPEN, NY))
    times = []
    while t0 < close:
        times.append(t0)
        t0 += CLOCK_STEP_TIME
    n = int(round(CLOCK_RANGE / CLOCK_STEP))
    prices = s * (1 + CLOCK_STEP * np.arange(-n, n + 1))
    m = in_expiries(ca, chosen) & (ca.oi > 0) & _modelled(ca) & ~_settled(ca, times[0] if times else now)
    sign = gex.signs(ca, s, sign_model)
    grid = gex.gamma_clock(prices, [_years(now, x) for x in times], ca.strike[m], ca.t[m], ca.iv[m],
                           (sign * ca.oi)[m], ca.r, ca.q) if times else np.zeros((0, len(prices)))
    return {"symbol": ca.symbol, "asof": ca.asof, "evaluated_at": now, "spot": s, "expiries_filter": expiries,
            "selected_expiries": chosen, "sign_model": sign_model, "prices": prices.tolist(), "times": times,
            "until": close, "net_gex": grid.tolist(), "flips": [gex.gamma_flip(s, prices, row) for row in grid]}
