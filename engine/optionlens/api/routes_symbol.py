"""/api/symbol/{sym}/... — per-symbol pages (SPEC §8, §10)."""
from __future__ import annotations

from datetime import date
from typing import Literal, get_args

from fastapi import APIRouter, Depends, Query

from ..analytics.surface import Mode, RowKind
from ..analytics import gex
from ..services import (gex_heatmap, intraday, refresh, signal_log, signal_score, symbol, symbol_company, symbol_earnings,
                        symbol_gex, symbol_options, symbol_vol, volume_profile)
from ..services.errors import BadRequest
from .deps import respond, symbol_param
from .json import ApiJSON

router = APIRouter(prefix="/api/symbol/{sym}", tags=["symbol"])
Sym = Depends(symbol_param)
Range = Literal["1m", "3m", "6m", "1y", "3y", "5y", "10y", "max"]
IntradayRange = Literal["1d", "5d", "1m", "3m"]
BarsRange = Literal["1d", "5d", "1m", "3m", "6m", "1y", "3y", "5y", "10y", "max"]   # daily: 1m..max; intraday: 1d..3m
Interval = Literal["1m", "5m", "15m", "1h"]


@router.post("/refresh")
async def refresh_start(sym: str = Sym, expiry: date | None = None):
    """Start an on-demand refresh round from every connected chain source (docs/INTEGRATION.md §7): of the symbol's
    chain, or with `expiry` of that one listed expiry (fetched and stored for that expiry alone)."""
    return ApiJSON(await refresh.start(sym, expiry))


@router.get("/refresh")
async def refresh_status(sym: str = Sym, expiry: date | None = None):
    return await respond(refresh.status, sym, expiry)


@router.get("/summary")
async def summary(sym: str = Sym):
    return await respond(symbol.summary, sym)


@router.get("/key-stats")
async def key_stats(sym: str = Sym):
    """KeyStats: P/E, EPS, market cap, shares, 52-week range, average volumes, Questrade's sector / industry group /
    sub-group and the dividend yield at the current price, each with its source (docs/INTEGRATION.md §8)."""
    return await respond(symbol.key_stats, sym)


@router.get("/bars")
async def bars(sym: str = Sym, range: BarsRange = "1y", interval: Interval | None = None, extended: bool = True):
    """Daily bars (Bar[]) of `range` (1m..max); with `interval`, intraday bars (IntradayBars) of `range` 1d|5d|1m|3m
    (1d: 1m/5m/15m, 5d: 5m/15m/1h, 1m: 15m/1h, 3m: 1h), every session (default) or regular hours only with
    `extended=false`."""
    if interval is not None:
        return ApiJSON(await intraday.bars(sym, interval, _literal(range, IntradayRange), extended))
    return await respond(symbol.bars, sym, _literal(range, Range))


@router.get("/volume-profile")
async def volume_profile_(sym: str = Sym, range: BarsRange = "1d", extended: bool = True,
                          bins: int = volume_profile.DEFAULT_BINS, start: str | None = None, end: str | None = None):
    """Volume at price (VolumeProfile) over `range` in `bins` (10..200) equal price bins: volume per bin (each bar's
    volume spread evenly over its low-high range), the point of control and the 70% value area. 1d/5d from 1m bars,
    1m from 5m, 3m from 15m (every session by default, regular hours only with `extended=false`; live-built bars
    included); 6m and longer from daily bars
    (`approximate`). `start` / `end` (ISO times; dates for daily ranges; either optional): only the bars of that window
    of the range (the part of a chart in view)."""
    return ApiJSON(await volume_profile.profile(sym, range, extended, bins, start=start, end=end))


def _literal(value: str, allowed) -> str:
    if value not in get_args(allowed):
        raise BadRequest(f"range must be one of {', '.join(get_args(allowed))}")
    return value


@router.get("/price-action")
async def price_action(sym: str = Sym, range: Range = "1y"):
    return await respond(symbol.price_action, sym, range)


@router.get("/chain")
async def chain(sym: str = Sym, expiry: str | None = None):
    return await respond(symbol_options.chain, sym, expiry)


@router.get("/activity")
async def activity(sym: str = Sym, expiry: str | None = None):
    return await respond(symbol_options.activity, sym, expiry)


@router.get("/open-interest")
async def open_interest(sym: str = Sym, expiry: str | None = None):
    return await respond(symbol_options.open_interest, sym, expiry)


SignModel = gex.SignModel


@router.get("/gex")
async def gex(sym: str = Sym, expiries: str = "all", range: Literal["15", "25", "all"] = "15", spot: float | None = None,
              walls: Literal["sides", "largest"] = "sides", sign_model: SignModel = "naive"):
    """Gex: dealer positioning of the stored chain (docs/INTEGRATION.md §5 "Dealer positioning"): gamma exposure by
    strike, call / put walls and the gamma flip, vanna / charm, hedge flows, the flip band, OI age and band, wall status
    and the next scheduled event. `expiries`: all | near (0DTE + 1DTE) | week | 30d | one listed expiry (YYYY-MM-DD);
    `range`: strike rows within spot ±15% / ±25% / all stored strikes (totals, walls and the flip always use every
    strike of the chosen expiries); `spot`: a live underlying price to evaluate at (else the stored chain's spot);
    everything is evaluated at now; `walls`: sides (default: call wall = largest call GEX at/above spot, put wall =
    largest put GEX at/below spot — resistance / support) | largest (the largest of each anywhere); `sign_model`:
    naive | otm_customer | covered_call | flow (who is long / short each contract). A request also marks the symbol for the
    signal logger (services/signal_log.py)."""
    await respond(signal_log.note_use, sym, sign_model)
    return await respond(symbol_gex.exposure, sym, expiries, range, spot, walls, sign_model)


@router.get("/gex/cashout")
async def gex_cashout(sym: str = Sym, expiries: str = "all", n: int = 10, spot: float | None = None,
                      sign_model: SignModel = "naive"):
    """GexCashout: contracts traded today ranked by a 0-100 closing-flow risk score, with the dealer hedge flow if
    customers close them."""
    return await respond(symbol_gex.cashout, sym, expiries, n, spot, sign_model)


@router.get("/gex/clock")
async def gex_clock(sym: str = Sym, expiries: str = "near", spot: float | None = None,
                    sign_model: SignModel = "naive"):
    """GexClock: net GEX on a price (spot ±3%) × time (now → the session's close, 15 min) grid."""
    return await respond(symbol_gex.clock, sym, expiries, spot, sign_model)


@router.get("/gex/heatmap")
async def gex_heatmap_view(sym: str = Sym, day: date | None = None, expiries: str = "near", sign_model: SignModel = "naive",
                       range: Literal["1", "2", "3"] = "2"):
    """GexHeatmap: GEX by strike (rows within the day's price range ±1 / 2 / 3%) every 5 minutes of a regular session so
    far (default the latest), at each time's own price; `day`: one of the answer's `days`."""
    await gex_heatmap.fill_bars(sym, day)
    return await respond(gex_heatmap.heatmap, sym, day, expiries, sign_model, range)


@router.get("/gex/history")
async def gex_history(sym: str = Sym, from_: str | None = Query(None, alias="from"), to: str | None = None,
                      expiries: Literal["near", "week", "all"] = "all", sign_model: SignModel = "naive"):
    """GexHistory: the symbol's logged dealer-positioning snapshots in [from, to] (ISO date or date-time; default the
    last 5 days; at most 366 days) of one expiry set and sign model."""
    return await respond(signal_score.history, sym, from_, to, expiries, sign_model)


@router.get("/contract/{osi}")
async def contract(osi: str, sym: str = Sym):
    return await respond(symbol_options.contract, sym, osi)


@router.get("/volatility")
async def volatility(sym: str = Sym):
    return await respond(symbol_vol.volatility, sym)


@router.get("/vol-forecast")
async def vol_forecast(sym: str = Sym, horizons: str | None = Query(None, description="calendar days, e.g. 7,30,60")):
    """The volatility forecast behind EV (forecast): term structure, components, weights, diagnostics."""
    return await respond(symbol_vol.vol_forecast, sym, horizons)


@router.get("/skew")
async def skew(sym: str = Sym, expiry: str | None = None):
    return await respond(symbol_vol.skew, sym, expiry)


@router.get("/iv-surface")
async def iv_surface(sym: str = Sym, rows: RowKind = "delta", mode: Mode = "iv"):
    """IvSurface: IV per expiry × delta / moneyness / strike from the stored chain, reliable contracts only
    (docs/INTEGRATION.md "IV surface")."""
    return await respond(symbol_vol.iv_surface, sym, rows, mode)


@router.get("/implied-moves")
async def implied_moves(sym: str = Sym):
    return await respond(symbol_options.implied_moves, sym)


@router.get("/vol-seasonality")
async def vol_seasonality(sym: str = Sym):
    return await respond(symbol_vol.vol_seasonality, sym)


@router.get("/earnings")
async def earnings(sym: str = Sym):
    return await respond(symbol_earnings.earnings, sym)


@router.get("/earnings/strategies")
async def earnings_strategies(sym: str = Sym, lookback: int = 12, entry: int = -1, exit: int = 1):
    return await respond(symbol_earnings.strategies, sym, lookback, entry, exit)


@router.get("/earnings/strategies/{strategy}/trades")
async def earnings_strategy_trades(strategy: str, sym: str = Sym, lookback: int = 12, entry: int = -1, exit: int = 1):
    return await respond(symbol_earnings.strategy_trades, sym, strategy, lookback, entry, exit)


@router.get("/dividends")
async def dividends(sym: str = Sym):
    return await respond(symbol.dividends, sym)


@router.get("/seasonality")
async def seasonality(sym: str = Sym):
    return await respond(symbol.seasonality, sym)


@router.get("/events")
async def events(sym: str = Sym):
    return await respond(symbol.events, sym)


@router.get("/straddle")
async def straddle(sym: str = Sym):
    return await respond(symbol_options.straddle, sym)


@router.get("/ideas")
async def ideas(sym: str = Sym):
    return await respond(symbol_options.ideas, sym)


@router.get("/fundamentals")
async def fundamentals(sym: str = Sym, period: Literal["annual", "quarterly"] = "annual"):
    return await respond(symbol_company.fundamentals, sym, period)


@router.get("/peers")
async def peers(sym: str = Sym):
    return await respond(symbol_company.peers, sym)


@router.get("/insiders")
async def insiders(sym: str = Sym):
    return await respond(symbol_company.insiders, sym)


@router.get("/news")
async def news(sym: str = Sym):
    return await respond(symbol_company.news, sym)


@router.get("/profile")
async def profile(sym: str = Sym):
    return await respond(symbol_company.profile, sym)
