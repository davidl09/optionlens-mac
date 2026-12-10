"""Reading the signal log (docs/INTEGRATION.md §5 "Signal log" and "Signal scorecard"): GexHistory, the wall hold rates
of the live GEX payload and SignalScorecard (analytics/signal_stats.py over repo/gex_log.py).

Scorecard signals (one expiry set and sign model; per symbol and pooled over symbols, pooled first):
- wall_hold (per strength bucket): held / (held + broken) of the logged walls' first tests in finished sessions
  (analytics/wall_events.py) against the same test of the control strikes 1-2 strike steps either side of each wall
  (the chance a strike at a similar distance "holds").
- flip_regime (per resolution): mean |return| over the next snapshot step (5 minutes live, one session backfilled)
  when spot was below the logged flip over the same when above (pooled: each return scaled by its symbol's mean); 95%
  interval by a bootstrap over sessions.
- charm_drift (live): sign of the logged charm_to_close flow at CHARM_AT against the drift CHARM_AT → the regular
  close; hit rate against a coin flip; Spearman correlation in the note.
- vanna_iv (per resolution): after the ATM IV moved ≥ IV_EVENT_PTS between two snapshots, the hedge flow the earlier
  snapshot's vanna flow implies for that change (its ±5-point flow scaled to the change) against the sign of the next
  step's return; hit rate against a coin flip.
- vol_forecast (not from the signal log; independent of the expiry set and sign model): each fitted symbol's
  out-of-sample volatility forecast (services/vol_forecast.py) against HV30 as the forecast on the same rolling
  origins: 1 − QLIKE / QLIKE(HV30) (null 0), 95% interval by a bootstrap over 30-day windows.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Iterable

import numpy as np

from ..analytics import gex
from ..analytics import signal_stats as st
from ..analytics.calendar import NY, now_ny
from ..analytics.markets import calendar_for
from ..models import normalize_symbol
from ..repo import gex_log
from ..repo import vol_forecasts as vf_repo
from .errors import BadRequest

FILTERS = ("near", "week", "all")
BUCKETS = ("strong", "moderate", "weak")
HISTORY_DEFAULT = timedelta(days=5)
HISTORY_MAX = timedelta(days=366)
CHARM_AT = time(14, 30)
IV_EVENT_PTS = 1.0
STEP = {"live": ("5m", 5), "backfill": ("1d", 1440)}   # origin -> (resolution, horizon minutes)

_hold_cache: dict[tuple[str, str], tuple[tuple, dict]] = {}


def _validate(expiries: str, sign_model: str) -> None:
    if expiries not in FILTERS:
        raise BadRequest(f"expiries must be one of {', '.join(FILTERS)}")
    if sign_model not in gex.SIGN_MODELS:
        raise BadRequest(f"sign_model must be one of {', '.join(gex.SIGN_MODELS)}")


def _num(x) -> float | None:
    return None if x is None or not np.isfinite(x) else float(x)


# ----------------------------------------------------------------------------- hold rates (live payload)
def _hold_counts(sign_model: str, filter_: str) -> dict[tuple[str, str], tuple[int, int]]:
    """{(symbol, bucket): (held, tested)}, re-read only when another session has been judged."""
    version = gex_log.scored_version()
    hit = _hold_cache.get((sign_model, filter_))
    if hit and hit[0] == version:
        return hit[1]
    counts = {(r["symbol"], r["strength_bucket"]): (int(r["held"]), int(r["n"]))
              for r in gex_log.hold_counts(sign_model, filter_)}
    _hold_cache[(sign_model, filter_)] = (version, counts)
    return counts


def hold_rate(symbol: str, bucket: str | None, sign_model: str, filter_: str) -> dict | None:
    """GexWallDetail.hold_rate (types.ts): the symbol's own walls of the bucket once it has MIN_N tests, else every
    symbol's; rate null below MIN_N."""
    if bucket is None:
        return None
    counts = _hold_counts(sign_model, filter_)
    held, n = counts.get((symbol, bucket), (0, 0))
    scope = "symbol"
    if n < st.MIN_N:
        scope = "pooled"
        held = sum(h for (_, b), (h, _) in counts.items() if b == bucket)
        n = sum(m for (_, b), (_, m) in counts.items() if b == bucket)
    return {"rate": held / n if n >= st.MIN_N else None, "n": n, "min_n": st.MIN_N, "strength_bucket": bucket,
            "scope": scope}


# ----------------------------------------------------------------------------- history
def _when(raw: str | None, end_of_day: bool) -> datetime | None:
    if raw is None or raw == "":
        return None
    try:
        if len(raw) == 10:
            d = date.fromisoformat(raw)
            return datetime.combine(d + timedelta(days=1) if end_of_day else d, time(0), NY)
        t = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise BadRequest(f"{raw!r} is not an ISO date or date-time") from None
    return t if t.tzinfo else t.replace(tzinfo=NY)


def _snapshot(r: dict) -> dict:
    bar = None
    if r["bars"]:
        bar = {k: r[k] for k in ("open", "high", "low", "close")}
    keys = ("spot", "total_net_gex", "flip", "call_wall", "call_wall_gex", "call_wall_strength", "put_wall",
            "put_wall_gex", "put_wall_strength", "call_wall_status", "put_wall_status", "vanna_total",
            "charm_per_hour", "charm_to_close", "vanna_down5", "vanna_up5", "atm_iv", "chain_asof", "oi_age_hours")
    return {"at": r["ts"], "origin": r["origin"], "expiries_filter": r["filter"], "sign_model": r["sign_model"],
            **{k: r[k] for k in keys}, "bar": bar}


def history(symbol: str, from_: str | None = None, to: str | None = None, expiries: str = "all",
            sign_model: str = "naive") -> dict:
    """GexHistory (types.ts): the symbol's logged snapshots of one expiry set and sign model in [from, to] (ISO date
    or date-time; a date's whole New York day; default the last 5 days to now; at most 366 days)."""
    _validate(expiries, sign_model)
    sym = normalize_symbol(symbol)
    end = _when(to, True) or now_ny()
    start = _when(from_, False) or end - HISTORY_DEFAULT
    if start > end:
        raise BadRequest("from must not be after to")
    if end - start > HISTORY_MAX:
        raise BadRequest("at most 366 days per request")
    available = gex_log.has_any(sym)
    rows = gex_log.levels(sym, sign_model, expiries, start, end) if available else []
    return {"available": available, "reason": None if available else "collecting", "symbol": sym,
            "expiries_filter": expiries, "sign_model": sign_model, "from": start.astimezone(timezone.utc),
            "to": end.astimezone(timezone.utc),
            "snapshots": [_snapshot(r) for r in rows]}


# ----------------------------------------------------------------------------- scorecard
def _stat(signal: str, metric: str, symbol: str | None, bucket: str | None, resolution: str, res: dict, note: str,
          horizon: int, avg_move: float | None = None) -> dict:
    v = _num(res["value"]) if res["value"] is not None else None
    ci = res["ci"]
    return {"signal": signal, "metric": metric, "symbol": symbol, "strength_bucket": bucket, "resolution": resolution,
            "value": v, "baseline": res["baseline"], "n": int(res["n"]), "ci": [float(ci[0]), float(ci[1])] if ci else None,
            "verdict": res["verdict"], "note": note, "hit_rate": v if metric in ("hold_rate", "hit_rate") else None,
            "avg_move": avg_move, "horizon_minutes": horizon}


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.0%}"


def _scopes(symbols: Iterable[str]) -> list[str | None]:
    return [None, *sorted(set(symbols))]


def _wall_hold(sign_model: str, filter_: str) -> list[dict]:
    rows = gex_log.wall_outcomes(sign_model, filter_)
    out = []
    for bucket in BUCKETS:
        for sym in _scopes(r["symbol"] for r in rows):
            sel = [r for r in rows if r["strength_bucket"] == bucket and (sym is None or r["symbol"] == sym)]
            walls = [r for r in sel if not r["control"]]
            ctl = [r for r in sel if r["control"]]
            k, n = sum(r["outcome"] == "held" for r in walls), len(walls)
            k0, n0 = sum(r["outcome"] == "held" for r in ctl), len(ctl)
            res = st.proportion_vs_baseline(k, n, k0, n0)
            origins = {r["origin"] for r in walls}
            resolution = "5m" if origins == {"live"} else "1d" if origins == {"backfill"} else "mixed"
            by_res = defaultdict(int)
            for r in walls:
                by_res[r["resolution"]] += 1
            d = res["diff_ci"]
            note = (f"{bucket} walls held {k} of {n} first tests; control strikes 1-2 steps away held {k0} of {n0} "
                    f"({_pct(res['baseline'])})"
                    + (f"; difference {res['value'] - res['baseline']:+.0%} (95% CI {d[0]:+.0%} to {d[1]:+.0%})"
                       if d else "")
                    + (f"; judged on bars: {', '.join(f'{v} at {k_}' for k_, v in sorted(by_res.items()))}"
                       if by_res else ""))
            out.append(_stat("wall_hold", "hold_rate", sym, bucket, resolution, res, note, 0))
    return out


def _steps(c: dict, origin: str) -> np.ndarray:
    """Per row: whether it follows the previous row as one snapshot step of `origin` (same symbol; live: 5 minutes
    later in the same session; backfill: the next trading day's close)."""
    n = len(c["ts"])
    ok = np.zeros(n, dtype=bool)
    if n < 2:
        return ok
    same = (c["symbol"][1:] == c["symbol"][:-1]) & (c["origin"][1:] == origin) & (c["origin"][:-1] == origin)
    if origin == "live":
        gap = (c["ts"][1:] - c["ts"][:-1]) == np.timedelta64(5, "m")
        ok[1:] = same & gap
        return ok
    day = c["ny"].astype("datetime64[D]")
    for i in np.nonzero(same)[0]:
        d0 = day[i].astype(object)
        ok[i + 1] = calendar_for(str(c["symbol"][i])).next_trading_day(d0) == day[i + 1].astype(object)
    return ok


def _scaled(x: np.ndarray, sym: np.ndarray) -> np.ndarray:
    """x over its symbol's mean |x| (pooling symbols of different scales)."""
    out = np.full(len(x), np.nan)
    for s in np.unique(sym):
        m = sym == s
        scale = np.nanmean(np.abs(x[m])) if m.any() else np.nan
        out[m] = x[m] / scale if scale and np.isfinite(scale) else np.nan
    return out


def _flip_regime(c: dict, steps: dict[str, np.ndarray], ret: np.ndarray) -> list[dict]:
    out = []
    for origin, ok in steps.items():
        resolution, horizon = STEP[origin]
        prev_spot, prev_flip = np.roll(c["spot"], 1), np.roll(c["flip"], 1)
        use = ok & np.isfinite(prev_flip) & np.isfinite(ret)
        day = np.roll(c["ny"].astype("datetime64[D]"), 1)
        for sym in _scopes(c["symbol"][use]):
            m = use & (c["symbol"] == sym if sym else True)
            moves = np.abs(ret[m])
            scaled = moves if sym else np.abs(_scaled(ret[m], c["symbol"][m]))
            res = st.vol_ratio(scaled, prev_spot[m] < prev_flip[m], day[m])
            what = "5-minute" if origin == "live" else "next-session"
            note = (f"mean |{what} return| below the logged flip over above it: {res['n_below']} moves below, "
                    f"{res['n_above']} above, {res['clusters']} sessions (1 = no difference; > 1 = larger moves below "
                    f"the flip, as short dealer gamma predicts; 95% CI by a bootstrap over sessions"
                    + ("" if sym else "; each move scaled by its symbol's mean") + ")")
            out.append(_stat("flip_regime", "vol_ratio", sym, None, resolution, res, note, horizon,
                             _num(moves.mean()) if len(moves) else None))
    return out


def _charm(c: dict) -> list[dict]:
    live = c["origin"] == "live"
    ny = c["ny"].astype(object)
    close_spot: dict[tuple[str, date], float] = {}
    at: list[int] = []
    for i in np.nonzero(live)[0]:
        t: datetime = ny[i]
        sym = str(c["symbol"][i])
        if t.time() == calendar_for(sym).close_time(t.date()):
            close_spot[(sym, t.date())] = float(c["spot"][i])
        elif t.time() == CHARM_AT:
            at.append(i)
    pairs = [(i, close_spot[(str(c["symbol"][i]), ny[i].date())]) for i in at
             if (str(c["symbol"][i]), ny[i].date()) in close_spot]
    idx = np.array([i for i, _ in pairs], dtype=int)
    flow = c["charm_to_close"][idx] if len(idx) else np.zeros(0)
    drift = np.array([cs / c["spot"][i] - 1 for i, cs in pairs]) if pairs else np.zeros(0)
    syms = c["symbol"][idx] if len(idx) else np.zeros(0, dtype=object)
    out = []
    for sym in _scopes(syms):
        m = syms == sym if sym else np.ones(len(idx), dtype=bool)
        res = st.hit_rate(flow[m], drift[m])
        rho = st.spearman(flow[m] if sym else _scaled(flow[m], syms[m]), drift[m])
        note = (f"sign of the charm flow to the close logged at {CHARM_AT:%H:%M} ET against the {CHARM_AT:%H:%M} → close "
                f"drift (+ flow = dealers buy = up), {res['n']} sessions; coin flip = 50%; Spearman ρ "
                + ("n/a" if rho is None else f"{rho:+.2f}"))
        out.append(_stat("charm_drift", "hit_rate", sym, None, "5m", res, note, 90,
                         _num(np.abs(drift[m]).mean()) if m.any() else None))
    return out


def _vanna(c: dict, steps: dict[str, np.ndarray], ret: np.ndarray) -> list[dict]:
    out = []
    for origin, ok in steps.items():
        resolution, horizon = STEP[origin]
        div = (c["atm_iv"] - np.roll(c["atm_iv"], 1)) * 100
        up5, dn5 = np.roll(c["vanna_up5"], 1), np.roll(c["vanna_down5"], 1)
        pred = np.where(div > 0, up5, dn5) * np.abs(div) / 5
        nxt_ok, nxt_ret = np.roll(ok, -1), np.roll(ret, -1)
        nxt_ok[-1] = False
        use = ok & nxt_ok & np.isfinite(div) & (np.abs(div) >= IV_EVENT_PTS)
        for sym in _scopes(c["symbol"][use]):
            m = use & (c["symbol"] == sym if sym else True)
            res = st.hit_rate(pred[m], nxt_ret[m])
            what = "5-minute" if origin == "live" else "session"
            note = (f"after an ATM IV move of ≥ {IV_EVENT_PTS:g} vol point between snapshots ({int(m.sum())} cases), "
                    f"the implied vanna hedge flow's sign against the next {what} return; coin flip = 50%")
            out.append(_stat("vanna_iv", "hit_rate", sym, None, resolution, res, note, horizon,
                             _num(np.abs(nxt_ret[m]).mean()) if m.any() else None))
    return out


VOL_HORIZON_MINUTES = 30 * 1440    # the forecast's evaluation horizon: 21 sessions ≈ 30 calendar days


def _vol_forecast() -> list[dict]:
    """vol_forecast: each fitted symbol's out-of-sample volatility forecast against HV30-as-forecast on the same
    rolling origins (stored by services/vol_forecast.py), per symbol and pooled: the QLIKE reduction with a 95%
    interval from a bootstrap over 30-day windows (overlapping 21-session targets are not independent)."""
    rows = vf_repo.get_many(losses=True)
    per = []
    for sym, r in sorted(rows.items()):
        if not r["loss"]:
            continue
        days = [date.fromisoformat(d) for d in r["origins"]]
        per.append((sym, np.asarray(r["loss"], float), np.asarray(r["loss_hv30"], float),
                    np.array([d.toordinal() // 30 for d in days]), r["diagnostics"]))
    if not per:
        return []
    out = []
    pooled = (None, np.concatenate([p[1] for p in per]), np.concatenate([p[2] for p in per]),
              np.concatenate([p[3] for p in per]), None)
    for sym, loss, base, cluster, d in [pooled, *per]:
        res = st.loss_reduction(loss, base, cluster)
        if sym is None:
            note = (f"out-of-sample QLIKE of the volatility forecast over the next 21 sessions (≈ 30 days), "
                    f"{len(per)} symbols: mean {np.nanmean(loss):.3f} vs {np.nanmean(base):.3f} for HV30 as the "
                    f"forecast; value = the reduction (0 = no better than HV30; 95% CI by a bootstrap over 30-day "
                    f"windows)")
        else:
            rm, rb = d.get("rmse_oos"), d.get("rmse_hv30_oos")
            rmse = f"; RMSE {rm * 100:.1f} vs {rb * 100:.1f} vol pts" if rm is not None and rb is not None else ""
            note = (f"{d.get('method')}: out-of-sample QLIKE {np.nanmean(loss):.3f} vs {np.nanmean(base):.3f} for HV30 "
                    f"over {res['n']} rolling origins in {res['clusters']} 30-day windows{rmse}")
        out.append(_stat("vol_forecast", "qlike_reduction", sym, None, "1d", res, note, VOL_HORIZON_MINUTES))
    return out


def scorecard(expiries: str = "all", sign_model: str = "naive") -> dict:
    """SignalScorecard (types.ts; module docstring)."""
    _validate(expiries, sign_model)
    c = gex_log.level_columns(sign_model, expiries)
    n = len(c["ts"]) if c else 0
    base = {"expiries_filter": expiries, "sign_model": sign_model, "min_n": st.MIN_N}
    vol = _vol_forecast()
    if not n:
        return {"available": bool(vol), "reason": None if vol else "collecting", **base, "period": None,
                "snapshots": {"live": 0, "backfill": 0}, "signals": vol}
    for k in ("spot", "flip", "atm_iv", "vanna_up5", "vanna_down5", "charm_to_close"):
        c[k] = np.asarray(c[k], dtype=float)
    days = c["ny"].astype("datetime64[D]")
    ret = np.full(n, np.nan)
    ret[1:] = np.log(c["spot"][1:] / c["spot"][:-1])
    steps = {o: _steps(c, o) for o in ("live", "backfill") if (c["origin"] == o).any()}
    signals = [*_wall_hold(sign_model, expiries), *_flip_regime(c, steps, ret), *_charm(c), *_vanna(c, steps, ret), *vol]
    return {"available": True, "reason": None, **base,
            "period": {"from": days.min().astype(object), "to": days.max().astype(object)},
            "snapshots": {o: int((c["origin"] == o).sum()) for o in ("live", "backfill")}, "signals": signals}
