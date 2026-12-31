"""The MCP tool catalog (docs/INTEGRATION.md §10): one tool per engine operation an AI agent may use, generated from
the engine's OpenAPI schema plus a thin curated layer (names, descriptions with units, write annotations). Pure: no
I/O and no MCP SDK, so the engine's auth can use it to decide what the MCP key may call.

Policy:
- every GET under /api is a read-only tool, unless EXCLUDED (a new GET endpoint becomes a tool by itself, named
  from its path; CURATED gives it a better name and description);
- any other method is a tool only when CURATED (each write is a decision: annotations and description);
- every operation is a tool or EXCLUDED with its reason (tests/mcp enforce it, so nothing drifts silently);
- a tool with a `gate` is listed and callable only while the user allowed that gate (GATES; the engine's auth refuses
  it otherwise, the MCP server hides it): the portfolio tools need "Allow agents to see my portfolio".
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping
from urllib.parse import quote

PAGE_DEFAULT = 100
PAGE_MAX = 1000

# ----------------------------------------------------------------------------- what agents never reach
EXCLUDED_PREFIXES: dict[str, str] = {
    "/api/ingest/": "IBKR bridge ingest and its work lists (internal to the app)",
}
EXCLUDED: dict[str, str] = {
    "GET /api/health": "liveness probe of the app (open, no data); `system_status` has the engine's state",
    "POST /api/symbol/{sym}/refresh": "an on-demand refresh round is orchestrated with the app's IBKR bridge "
                                      "(renderer and main process); agents read `symbol_refresh_status`",
    "POST /api/sources/questrade/token": "Questrade token (a secret)",
    "DELETE /api/sources/questrade/token": "Questrade token (a secret)",
    "POST /api/live/subscribe": "the renderer's live channel",
    "GET /api/live/stream": "the renderer's live channel (Server-Sent Events)",
    "PUT /api/live/mode": "live mode switching (streaming freezes the user's other Questrade platforms)",
    "GET /api/mcp": "AI-agent access administration (the app's Settings only)",
    "PUT /api/mcp": "AI-agent access administration (the app's Settings only)",
    "POST /api/mcp/regenerate": "AI-agent access administration (the app's Settings only)",
    "PUT /api/view": "the renderer reports its current view (agents read it with `get_current_view`)",
    "GET /api/portfolio/settings": "the user's \"Show my positions\" switches (the app's Settings only)",
    "PUT /api/portfolio/settings": "the user's \"Show my positions\" switches (the app's Settings only)",
}
# Gates: tools the user must allow on their own (Settings → AI agents), besides agent access itself.
PORTFOLIO = "portfolio"
GATES: dict[str, str] = {
    PORTFOLIO: "The user has not allowed AI agents to see the portfolio. They can turn it on in the OptionLens app: "
               "Settings → AI agents (MCP) → \"Allow agents to see my portfolio\".",
}
# Not engine endpoints at all (the app's main process, over IPC): data import, quitting / restarting the engine,
# updates, the IBKR bridge's connection settings. No MCP tool can reach them.

# ----------------------------------------------------------------------------- the curated layer
U_PRICE = "Prices in USD per share (option prices too: ×100 for one contract)."
U_FRAC = "Percentages, changes and IV are fractions (0.25 = 25%)."
U_GREEKS = ("Greeks per share: delta and gamma per $1 of the underlying, theta $/calendar day, vega $ per 1 vol "
            "point.")
U_PROV = ("Provenance on rows: source, delayed, after_hours; iv_source/greeks_source 'computed*' = engine-computed. "
          "null = unknown (never 0). See describe_units.")
U_TABLE = ("ReportResult: columns[] (key, label, fmt: pct/vol = fractions, money = $/share, bigmoney = $, zscore = "
           "standard deviations, e.g. ivhv_z = today's IV30/HV20 vs its 1-year mean) and rows[]; notes explain coverage "
           "and proxies.")
PAGING = "Long arrays are paginated (limit/offset; offset < 0 counts from the end); `_page` says what was cut."


@dataclass(frozen=True)
class Curated:
    name: str
    description: str
    read_only: bool = True
    destructive: bool = False
    idempotent: bool = True
    # An extra object argument whose entries are sent as query parameters (a report's own params).
    params_object: str | None = None
    # Arguments the MCP server handles itself (never sent to the engine), as JSON-schema properties.
    local_args: Mapping[str, dict] = field(default_factory=dict)
    # A shaping step of the MCP server (shaping.py) applied to the answer: "report_list" | "current_view".
    post: str | None = None
    # A permission of its own the user must grant (GATES), else the tool is hidden and refused.
    gate: str | None = None


def _w(name: str, description: str, *, destructive: bool = False, idempotent: bool = True) -> Curated:
    return Curated(name, description, read_only=False, destructive=destructive, idempotent=idempotent)


CURATED: dict[str, Curated] = {
    # ---- system
    "GET /api/status": Curated("system_status", "Engine and data-collection status: market open, universe size, "
                               "last sweep / end-of-day dates, history depth, jobs, data sources (IBKR bridge, "
                               "Questrade) with their health."),
    "GET /api/search": Curated("symbol_search", "Find symbols by ticker or company name (q)."),
    "GET /api/sources/questrade": Curated("source_questrade_status", "Questrade connection state (never the token): "
                                          "state, real-time vs delayed, calls this hour, last sweep, top failures."),
    "GET /api/live/status": Curated("live_status", "Live-quote status: state (live/delayed/stale/market_closed/...), "
                                    "source, session (regular/extended/overnight/closed), mode (stream/poll), what is kept live (symbols / contracts on "
                                    "screen, background: followed symbols kept live off screen)."),
    "GET /api/live/mode": Curated("live_mode", "Questrade live mode setting: {mode: stream|poll, default, saved}."),
    "GET /api/live/quotes": Curated("live_quotes", "Snapshot of the latest live values in memory (what is on the "
                                    "user's screen, plus up to 40 followed symbols' quotes, is kept live): quotes {SYM: price, change, change_pct, bid, ask, "
                                    "volume, ts, source, delayed, vwap (the regular-session VWAP), vwap_extended (the "
                                    "trade date's over every session so far): both computed by OptionLens from the "
                                    "1-minute bars, null without them} and options {OSI: bid, ask, mid, last, iv, greeks}. "
                                    f"{U_PRICE} {U_FRAC} Missing keys are not live: use symbol_summary / symbol_chain."),
    # ---- the current view (screen context)
    "GET /api/view": Curated("get_current_view", "What the user is looking at in OptionLens right now: the view "
                             "(route, symbol, tab, report id and effective params, table sort/filters/hidden columns, "
                             "visible row range) AND the data the page shows, fetched again with the same requests. "
                             "Table rows get the user's filters and sort; by default only the visible rows (at most "
                             f"{PAGE_DEFAULT}) and visible columns are returned. {PAGING}", post="current_view"),
    # ---- symbol pages
    "GET /api/symbol/{sym}/refresh": Curated("symbol_refresh_status", "State of the latest on-demand chain refresh "
                                             "round of a symbol, or with expiry=YYYY-MM-DD of that one expiry (per "
                                             "source: pending/ok/no_options/unavailable/failed)."),
    "GET /api/symbol/{sym}/summary": Curated("symbol_summary", "One symbol at a glance: name, kind, sector, quote, "
                                             "52w/3y range, beta, quote.vwap (the session VWAP computed from the 1-minute bars: "
                                             "typical price × volume over the regular session, the last regular "
                                             "session outside it; null without those bars), IV30 with IV rank/percentile, HV20, IV/HV with its "
                                             "1-year z-score (iv_hv_z: z = (IV30/HV20 − 1y mean) / std in σ, null with "
                                             "a reason below 60 days of IV history), option volume, "
                                             f"next earnings / dividend, optionable (true/false/null=unknown). {U_PRICE} "
                                             f"{U_FRAC} {U_PROV}"),
    "GET /api/symbol/{sym}/key-stats": Curated("symbol_key_stats", "Fundamental key stats at the current price: P/E "
                                               "(price / EPS), EPS, market cap (price × shares), shares outstanding, "
                                               "52-week high/low, 20-day and 3-month average volume, sector / industry "
                                               "group / sub-group, dividend yield (fraction); `sources` names each "
                                               "figure's source (questrade, nasdaq, tmx, ibkr-adjusted, computed), `asof` the "
                                               f"snapshot date. {U_PRICE}"),
    "GET /api/symbol/{sym}/bars": Curated("symbol_bars", "Daily OHLCV bars (oldest first) with SMA20/50/200; with "
                                          "interval=1m|5m|15m|1h and range=1d|5d|1m|3m, intraday bars instead (ts = bar "
                                          "start; every session by default (extended=true), regular hours only with "
                                          "extended=false; `session` = each bar's session: overnight/pre/regular/post; "
                                          "`missing` = spans not stored; "
                                          "`vwap` = the trade date's VWAP after each bar (with extended=true every bar "
                                          "from its first session on: the overnight session from 21:00 ET the evening "
                                          "before with US 23/5 trading, else the pre-market; with extended=false "
                                          "regular-hours bars only; Σ typical price × volume / Σ volume, computed by "
                                          "OptionLens), `has_overnight`, `vwap_source` 'computed' (null without a "
                                          "VWAP)). "
                                          f"{U_PRICE} {PAGING}"),
    "GET /api/symbol/{sym}/volume-profile": Curated("symbol_volume_profile", "Volume at price over a chart range "
                                                    "(range=1d|5d|1m|3m|6m|1y|3y|5y|10y|max, default 1d; bins=10..200, "
                                                    "default 60; every session by default (extended=true: "
                                                    "pre-market, after-hours, overnight included), regular hours only "
                                                    "with extended=false): `poc` "
                                                    "(point of control: price with the most volume), "
                                                    "`value_area_low`/`value_area_high` (the band around the POC "
                                                    "holding 70% of the volume) — support/resistance levels — and "
                                                    "bins[] {low, high, volume, up_volume, down_volume} (each bar's "
                                                    "volume spread evenly over its low-high; up/down = bar closed "
                                                    "at/above vs below its open, a buy/sell proxy). Built from 1m bars "
                                                    "(1d, 5d), 5m (1m), 15m (3m), live-built bars included; daily bars "
                                                    "from 6m on, `approximate` true. start/end (ISO times, dates for "
                                                    "daily ranges; optional): only the bars of that window of the "
                                                    "range. `missing` = intraday spans not "
                                                    f"stored. {U_PRICE}"),
    "GET /api/symbol/{sym}/price-action": Curated("symbol_price_action", f"Daily moves (newest first), gap and "
                                                  f"intraday vs overnight statistics. {U_PRICE} {U_FRAC}"),
    "GET /api/symbol/{sym}/chain": Curated("symbol_chain", "Option chain of one expiry (default: nearest): underlying "
                                           "quote, expiries[] (every expiry the sources list: dte, is_monthly, stored = "
                                           "whether a chain of it is stored, fetched_at; atm_iv, straddle, volumes, OI "
                                           "of stored ones, null otherwise), strikes, calls[] and puts[] by strike "
                                           "(bid/ask/mid/last, volume, oi, iv, greeks). An expiry with stored=false "
                                           "answers 404 code expiry_not_stored: it is fetched only when the user picks "
                                           f"it in the app. {U_PRICE} "
                                           f"{U_FRAC} {U_GREEKS} {U_PROV} {PAGING}"),
    "GET /api/symbol/{sym}/activity": Curated("symbol_activity", "Option volume / OI activity: by expiry, by strike "
                                              "(one expiry, or expiry=all), top contracts by volume, totals (premium "
                                              f"in $), moneyness split, daily history. {U_FRAC}"),
    "GET /api/symbol/{sym}/open-interest": Curated("symbol_open_interest", "Open interest by strike, max pain per "
                                                   "expiry, biggest OI increases / decreases since the prior session."),
    "GET /api/symbol/{sym}/gex": Curated(
        "symbol_gamma_exposure", "Estimated dealer positioning of the stored chain, evaluated now (evaluated_at; each "
        "contract's time to its 16:00 ET expiry close from then) at the chain's spot or `spot`. GEX in $ per 1% move "
        "of the underlying (the symbol's currency): gamma × OI × 100 × spot² × 0.01 × dealer sign (+1 dealers long the "
        "contract, −1 short, 0 unattributed; net GEX > 0 = dealers long gamma). sign_model naive (default; an "
        "ASSUMPTION, not measured: customers net buy every put and sell every call, so dealers are long all call "
        "OI and short all put OI at every strike and expiry; model_shift shows how far another model moves the "
        "levels) | otm_customer (dealers short OTM, long ITM) | covered_call "
        "(dealers long calls at/above spot, short puts, ITM calls unattributed) | flow (measured: dealers opposite each "
        "contract's customer buys/sells of the last 14 days, sorted from successive chain snapshots, where one-sided; "
        "else naive; flow_coverage = the share of OI measured). For an intraday regime use expiries=near or week, naive as "
        "the baseline and flow as a cross-check (disagreement = no call); read `regime`, not spot_above_flip (flow can "
        "cross zero several times); otm_customer normally has no flip. SPX / NDX / RUT count AM- and PM-settled "
        "contracts, AM until they settle at the expiry day's open. contracts = contracts counted; contracts_without_gamma = contracts "
        "with OI but no source gamma and no IV to compute one (no usable quote: missing data, never a moneyness "
        "cut), left out; without_gamma {oi_share of the selected OI, itm, otm, within_5pct of spot, nearest_pct}. "
        "strikes[] (call_gex, put_gex, "
        "net_gex, call_oi, put_oi, net_vanna = dealer $-delta change per 1 vol-point IV DROP, net_charm = dealer "
        "$-delta change per calendar hour, call/put_oi_low/high = OI ∓ today's volume) within spot ±range (15|25|all "
        "%); totals, call_wall / put_wall (walls=sides, default: largest call GEX strike at/above spot = resistance, "
        "largest put GEX strike at/below = support; walls=largest: anywhere), flip = spot where total net GEX "
        "recomputed with Black-Scholes gamma crosses zero (±20%; null + flip_reason), regime long_gamma (moves "
        "dampened) / short_gamma (amplified). flips {near, week, all, selected} + transition_zone [min, max]. flows "
        "($, + = dealers BUY the underlying): charm_to_close (spot/IV held, to the session close, path ~every 15 "
        "min), vanna[] per IV change in vol points (negative = drop). oi_asof / oi_age_hours (OI is the previous "
        "close's: OCC publishes it once a day before the open, no source has intraday OI), oi_stale (the stored "
        "chain's OI is older than the latest published: levels move at the next fetch), oi_warning (one sentence, "
        "null when the OI is current and today's volume moves no level), oi_band (levels with OI at its low / high intraday estimate), model_shift (active − naive), "
        "walls_detail (distance, strength = |wall GEX| / Σ|GEX|, status approaching|testing|held|broken|away from "
        "today's 1-minute bars, zone text; hold_rate null until collected), event (next FOMC/CPI for index/ETF, "
        "earnings for stocks: implied_move ± fraction, iv_drop per expiry in vol points, vanna_flow $). "
        f"expiries=all|near (0-1 DTE)|week|30d|YYYY-MM-DD. Only stored expiries / strikes. {U_FRAC}"),
    "GET /api/symbol/{sym}/gex/cashout": Curated(
        "symbol_gamma_cashout", "Customer cash-out tracker: contracts traded today ranked by a 0-100 closing-flow risk "
        "score (40% volume/OI capped at 5×, 30% nearness to spot exp(−|K/S−1|/2%), 30% customers' profit since the "
        "previous close capped at 100%), with unwind_flow = $ dealer hedge flow (+ = buy) if customers close "
        f"min(volume, OI) and a one-line text. n (1-50), expiries, sign_model, spot as symbol_gamma_exposure. {U_FRAC}"),
    "GET /api/symbol/{sym}/gex/clock": Curated(
        "symbol_gamma_clock", "Gamma clock: net_gex[time][price] in $ per 1% move on prices spot ±3% (0.25% steps) × "
        "times from now to the session's close (15 min), contracts' time to expiry shrinking with the clock; flips[] "
        "per time. expiries (default near), sign_model, spot as symbol_gamma_exposure."),
    "GET /api/symbol/{sym}/gex/heatmap": Curated(
        "symbol_gamma_heatmap", "Gamma heatmap: net_gex[time][strike] in $ per 1% move for one regular session so far, "
        "every 5 minutes, each time at its own price (columns[].at = the slot's end, spot = the underlying symbol's own "
        "price). day (default the latest; days = the choices), expiries (default near), sign_model as "
        "symbol_gamma_exposure, range 1|2|3 = strikes within the day's price range ±%. OI is published once a day: a "
        "change during the day comes from price, time and IV, NOT from new positions. columns[].source: logged (that "
        "moment's chain) | rebuilt (approximate: the day's chain with IVs held for the day; for 0-1 DTE the walls and "
        "the sign of the total can be wrong) | null (no price or chain: empty); chain_asof = the chain used; oi_stale = "
        "its OI is older than the latest published. total_naive / total_flow: opposite signs = no regime call "
        "(total_flow null: no measured flow)."),
    "GET /api/symbol/{sym}/gex/history": Curated(
        "symbol_gamma_history", "Logged dealer-positioning snapshots of the symbol in [from, to] (ISO date or date-time; "
        "default the last 5 days; at most 366): every 5 minutes in the regular session (origin live) and one per "
        "session close rebuilt from the end-of-day archive (origin backfill, daily resolution): spot, total net GEX, "
        "flip, call / put wall (strike, GEX, strength, status), vanna / charm totals, charm flow to the close, vanna "
        "flows for a −5 / +5 vol-point IV change, ATM IV, OI age, the 5-minute bar. expiries near | week | all, "
        "sign_model as symbol_gamma_exposure. available false with reason 'collecting' until anything is logged."),
    "GET /api/signals/scorecard": Curated(
        "market_signals_scorecard", "Each logged dealer-positioning signal judged against chance, per symbol and pooled: "
        "wall_hold (hold rate of first wall tests by strength bucket vs control strikes 1-2 steps away), flip_regime "
        "(mean |return| below / above the logged flip, session bootstrap CI), charm_drift (sign of the 14:30 charm "
        "flow vs the 14:30→close drift), vanna_iv (vanna flow implied by an ATM IV move vs the next return), "
        "vol_forecast (the fitted volatility forecast's out-of-sample QLIKE reduction vs HV30 as the forecast, "
        "per symbol and pooled; value 0 = no better than HV30). Each: "
        "value, baseline, n, 95% ci, verdict useful | weak | no edge | insufficient data (n < min_n), note. "
        "expiries near | week | all, sign_model."),
    "GET /api/market/events": Curated(
        "market_macro_events", "US macro calendar: FOMC statements (14:00 ET) and CPI releases (08:30 ET) on days in "
        "[from, to] (YYYY-MM-DD; default today → +90 days); confirmed = re-read from the official schedule at build "
        "time; coverage = the last day each series is known through."),
    "GET /api/symbol/{sym}/contract/{osi}": Curated("symbol_contract", "One option contract: latest quote and its "
                                                    f"daily history (bid/ask/mid, iv, volume, oi, delta, underlying). "
                                                    f"{U_PRICE} {U_FRAC}"),
    "GET /api/symbol/{sym}/volatility": Curated("symbol_volatility", "Volatility: IV30 with rank/percentile, 52w IV "
                                                "range, constant-maturity IVs (30-360d), term structure (today, 1w, 1m "
                                                "ago), HV windows, Parkinson, IV/HV history, IV/HV ratio and its 1-year "
                                                f"z-score (iv_hv_z). {U_FRAC} {PAGING}"),
    "GET /api/symbol/{sym}/skew": Curated("symbol_skew", f"IV skew of one expiry by strike and by delta, skew history. "
                                          f"{U_FRAC}"),
    "GET /api/symbol/{sym}/iv-surface": Curated(
        "symbol_iv_surface", "IV surface of the stored chain: expiries[] (columns, 1-366 DTE: dte, atm_iv, "
        "earnings_expiry = first expiry after the next earnings reaction) × rows[] (rows=delta: signed OTM-side delta, "
        "puts < 0, ATM = 0.5; moneyness: K/S - 1 from -0.20 to 0.20; strike: listed strikes near spot); "
        "cells[row][column]: iv, value (mode=iv: IV; vs_atm: IV - the expiry's ATM IV; chg_1d: IV - the same cell on "
        "the previous stored EOD chain, `prior_date`), the nearest contract (osi, strike, right, bid, ask, oi), "
        "reliable + reason (no bid, spread > thresholds.max_spread_of_mid of mid, OI < thresholds.min_oi, no / "
        f"the feed's IV where the expiry has IVs solved from prices, not bracketed). IVs follow the IV rule (solved from "
        f"each quote's price). Only reliable contracts are interpolated. {U_PRICE} {U_FRAC}"),
    "GET /api/symbol/{sym}/implied-moves": Curated("symbol_implied_moves", "Implied move per expiry from the ATM "
                                                   f"straddle and from IV, with the price range. {U_PRICE} {U_FRAC}"),
    "GET /api/symbol/{sym}/vol-seasonality": Curated("symbol_vol_seasonality", f"Average IV30 / HV20 by calendar month. "
                                                     f"{U_FRAC}"),
    "GET /api/symbol/{sym}/earnings": Curated("symbol_earnings", "Earnings: next date with implied vs historical move, "
                                              "past events (timing, EPS, surprise, gap / move, drift, source) and "
                                              "stats. Sources: Nasdaq (US listings); TMX Money, else Yahoo Finance "
                                              "(Canadian listings, unofficial endpoints); unavailable / next_missing "
                                              f"say why dates are missing. {U_FRAC}"),
    "GET /api/symbol/{sym}/earnings/strategies": Curated("symbol_earnings_strategies", "Backtest of option strategies "
                                                         "around past earnings (lookback events, entry/exit days "
                                                         "relative to the event): win rate, returns, real vs model-"
                                                         f"priced trades. {U_FRAC}"),
    "GET /api/symbol/{sym}/earnings/strategies/{strategy}/trades": Curated(
        "symbol_earnings_strategy_trades", f"The individual trades of one earnings strategy backtest. {U_FRAC}"),
    "GET /api/symbol/{sym}/dividends": Curated("symbol_dividends", "Dividends: annual rate, yield, frequency, growth, "
                                               "next ex-date, history (each row's `source`: nasdaq (US listings), tmx "
                                               "= TMX Money (Canadian listings: CAD payments, in today's shares), "
                                               "ibkr-adjusted = derived from IBKR's dividend-adjusted closes, "
                                               "questrade = its current dividend; `discrepancy` = the sources differ "
                                               "by > $0.01; `unavailable` = why a history is missing) and "
                                               f"dividend-capture results. {U_FRAC}"),
    "GET /api/symbol/{sym}/vol-forecast": Curated(
        "symbol_vol_forecast", "The volatility forecast behind EV (forecast), per calendar-day horizon (horizons = "
        "comma list, default 7..365): forecast_vol (expected average vol to the horizon, ex-earnings; "
        "vol_with_earnings adds the market-implied earnings move when they react inside it), its parts har_vol "
        "(HAR-RV on daily range-based realized variance) and vrp_vol (the horizon's ATM IV over the symbol's "
        "IV / realized ratio) with weight_har, the IV and HV30. method har_blend | vrp_iv | reversion (little "
        "history) | hv30 (no fit). diagnostics: out-of-sample QLIKE / RMSE (vol) of the forecast vs HV30 as the "
        f"forecast on rolling 21-session origins. {U_FRAC}"),
    "GET /api/symbol/{sym}/seasonality": Curated("symbol_seasonality", f"Monthly / weekday return seasonality. {U_FRAC}"),
    "GET /api/symbol/{sym}/events": Curated("symbol_events", "Upcoming and past events: earnings, ex-dividend dates, "
                                            "option expiries."),
    "GET /api/symbol/{sym}/straddle": Curated("symbol_straddle", "ATM straddle per expiry (price, % of spot, break-"
                                              f"evens) and a rolling 30-DTE straddle backtest. {U_PRICE} {U_FRAC}"),
    "GET /api/symbol/{sym}/ideas": Curated("symbol_ideas", "Screened trade ideas (verticals, condors, straddles, "
                                           "calendars...) ranked by edge (ev_hv / max loss) and by win rate: cost / "
                                           "max profit / max loss / ev_hv in $ per position, probability of profit "
                                           "(fraction). Priced exactly as calc_strategy (earnings IV crush included). "
                                           "ev_hv = EV (forecast): the expected P/L under the symbol's volatility "
                                           "forecast (see symbol_vol_forecast), ev_hv_basis the method (+earnings when "
                                           "the earnings react before expiry), ev_vol_basis {method, earnings, "
                                           "forecast_vol, horizon days, iv, hv30} (vols as fractions); vol_flag = 'edge "
                                           "relies on realized vol above implied' for a long-vol edge on a forecast "
                                           "≥ 1.25 × implied."),
    "GET /api/symbol/{sym}/fundamentals": Curated("symbol_fundamentals", "Key stats and income / balance / cash-flow / "
                                                  "ratio tables (annual or quarterly), values as reported (text). US "
                                                  "listings only: for Canadian ones `unavailable` says so."),
    "GET /api/symbol/{sym}/peers": Curated("symbol_peers", f"Peers comparison table. {U_TABLE}"),
    "GET /api/symbol/{sym}/insiders": Curated(
        "symbol_insiders", "Insider trading summary (3 and 12 months) and trades. source nasdaq (US listings): "
        "unsigned shares, transaction Buy / Sell / Automatic Sell. source tmx (Canadian listings): SEDI insider "
        "reports of the last 12 months (latest 200, without the issuer's buybacks), shares signed (negative = "
        "disposed), transaction = report type and security."),
    "GET /api/symbol/{sym}/news": Curated(
        "symbol_news", "Recent news headlines with links (US listings: Nasdaq; Canadian listings: TMX Money press "
        "releases, published as an ISO datetime, no summary)."),
    "GET /api/symbol/{sym}/profile": Curated(
        "symbol_profile", "Company profile: description, sector, industry, exchange, website, peers (US listings: "
        "Nasdaq; Canadian listings and funds: TMX Money)."),
    # ---- calculator and backtests (read-only POSTs: they compute, nothing is stored)
    "POST /api/calc/strategy": Curated("calc_strategy", "Price an option / stock position on the stored chain: legs "
                                       "(kind option|stock, right C|P, strike, expiry, qty: + long / - short, "
                                       "options in contracts of 100, stock in shares; price optional (default the "
                                       "stored mid), price_at = when a given price was quoted (a delayed quote), iv "
                                       "optional (pins it; default the IV rule: solved from the leg's price at the "
                                       "underlying price of that price's time, per leg iv_from user|price|source and "
                                       "iv_spot; a price that gives none: 422 code no_iv with leg and reason)). "
                                       "Returns cost ($, + debit / - credit), P&L curves at expiry / eval date / today "
                                       "($ per position), breakevens, max profit / loss (null = unlimited), pop, "
                                       "ev_iv / ev_hv ($; ev_hv = EV (forecast): under the symbol's volatility "
                                       "forecast to the first expiry (symbol_vol_forecast), plus the market-implied "
                                       "earnings move when the earnings react before it; ev_hv_basis = the method "
                                       "har_blend|vrp_iv|reversion|hv30, + '+earnings'; ev_vol_basis {method, "
                                       "earnings, forecast_vol, horizon, iv, hv30}; null with ev_hv_reason when no "
                                       "move can be estimated), position greeks ($ per 1 move/day/vol point), vega_by_expiry and "
                                       "per-leg greeks. Earnings inside the position: the event variance is estimated "
                                       "from the ATM term structure and legs are valued through the IV crush (each "
                                       "leg's IV drops to its ex-earnings base after the reaction session); event = "
                                       "{reaction_date, implied_move_pct, base_iv, method, applied, reason}, per leg "
                                       "iv_eval / iv_expiry = the IV used. earnings_crush=false keeps every leg at its "
                                       "own IV.", idempotent=True),
    "GET /api/strategy-templates": Curated("calc_strategy_templates", "Predefined strategy templates (legs relative "
                                           "to ATM) for calc_strategy."),
    "POST /api/backtest/stock": Curated("backtest_stock", "Backtest a stock entry/exit rule on daily bars: trades, "
                                        f"summary (win rate, returns, CAGR, Sharpe, drawdown), equity curve. {U_FRAC} "
                                        f"{PAGING}"),
    "POST /api/backtest/options": Curated("backtest_options", "Backtest a rolling options strategy on stored / "
                                          "model-priced chains: trades (real vs model-priced), summary, equity. "
                                          f"{U_FRAC} {PAGING}"),
    # ---- reports
    "GET /api/reports": Curated("report_list", "The report catalog (screeners, rankings, calendars). Without "
                                "report_id: compact list (id, title, category, description, param keys). With "
                                "report_id: its full definition — typed params (type, default, min/max, options) and "
                                "columns (fmt gives units).",
                                local_args={
                                    "category": {"type": "string", "description": "Only this category",
                                                 "enum": ["Options", "Strategies", "Earnings", "Volatility", "Stocks",
                                                          "Dividends"]},
                                    "report_id": {"type": "string", "description": "Full definition of this report"}},
                                post="report_list"),
    "GET /api/reports/{report_id}": Curated("report_run", "Run a report with typed params (keys and types: report_list "
                                            "with report_id; missing params use their defaults). Symbols params take "
                                            f"a comma-separated string or an array. {U_TABLE} {PAGING} `columns` picks "
                                            "a subset of row keys.", params_object="params"),
    "GET /api/compare/straddle": Curated("compare_straddle", "Compare ATM straddles (~dte days) across symbols. "
                                         f"{U_TABLE}"),
    "GET /api/compare/volatility": Curated("compare_volatility", f"Compare IV / HV across symbols. {U_FRAC}"),
    "GET /api/market/overview": Curated("market_overview", "Dashboard: index cards, VIX term structure and history, "
                                        "sectors, gainers / losers, unusual options, IV movers, earnings today / "
                                        f"tomorrow, first watchlist. {U_PRICE} {U_FRAC} {PAGING}"),
    # ---- watchlists
    "GET /api/watchlists": Curated("watchlist_list", "All watchlists: id, name, symbols."),
    "GET /api/watchlists/{wid}": Curated("watchlist_get", "One watchlist: id, name, symbols."),
    "GET /api/watchlists/{wid}/table": Curated("watchlist_table", f"A watchlist as a table of quotes and metrics. "
                                               f"{U_TABLE}"),
    "POST /api/watchlists": _w("watchlist_create", "Create a watchlist {name, symbols?}.", idempotent=False),
    "PUT /api/watchlists/{wid}": _w("watchlist_update", "Rename a watchlist and/or replace its whole symbol list.",
                                    destructive=True),
    "DELETE /api/watchlists/{wid}": _w("watchlist_delete", "Delete a watchlist.", destructive=True),
    "POST /api/watchlists/{wid}/symbols/{sym}": _w("watchlist_add_symbol", "Add a symbol to a watchlist."),
    "DELETE /api/watchlists/{wid}/symbols/{sym}": _w("watchlist_remove_symbol", "Remove a symbol from a watchlist.",
                                                     destructive=True),
    # ---- presets
    "GET /api/presets": Curated("preset_list", "Saved report presets (params, filters, sort, hidden columns), "
                                "optionally of one report."),
    "POST /api/presets": _w("preset_save", "Save a report preset {report_id, name, payload: {params, filters: {col: "
                            "{min,max,text,values}}, sort: {key, dir}, hidden: [col]}}. Filter bounds in the API's "
                            "units (fractions for pct/vol columns).", idempotent=False),
    "DELETE /api/presets/{pid}": _w("preset_delete", "Delete a saved preset.", destructive=True),
    # ---- alerts and notifications
    "GET /api/alerts": Curated("alert_list", "Alerts: id, kind, symbol, params {value, watchlist_id}, enabled, "
                               "cooldown_min, last_fired_at."),
    "POST /api/alerts": _w("alert_create", "Create an alert {kind, symbol (or params.watchlist_id), params: {value}, "
                           "enabled, cooldown_min}. Values in the API's units (fractions for pct / IV kinds).",
                           idempotent=False),
    "PUT /api/alerts/{aid}": _w("alert_update", "Change an alert's fields (only those given).", destructive=True),
    "DELETE /api/alerts/{aid}": _w("alert_delete", "Delete an alert.", destructive=True),
    # ---- the user's portfolio (read-only; only while the user allowed it: gate "portfolio")
    "GET /api/portfolio": Curated("portfolio_positions", "The user's brokerage positions (Questrade, IBKR), read-only: "
                                  "per underlying the positions (qty: shares or contracts, avg_cost and price per "
                                  "share, market_value / cost_basis / unrealized_pnl / day_pnl in $ of the position's "
                                  "currency, unrealized_pct a fraction), position greeks (delta in shares, "
                                  "delta_dollars, gamma per $1, theta $/day, vega $/vol pt), aggregates per account / "
                                  "broker / total by currency and converted with the brokers' FX rates (null when no "
                                  "rate), balances, beta-weighted delta in SPY shares. Account numbers are masked. "
                                  "No trading exists.", gate=PORTFOLIO),
    "GET /api/portfolio/risk": Curated("portfolio_risk", "Risk graph of the user's positions on one underlying: P/L "
                                       "($ per position total) at the nearest expiry and today across underlying "
                                       "prices, each leg at its cost basis; breakevens, max profit / loss, greeks.",
                                       gate=PORTFOLIO),
    "GET /api/notifications": Curated("notification_list", "Alert notifications (newest first); unread=1 for unread "
                                      "only."),
    "POST /api/notifications/read": _w("notification_mark_read", "Mark notifications read: the given ids, or all "
                                       "when ids is omitted."),
}

# Path / query parameters the schema leaves undocumented.
PARAM_DOCS: dict[str, str] = {
    "sym": "Ticker, e.g. AAPL; indices as SPX or ^SPX",
    "wid": "Watchlist id (watchlist_list)",
    "pid": "Preset id (preset_list)",
    "aid": "Alert id (alert_list)",
    "osi": "OSI option code as in chain rows (`osi`), e.g. AAPL261218C00350000",
    "strategy": "Strategy key from symbol_earnings_strategies rows (`strategy`)",
    "expiry": "Expiry YYYY-MM-DD (default: the nearest; activity / open-interest also take 'all')",
    "range": "History range",
    "symbols": "Comma-separated tickers, e.g. AAPL,MSFT",
    "q": "Search text",
    "report_id": "Report id (report_list)",
    "unread": "1 = unread only",
    "dte": "Target days to expiry",
    "period": "annual or quarterly",
    "lookback": "Number of past earnings events",
    "entry": "Entry day relative to the earnings reaction day (negative = before)",
    "exit": "Exit day relative to the earnings reaction day",
    "contracts": "Comma-separated OSI codes",
    "rows": "IV surface rows: delta | moneyness | strike",
    "mode": "IV surface values: iv | vs_atm (minus the expiry ATM IV) | chg_1d (change since the prior session)",
}

PAGE_ARGS: dict[str, dict] = {
    "limit": {"type": "integer", "minimum": 1, "maximum": PAGE_MAX, "default": PAGE_DEFAULT,
              "description": "Max items per long array"},
    "offset": {"type": "integer", "default": 0, "description": "First item of long arrays; < 0 counts from the end "
                                                               "(-100 = the last 100)"},
    "columns": {"type": "array", "items": {"type": "string"},
                "description": "Only these keys in table rows (e.g. report columns)"},
}


# ----------------------------------------------------------------------------- tools
@dataclass(frozen=True)
class ToolDef:
    name: str
    description: str
    method: str
    path: str                                   # OpenAPI path template, e.g. /api/symbol/{sym}/chain
    input_schema: dict
    path_params: tuple[str, ...] = ()
    query_params: tuple[str, ...] = ()
    body_params: tuple[str, ...] | None = None  # None: no request body
    read_only: bool = True
    destructive: bool = False
    idempotent: bool = True
    params_object: str | None = None
    local_args: tuple[str, ...] = ()
    post: str | None = None
    gate: str | None = None

    @property
    def operation(self) -> str:
        return f"{self.method} {self.path}"

    @property
    def paged(self) -> bool:
        return self.read_only

    def request(self, args: Mapping[str, Any]) -> tuple[str, dict[str, str], dict | None]:
        """(path, query, body) of a call with these arguments. ValueError for a missing path parameter."""
        path = self.path
        for p in self.path_params:
            v = args.get(p)
            if v is None or str(v) == "":
                raise ValueError(f"missing required argument {p!r}")
            path = path.replace("{" + p + "}", quote(str(v), safe=""))
        query = {k: query_value(args[k]) for k in self.query_params if args.get(k) is not None}
        if self.params_object and isinstance(args.get(self.params_object), Mapping):
            for k, v in args[self.params_object].items():
                if v is not None:
                    query[str(k)] = query_value(v)
        body = None if self.body_params is None else {k: args[k] for k in self.body_params if k in args}
        return path, query, body


def query_value(v: Any) -> str:
    """A JSON argument as a query-string value: arrays comma-joined, booleans true/false."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (list, tuple)):
        return ",".join(query_value(x) for x in v)
    return str(v)


def excluded(operation: str) -> str | None:
    """Why an operation ("METHOD /path") is never a tool, or None."""
    if operation in EXCLUDED:
        return EXCLUDED[operation]
    path = operation.split(" ", 1)[1]
    return next((why for prefix, why in EXCLUDED_PREFIXES.items() if path.startswith(prefix)), None)


def auto_name(method: str, path: str) -> str:
    """A tool name from an uncurated GET path: /api/symbol/{sym}/price-action -> symbol_price_action."""
    parts = [p for p in path.removeprefix("/api/").split("/") if p and not p.startswith("{")]
    name = "_".join(parts).replace("-", "_")
    return name if method == "GET" else f"{method.lower()}_{name}"


def build(openapi: Mapping[str, Any]) -> list[ToolDef]:
    """The tools of an OpenAPI document (FastAPI's app.openapi()). ValueError on duplicate names / argument clashes."""
    components = openapi.get("components", {}).get("schemas", {})
    tools: list[ToolDef] = []
    for path, ops in openapi.get("paths", {}).items():
        if not path.startswith("/api/"):
            continue
        for method, op in ops.items():
            m = method.upper()
            operation = f"{m} {path}"
            cur = CURATED.get(operation)
            if excluded(operation) or (cur is None and m != "GET"):
                continue
            tools.append(_tool(m, path, op, cur, components))
    names = [t.name for t in tools]
    if len(set(names)) != len(names):
        raise ValueError(f"duplicate tool names: {sorted({n for n in names if names.count(n) > 1})}")
    return tools


def _tool(method: str, path: str, op: Mapping, cur: Curated | None, components: Mapping) -> ToolDef:
    defs: dict[str, Any] = {}
    props: dict[str, Any] = {}
    required: list[str] = []
    path_params, query_params = [], []
    for prm in op.get("parameters", []):
        name, where = prm["name"], prm["in"]
        if where not in ("path", "query"):
            continue
        s = _clean(prm.get("schema", {}), components, defs)
        doc = prm.get("description") or s.get("description") or PARAM_DOCS.get(name)
        props[name] = {**s, **({"description": doc} if doc else {})}
        (path_params if where == "path" else query_params).append(name)
        if prm.get("required"):
            required.append(name)
    body_params: tuple[str, ...] | None = None
    if "requestBody" in op:
        raw = op["requestBody"]["content"]["application/json"]["schema"]
        body = _clean(_body_object(raw, components), components, defs)
        for k, v in body.get("properties", {}).items():
            if k in props:
                raise ValueError(f"{method} {path}: body field {k!r} clashes with a parameter")
            props[k] = v
        required += [k for k in body.get("required", []) if k not in required]
        body_params = tuple(body.get("properties", {}))
    read_only = method == "GET" if cur is None else cur.read_only
    if cur is not None and cur.params_object:
        props[cur.params_object] = {"type": "object", "description": "Report params by key (see report_list)",
                                    "additionalProperties": {"type": ["string", "number", "boolean", "array"]}}
    for k, v in (cur.local_args if cur else {}).items():
        props[k] = v
    if read_only:
        for k, v in PAGE_ARGS.items():
            if k in props:
                raise ValueError(f"{method} {path}: argument {k!r} clashes with the paging arguments")
            props[k] = v
    schema: dict[str, Any] = {"type": "object", "properties": props, "additionalProperties": False}
    if required:
        schema["required"] = required
    if defs:
        schema["$defs"] = defs
    doc = (op.get("description") or op.get("summary") or "").strip()
    return ToolDef(
        name=cur.name if cur else auto_name(method, path),
        description=cur.description if cur else f"{doc or 'Engine endpoint'} ({method} {path}).",
        method=method, path=path, input_schema=schema, path_params=tuple(path_params),
        query_params=tuple(query_params), body_params=body_params, read_only=read_only,
        destructive=bool(cur and cur.destructive), idempotent=cur.idempotent if cur else True,
        params_object=cur.params_object if cur else None, local_args=tuple(cur.local_args) if cur else (),
        post=cur.post if cur else None, gate=cur.gate if cur else None)


_REF = "#/components/schemas/"


def _clean(s: Any, components: Mapping, defs: dict) -> Any:
    """A compact JSON schema: titles dropped, `anyOf [X, null]` (optional) collapsed to X, component refs moved to
    `$defs` (collected, transitively, into `defs`)."""
    if isinstance(s, list):
        return [_clean(x, components, defs) for x in s]
    if not isinstance(s, dict):
        return s
    out = {k: _clean(v, components, defs) for k, v in s.items() if k != "title"}
    if isinstance(out.get("anyOf"), list):
        rest = [x for x in out["anyOf"] if x != {"type": "null"}]
        if len(rest) == 1 and len(rest) < len(out["anyOf"]):
            del out["anyOf"]
            out = {**rest[0], **out}
            if isinstance(out.get("enum"), list):
                out["enum"] = [e for e in out["enum"] if e is not None]
    ref = out.get("$ref")
    if isinstance(ref, str) and ref.startswith(_REF):
        name = ref[len(_REF):]
        out["$ref"] = f"#/$defs/{name}"
        if name not in defs:
            defs[name] = {}
            defs[name] = _clean(components[name], components, defs)
    return out


def _body_object(s: Mapping, components: Mapping) -> Mapping:
    """The (raw) object schema of a request body: an optional body's object, a component ref's definition."""
    alts = [x for x in s.get("anyOf", ()) if x != {"type": "null"}]
    if len(alts) == 1:
        s = alts[0]
    ref = s.get("$ref")
    return components[ref[len(_REF):]] if isinstance(ref, str) and ref.startswith(_REF) else s


# ----------------------------------------------------------------------------- matching requests to tools
def _pattern(template: str) -> re.Pattern:
    out = re.sub(r"\\\{[A-Za-z_][A-Za-z0-9_]*\\\}", "[^/]+", re.escape(template))
    return re.compile(f"^{out}$")


class Matcher:
    """Which tool an HTTP request (method, path) belongs to: the engine's auth decides with it what the MCP key may
    call; the MCP server checks the current view's requests with it."""

    def __init__(self, tools: list[ToolDef]):
        self._by_method: dict[str, list[tuple[re.Pattern, ToolDef]]] = {}
        # Literal paths first, so /api/watchlists/{wid} never shadows a literal sibling.
        for t in sorted(tools, key=lambda t: t.path.count("{")):
            self._by_method.setdefault(t.method, []).append((_pattern(t.path), t))

    def match(self, method: str, path: str) -> ToolDef | None:
        return next((t for rx, t in self._by_method.get(method.upper(), ()) if rx.match(path)), None)
