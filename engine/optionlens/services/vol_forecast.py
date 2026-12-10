"""Fitting and caching the volatility forecast (analytics/vol_forecast.py) behind EV (forecast).

Inputs per symbol: its daily bars (the latest INPUT_DAYS sessions), the merged IV30 history (repo/vol_history.py)
and its earnings events (reaction sessions, the bmo / amc / unknown window of analytics.earnings.reaction_window,
are cleaned out of the realized variance). Fits are stored in vol_forecasts (repo/vol_forecasts.py):

* nightly, after the end-of-day job (jobs/vol_forecast.py), for every symbol with a served chain; the run then
  stores the universe's pooled values (medians of the symbols' own VRP ratios and blend weights) that the next fits
  shrink toward (before the first run: analytics.vol_forecast.PRIOR_RATIO / PRIOR_WEIGHT);
* on demand for a symbol opened without one (``forecast_for``).

Screeners read stored fits only (``stored``); a symbol without one is valued with trailing HV30 until the nightly
fit (or opening it) stores one.
"""
from __future__ import annotations

import math
import time
from datetime import date, timedelta
from typing import Iterable, Sequence

import numpy as np

from ..analytics import event_vol, markets, pricing
from ..analytics import vol_forecast as vf
from ..analytics.calendar import now_ny
from ..analytics.earnings import reaction_window
from ..analytics.vol import atm_iv_by_expiry, interp_total_variance
from ..models import EarningsEvent, normalize_symbol
from ..repo import bars as bars_repo
from ..repo import earnings as earn_repo
from ..repo import options as options_repo
from ..repo import vol_forecasts as repo
from ..repo import vol_history as vol_history_repo

INPUT_DAYS = vf.FIT_WINDOW + vf.OOS_SPAN // 2 + vf.HORIZON + 40   # sessions of bars a fit reads
MIN_POOL_N_EFF = 3.0     # a symbol's raw estimate joins the pooled median with at least this many windows
DEFAULT_HORIZONS = (7, 14, 30, 45, 60, 90, 180, 365)


def _event_mask(dates: Sequence[date], events: Iterable[EarningsEvent]) -> np.ndarray:
    pos = {d: i for i, d in enumerate(dates)}
    mask = np.zeros(len(dates), bool)
    for ev in events:
        try:
            cal = markets.calendar_for(ev.symbol)
        except Exception:  # noqa: BLE001 - an unknown market: the US calendar
            cal = markets.calendar_for("SPY")
        a, b = reaction_window(ev.date, ev.timing, cal)
        for d in {a, b}:
            if d in pos:
                mask[pos[d]] = True
    return mask


def _prior() -> vf.Prior:
    p = repo.pooled()
    return vf.Prior(p["ratio"], p["weight"]) if p else vf.Prior()


def _fit(symbol: str, bars: dict, iv: dict | None, events: Iterable[EarningsEvent], prior: vf.Prior) -> vf.Fit:
    dates = bars["date"].astype("datetime64[D]").astype(object).tolist()
    iv30 = np.full(len(dates), np.nan)
    if iv is not None and len(iv["date"]):
        by = dict(zip(iv["date"].astype("datetime64[D]").astype(object).tolist(), iv["iv30"].astype(float)))
        iv30 = np.array([by.get(d, np.nan) for d in dates], dtype=float)
    return vf.fit(dates, bars["open"], bars["high"], bars["low"], bars["close"], iv30=iv30,
                  event=_event_mask(dates, events), prior=prior)


def _row(symbol: str, f: vf.Fit) -> dict:
    fin = lambda xs: [round(float(x), 6) for x in xs]  # noqa: E731
    return {"symbol": symbol, "asof": f.forecast.asof, "method": f.forecast.method, "params": f.forecast.params(),
            "diagnostics": f.diagnostics, "origins": [d.isoformat() for d in f.origins], "loss": fin(f.loss),
            "loss_hv30": fin(f.loss_hv30)}


def _forecast(row: dict) -> vf.VolForecast:
    p = dict(row["params"])
    if isinstance(p.get("asof"), str):
        p["asof"] = date.fromisoformat(p["asof"])
    return vf.VolForecast.from_params(p)


def fit_symbol(symbol: str, prior: vf.Prior | None = None) -> vf.Fit | None:
    """Fit one symbol from stored data and store it; None without bars."""
    sym = normalize_symbol(symbol)
    b = bars_repo.get_bars(sym)
    if not len(b["date"]):
        return None
    b = {k: v[-INPUT_DAYS:] for k, v in b.items()}
    start = b["date"][0].astype("datetime64[D]").astype(object)
    iv = vol_history_repo.iv30_bulk(INPUT_DAYS, [sym]).get(sym)
    events = [e for e in earn_repo.for_symbol(sym) if e.date >= start - timedelta(days=7)]
    f = _fit(sym, b, iv, events, prior or _prior())
    repo.upsert([_row(sym, f)])
    return f


def stored(symbols: Sequence[str] | None = None) -> dict[str, vf.VolForecast]:
    """{symbol: its stored forecast} (no fitting)."""
    return {s: _forecast(r) for s, r in repo.get_many(symbols).items()}


def forecast_for(symbol: str) -> vf.VolForecast | None:
    """The symbol's stored forecast, else fitted now (and stored); None without bars."""
    sym = normalize_symbol(symbol)
    row = repo.get(sym)
    if row is not None:
        return _forecast(row)
    f = fit_symbol(sym)
    return f.forecast if f is not None else None


def fit_universe(symbols: Sequence[str] | None = None) -> dict:
    """Fit every symbol with a served chain (or ``symbols``) in bulk, store the fits, then the pooled values the
    next fits shrink toward. Returns {fitted, methods, seconds, pooled}."""
    t0 = time.perf_counter()
    syms = sorted({normalize_symbol(s) for s in (symbols if symbols is not None else options_repo.served_symbols())})
    if not syms:
        return {"fitted": 0, "methods": {}, "seconds": 0.0, "pooled": None}
    prior = _prior()
    today = now_ny().date()
    start = today - timedelta(days=int(INPUT_DAYS * 1.5))
    bars = bars_repo.bars_since(start, syms)
    ivs = vol_history_repo.iv30_bulk(INPUT_DAYS, syms)
    events: dict[str, list[EarningsEvent]] = {}
    for e in earn_repo.between(start - timedelta(days=7), today, syms):
        events.setdefault(e.symbol, []).append(e)
    rows, methods, ratios, weights = [], {}, [], []
    for s in syms:
        b = bars.get(s)
        if b is None or not len(b["date"]):
            continue
        b = {k: v[-INPUT_DAYS:] for k, v in b.items()}
        f = _fit(s, b, ivs.get(s), events.get(s, []), prior)
        rows.append(_row(s, f))
        methods[f.forecast.method] = methods.get(f.forecast.method, 0) + 1
        d = f.diagnostics
        if d["ratio_raw"] is not None and d["ratio_n_eff"] >= MIN_POOL_N_EFF:
            ratios.append(math.log(d["ratio_raw"]))
        if d["weight_raw"] is not None and d["weight_n_eff"] >= MIN_POOL_N_EFF:
            weights.append(d["weight_raw"])
    repo.upsert(rows)
    pooled = None
    if ratios or weights:
        pooled = {"ratio": math.exp(float(np.median(ratios))) if ratios else prior.ratio,
                  "weight": float(np.median(weights)) if weights else prior.weight,
                  "n_symbols": max(len(ratios), len(weights))}
        repo.set_pooled(**pooled)
    return {"fitted": len(rows), "methods": methods, "seconds": round(time.perf_counter() - t0, 2), "pooled": pooled}


# ----------------------------------------------------------------------------- GET /api/symbol/{sym}/vol-forecast
MAX_HORIZONS, MAX_HORIZON_DAYS = 20, 1095


def term_structure(symbol: str, ca, horizons: Sequence[int] = DEFAULT_HORIZONS) -> dict:
    """VolForecast (types.ts): the forecast's term structure for calendar-day horizons from the chain's as-of (else
    today), its components (HAR, VRP-IV), weights and the fit's diagnostics. ``ca``: the symbol's chain (None
    without one): the ATM IV of each horizon, interpolated in total variance over its expiries, ex-earnings when its
    earnings react inside the horizon (pricing.ex_event_iv; ``vol_with_earnings`` adds the implied move back, as
    EV (forecast + earnings) does: pricing.hv_distribution)."""
    sym = normalize_symbol(symbol)
    fc = ca.vol_forecast if ca is not None and ca.vol_forecast is not None else forecast_for(sym)
    fc = fc or vf.VolForecast.trailing(ca.hv30 if ca is not None else None)
    row = repo.get(sym)
    T = np.array([h / 365.0 for h in horizons], dtype=float)
    iv = np.full(len(T), np.nan)
    ahead, J = np.zeros(len(T), bool), None
    if ca is not None:
        term = [r for r in atm_iv_by_expiry(ca) if r.get("atm_iv") is not None and r.get("t", 0) > 0]
        if term:
            t = np.array([r["t"] for r in term], dtype=float)
            a = np.array([r["atm_iv"] for r in term], dtype=float)
            iv = np.array([np.nan if (v := interp_total_variance(t, a, x)) is None else v for x in T], dtype=float)
        _, est, _ = event_vol.chain_event(ca, ca.asof)
        if est is not None:
            J = est.variance
            ahead = np.array([event_vol.event_ahead_at(est.at, ca.asof, ca.asof_date + timedelta(days=int(h)))
                              for h in horizons], dtype=bool)
    sig, _, fvol = pricing.hv_distribution(fc, T, iv, ahead, J)
    iv_ex = pricing.ex_event_iv(iv, T, ahead, J)
    comp = fc.components(T, iv_ex)
    vol = lambda x: None if x is None or not np.isfinite(x) else float(math.sqrt(x))  # noqa: E731
    num = lambda x: None if x is None or not np.isfinite(x) else float(x)  # noqa: E731
    points = [{"days": int(h), "forecast_vol": num(fvol[i]), "vol_with_earnings": num(sig[i]) if ahead[i] else None,
               "earnings": bool(ahead[i]), "har_vol": vol(comp["har"][i]), "vrp_vol": vol(comp["vrp"][i]),
               "iv": num(iv_ex[i]), "weight_har": num(comp["weight"][i])} for i, h in enumerate(horizons)]
    d = row["diagnostics"] if row else {}
    return {"symbol": sym, "method": fc.method, "asof": fc.asof, "fitted_at": row["fitted_at"] if row else None,
            "hv30": ca.hv30 if ca is not None and ca.hv30 is not None else fc.hv30,
            "weight_har": fc.weight if fc.method == vf.HAR_BLEND else None,
            "vrp_ratio": fc.ratio if fc.method in (vf.HAR_BLEND, vf.VRP_IV) else None,
            "har": {"coef": list(fc.coef), "persistence": d.get("persistence"), "long_run_vol": d.get("long_run_vol")}
            if fc.coef else None,
            "reversion": {"current_vol": vol(fc.v0), "long_run_vol": vol(fc.long_run), "half_life_days": fc.half_life}
            if fc.method == vf.REVERSION else None,
            "points": points, "diagnostics": {k: d.get(k) for k in DIAGNOSTICS} if row else None}


DIAGNOSTICS = ("n", "n_iv", "n_origins", "qlike_oos", "qlike_hv30_oos", "rmse_oos", "rmse_hv30_oos", "qlike_har_oos",
               "qlike_vrp_oos", "qlike_is", "rmse_is", "ratio_raw", "ratio_n_eff", "weight_raw", "weight_n_eff",
               "prior_ratio", "prior_weight")


def parse_horizons(text: str | None) -> tuple[int, ...]:
    """"7,30,60" → (7, 30, 60) (DEFAULT_HORIZONS when empty); ValueError outside 1..MAX_HORIZON_DAYS or too many."""
    if not text:
        return DEFAULT_HORIZONS
    hs = tuple(sorted({int(x) for x in text.split(",") if x.strip()}))
    if not hs or len(hs) > MAX_HORIZONS or hs[0] < 1 or hs[-1] > MAX_HORIZON_DAYS:
        raise ValueError(f"horizons: 1 to {MAX_HORIZONS} calendar-day values in 1..{MAX_HORIZON_DAYS}")
    return hs
