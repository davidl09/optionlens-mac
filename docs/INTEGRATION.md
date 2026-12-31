# OptionLens app ⇄ engine integration contract (authoritative)

Two parts, one machine:
- **engine** (this Python code; FastAPI + DuckDB + in-process scheduler) — the app's embedded backend.
  The desktop app launches it as a local sidecar process bound to loopback. Collects data (Nasdaq
  prices/calendars, Treasury rates; option data pushed by the IBKR bridge and/or fetched from Questrade, §8),
  archives end-of-day, serves the analytics API. API-only: it does not serve the UI.
- **optionlens-mac** — Electron app: the UI (React, formerly `web/`), the engine's lifecycle, and the
  **IBKR bridge** (talks to the user's running TWS / IB Gateway and pushes data to the engine).

No remote server: the engine listens on loopback only. A per-launch token still guards the
API against other local processes and web pages.

---------------------------------------------------------------------------------------------------
## 1. Engine configuration (environment, set by the app at launch)

| Variable | Default | Meaning |
|---|---|---|
| `OPTIONLENS_HOST` | `127.0.0.1` | Bind address; must be `127.0.0.1`, `::1` or `localhost` (anything else: the engine refuses to start) |
| `OPTIONLENS_PORT` | `8473` | Port; `0` = bind a free port. `serve --port N` overrides it |
| `OPTIONLENS_API_TOKEN` | — | Random per launch, chosen by the app (≥ 16 chars). Unset = auth disabled (development only) |
| `OPTIONLENS_PARENT_PID` | — | The app's pid: the engine shuts down when that process disappears |
| `OPTIONLENS_CORS_ORIGINS` | `app://optionlens` | Comma list of allowed browser origins (the Electron renderer origin) |
| `OPTIONLENS_CHAIN_UNIVERSE_SIZE` | `150` | Most-liquid symbols (by option volume) included in the chain universe besides watchlists and recently opened symbols |
| `OPTIONLENS_CHAIN_SOURCES` | `ibkr-bridge,questrade` | Enabled chain sources (no order: no source is preferred, §6 "Chain precedence"): `ibkr-bridge` = chains pushed by the bridge; `questrade` = the engine's own Questrade sweeps (§8), active once a token is pasted. Unknown names: the engine refuses to start |
| `OPTIONLENS_QUESTRADE_EXPIRIES` | `8` | Questrade sweeps: first N expiries (on/after today), plus the standard monthlies within a year for the deep symbols (§6 "Expiries") |
| `OPTIONLENS_QUESTRADE_MONEYNESS` | `0.25` | Questrade sweeps: strikes within ±this fraction of the underlying price |
| `OPTIONLENS_QUESTRADE_LIVE` | `poll` | Default live mode until the user chooses one in Settings (`PUT /api/live/mode`, saved in `DATA_DIR/live_mode.json`, §9): `poll` = Level 1 snapshots of what is on screen at a cadence within the rate limits; `stream` = Level 1 WebSocket streams (Questrade: freezes the market data of any other IQ platform open at the same time). Anything else: the engine refuses to start |
| `OPTIONLENS_UNIVERSE_CA_STOCKS` | `200` | Canadian universe: the largest N optionable TSX / TSX Venture stocks (plus every optionable Canadian ETF), selected with Questrade (SPEC §5 `universe_ca`) |
| `OPTIONLENS_CA_FILE` | bundled `canada.txt` | The Canadian candidates (Montréal Exchange equity / ETF option classes) |
| `OPTIONLENS_RISK_FREE_RATE_CAD` | `0.03` | CAD risk-free rate until a Bank of Canada rate is stored |
| `OPTIONLENS_DATA_DIR` | `~/.local/share/optionlens` | Database directory; the app passes `<userData>/data` (macOS `~/Library/Application Support/OptionLens/data`, Windows `%APPDATA%\OptionLens\data`, Linux `~/.config/OptionLens/data`) |

Launch: `python -m optionlens.cli serve [--port N] [--exit-on-stdin-eof]`. Once the API is ready the engine
prints exactly one line `LISTENING <port>` on stdout (logs go to stderr); the app reads the port from it.
Stopping: the app starts the engine with `--exit-on-stdin-eof` and a stdin pipe, and closes that pipe to stop
it; the engine then shuts down gracefully (scheduler stopped, database closed) and exits with code 0. This is
the same on macOS, Linux and Windows (Windows has no SIGTERM); the app kills the process if it has not exited
after 8 s. SIGTERM (or SIGINT) also shuts it down gracefully on macOS and Linux. The parent-pid watchdog
uses `kill(pid, 0)` on POSIX and a process handle (`OpenProcess` + `WaitForSingleObject`) on Windows.
One engine per DATA_DIR (DuckDB is single-process and locks the file; on Windows the file cannot be
replaced while the engine has it open, so the app stops the engine before an import).

## 2. Authentication

- With a token configured, every request except `GET /api/health` must send
  `Authorization: Bearer <token>`. Missing/wrong → `401 {"detail":"unauthorized"}`. Comparison is
  constant-time. CORS preflights (`OPTIONS`) are answered without a token.
- `GET /api/health` (no auth) → `{"ok": true, "version": "<semver>", "auth": true|false,
  "server_id": "<stable random id stored in DATA_DIR>"}`.
- While AI-agent access is on, the MCP key (§10) is accepted too: from loopback only, without an `Origin` header, and
  only for the MCP tool catalog's operations (else 403).

## 3. (removed — no certificate pinning: the engine is loopback-only, plain HTTP)

## 4. CORS

The renderer is served from the custom protocol `app://optionlens`. The server answers CORS for the
origins in `OPTIONLENS_CORS_ORIGINS` (methods GET, POST, PUT, DELETE, OPTIONS; header Authorization,
Content-Type). No cookies.

## 5. Existing API

Unchanged from the API contract in optionlens-mac `src/api/types.ts` (same paths, same JSON), except:
- `ReportResult`, `Chain`, `Quote`, `ExpiryInfo` and per-row data may carry `source` where known:
  `"vendor" | "ibkr" | "questrade" | "cboe" | "nasdaq" | "model" | "reconstructed" | "ibkr-adjusted" | "computed"`;
  `Chain.source` is the stored chain's. `ibkr-adjusted`: dividends derived from IBKR's adjusted closes (§6
  "Dividends"); `computed`: derived by the engine from the data shown (e.g. a VWAP from typical prices).
- `Quote.vwap`: the engine's session VWAP (§5 "VWAP": computed from the 1m bars, never a source's field; null
  without the 1m bars it needs);
  `Quote.halted`: the latest halt flag (Questrade `isHalted`) when observed within 90 min, else null (unknown). The
  symbol header shows VWAP and "% vs VWAP" (live), and a HALTED badge; screeners, movers and watchlist tables have
  `vwap`, `pct_vs_vwap` and `halted` (fmt `"halt"`) columns, live-patched. Alert kinds `halted` (holds while trading is
  halted) and `resumed` (for 30 min after a halt ended), single symbol or watchlist, with the usual per-symbol
  cooldown; they are evaluated after every sweep and at once when a halt starts or ends (live quotes persisted, the
  extended-hours collection: `jobs.hooks.on_halt_change`).
- **Key stats** (`GET /api/symbol/{sym}/key-stats` → `KeyStats`, also `SymbolSummary.key_stats`; §8 "Reference
  data"): P/E, EPS, market cap, shares outstanding, 52-week high/low, 20-day / 3-month average volume, Questrade's
  sector / industry group / sub-group and the dividend yield, each with `sources[figure]`. One resolution
  (`analytics/fundamentals.py`) feeds the symbol header, Summary, the Fundamentals tab's key figures, peers and the
  screener columns (`market_cap`, `pe`, `eps`, `shares_outstanding`, `avg_volume_20d`, `avg_volume_3m`,
  `industry_*`, `div_yield`), so a figure has one value on every page. P/E = price / EPS (positive EPS only) and market
  cap = price × shares at the stored quote's price; while quotes stream the app applies the same formula to the live
  price (`src/lib/keyStats.ts`). Without a reference snapshot only the market cap is known (Nasdaq's screener figure,
  source `nasdaq`). The dividend yield everywhere (header, Summary, Dividends tab, dividend reports, screeners) is
  the indicated yield of the merged dividends (latest regular amount × payments per year / price), else Questrade's
  yield. The Fundamentals tab keeps Nasdaq's statements and its other key statistics, without the figures above.
- `Status` gains `sources: { name: string; ok: boolean | null; last_success_at: string | null; detail: string | null }[]`
  and `bridge: { connected: boolean; last_push_at: string | null; client: string | null; farms: {...} | null;
  options_subscription: string | null }` (`farms` and `options_subscription` as the last heartbeat sent them, §6;
  `farms` null while the bridge is not connected).
- `Chain.contracts_from_cache` / `Chain.contracts_listed_at`: the bridge built the stored chain from a contract list it
  saved earlier (IBKR's contract server was unavailable, §7), listed at that time; quotes are current, expiries listed
  since then are missing. The UI notes "contract list from <date> (IBKR contract server unavailable)".
- **Every listed expiry** (§6 "Expiries"): the expiry pickers' lists (`Chain.expiries`, `OpenInterest.expiries`,
  `Gex.expiries`, `Skew.expiries`) hold every unexpired expiry a chain source lists for the symbol, ascending: stored
  ones with `stored: true`, `fetched_at` and `source` of that expiry's chain (expiries can come from different
  fetches), listed ones without a stored chain with `stored: false` and null figures (`atm_iv`, `straddle`, volumes,
  OI). `Activity.by_expiry` (a table of stored data) holds the stored ones only. Asking a chain endpoint for a listed
  expiry without a stored chain answers `404 {"detail": "...", "code": "expiry_not_stored", "expiry": "YYYY-MM-DD"}`;
  the app then fetches it on demand (§7) and shows "Fetching chain…" until a source delivered it. `Chain.asof`,
  `source`, `delayed` and `after_hours` describe the selected expiry's chain. Every view of the stored chain (term
  structure, skew, IV surface, GEX `near|week|30d`, max pain, straddles, ideas, the calculator) works on the stored
  expiries, however sparse (e.g. the first 8, the monthlies and one LEAPS fetched on demand).
- Errors are `{"detail": "<message>"}`; where the UI acts on an error the body adds a machine-readable `code`.
  Every endpoint that needs a stored chain (chain, activity, open-interest, contract, skew, iv-surface, implied-moves,
  straddle, ideas, `POST /api/calc/strategy`) answers a known symbol without one with
  `404 {"detail": "...", "code": "no_chain"}` (not fetched yet), or `"code": "no_options"` when the symbol is
  known to list no options (`optionable` false, below). The app shows "fetching" / "connect IB Gateway" /
  "no options" for these instead of an error.
- `SymbolSummary.optionable` is tri-state (**Listed options**, jobs/optionable.py): `true` once a chain from any
  source was stored; `false` once every chain source serving the symbol answered "none" for it — it lists no options
  (the IBKR bridge via `/api/ingest/no-options`, Questrade's empty chain) or does not carry the symbol, at least one
  of them "no options"; `null` = unknown. One source's "none" is that source's answer, never the symbol's: while
  another serving source has not answered (e.g. Questrade lists none, the IBKR bridge has not been asked) the
  symbol stays unknown. The sources serving a symbol (US or Canadian alike) are the IBKR bridge once a bridge has
  reported (it is set up) and every server-side chain source the user connected. Each source's answer is kept
  (`chain_verdicts`) until that source stores a chain or the universe refresh asks again, and keeps only that
  source from asking for the symbol in the background (sweeps, the bridge's chain universe); opening the symbol
  asks every source again. Databases from before this rule: an `optionable = false` without any source's "no
  options" answer stored becomes unknown again at startup.
- `Quote.after_hours` / `Chain.after_hours`: the stored quote / chain was collected after its session's closing data
  arrived (close + 20 min: evening, weekend, before the next open), i.e. from IBKR's frozen data of that session.
  `ReportResult.after_hours` / `MarketOverview.after_hours`: some rows' session values are an after-hours fill
  (§6 "After-hours fills"). The UI shows a neutral "Last session's close (collected after hours)" badge for them.
- `CalcRequest.spot` (optional, > 0): the renderer's live underlying price, used instead of the stored chain's;
  `CalcResult.legs[].osi`: the contract each option leg priced (null for stock legs). **Calculator pricing rule**
  (renderer, `src/lib/calcPricing.ts`): right before every request each leg's `price` is the user's pinned price ??
  the live mid ?? the stored mid (stock legs: ?? the live price ?? the stored spot) and `spot` is the live price ??
  the stored one. A stored price is sent as null (the engine takes the stored mid with the chain's IV of it); a live
  price is sent with `price_at` = its quote's time when that quote is delayed (`quote_ts` of the live patch). Its
  `iv` is only the pinned IV: otherwise the engine applies the IV rule (§6 "IV rule") — a stored mid: the chain's IV,
  solved at that quote's time and underlying; a price with `price_at`: solved at the underlying price of that minute;
  any other given price (pinned, or a real-time quote): at `spot` now. `CalcResult.legs[]` says which: `iv` (used),
  `iv_from` (`user` | `price` | `source`), `iv_spot` (the underlying it was solved at), `iv_at`. An unexpired leg
  whose price gives no IV fails the request with 422 `{code: "no_iv", leg, reason}`; the calculator shows the reason
  at that leg's IV (type an IV to value it). The IV field shows the IV actually used, tagged with its price's origin
  ("stored" / "live" / "delayed": price and IV come from the same quote; "from price" for a typed price). Edited
  legs are pinned (lock, "Reset to live"); the others follow live quotes. Recalculations run at most 2/s with one
  request in flight (the newest inputs are sent when it ends, so a slow engine never freezes the result);
  `price_range` is pinned per position (legs, evaluation date, IV shift, crush toggle) while the spot stays inside it,
  and the P/L axis keeps its range until a curve leaves it, so live ticks move the curves without rescaling the chart.
  Source labels: a value from the live channel is labelled "live", or "delayed" when its quote or the live channel is
  delayed (`streamedWord`, `src/live/store.ts`: the one rule for every "live" label).
- **Calculator earnings (IV crush)** (`analytics/event_vol.py`): when the chain's next earnings reaction session
  (`next_reaction`, timing-aware; else the event date) opens after now and on or before the last option leg's expiry,
  the engine estimates the event's total variance J from the ATM term structure — `pre_event`: the last expiry before
  the reaction with ≥ 7 calendar days left gives the base σ0, J = (σ1² − σ0²)·T1 with σ1, T1 the first expiry on/after
  it; else `post_event_pair`: that first post-event expiry and the next one ≥ 7 days later, b² = (σ2²T2 − σ1²T1)/(T2 −
  T1), J = (σ1² − b²)·T1 (calendar-time year fractions to 16:00 ET). Each leg whose life contains the jump (09:30 ET
  of the reaction session) gets its own base b² = σ² − J/T (T = now → expiry; floored at 0.5 × the chain's base, the
  leg's jump then shrinks so it still prices at σ now) and is valued with σ(t) = sqrt(b² + J/τ) before the event and
  b after it; legs expiring before the event are unchanged. `iv_shift` is added to σ(t) (vol points on every leg at
  every date). `CalcRequest.earnings_crush` (default true) = false values every leg at its own IV (as before).
  `CalcResult.event` (null when no earnings fall inside the position): `{earnings_date, reaction_date,
  implied_move_pct (sqrt J), base_iv, method, expiries_used, applied, reason}` — `applied` false with `reason` when
  switched off or not estimable (no post-event expiry, J ≤ 0, negative forward variance). Per leg: `iv_eval` /
  `iv_expiry` (the vol used at the eval date / at `expiry_used`, incl. the shift; null when expired then or stock),
  `iv_base` / `base_floored` (the leg's ex-event IV; calculator only) and `greeks` (the leg's position greeks);
  `vega_by_expiry` `[{expiry, vega}]` sums to `greeks.vega`. When the reaction falls in (now, `expiry_used`], EV
  (forecast) uses total variance σ_f²·T + J (σ_f: the volatility forecast at the ex-event ATM IV, below; T = now →
  `expiry_used`, zero drift; crush on or off) and `ev_hv_basis` is `"<method>+earnings"` (UI "EV (forecast +
  earnings)"), else `"<method>"`; `ev_hv` / `ev_hv_basis` / `ev_vol_basis` are null with `ev_hv_reason` when there is
  no estimate of J or no forecast. Theta is plain BSM at today's IV.
- **One pricing model** (`analytics/pricing.py`: `Book`, `expiry_stats`, `distribution_iv`, `hv_distribution`): the
  calculator, the strategy screeners and trade ideas value a position identically. At `expiry_used` (the first option
  expiry) legs expiring then are intrinsic and later legs BSM at their vol model + `iv_shift` (the crush above; the
  screeners use the chain's as-of as now and no shift). PoP / EV(IV): lognormal with σ = the ATM IV of `expiry_used`
  (else the mean IV of the legs expiring then) + shift, drift r − q. Max profit / loss: unlimited exactly when the
  position is net long / short shares on the upside (calls × 100 + stock), else the extremes of the expiry P/L.
  Single-expiry positions: exact closed forms over the payoff's kinks. Positions with later legs: PoP from the P/L's
  sign on a 201-point lognormal grid (±6σ); EV = the closed form of the expiring legs + stock − debit plus the grid
  integral of the later legs; extremes over 0, every strike, the grid and 5 × max(spot, strikes). Screener rows and
  `TradeIdea` carry `ev_hv_basis` / `ev_vol_basis` too (screener rows also `forecast_vol`); edge = `ev_hv` / max loss.
- **EV (forecast) and the volatility forecast** (`analytics/vol_forecast.py`, fitted by `services/vol_forecast.py`;
  `pricing.hv_distribution` is the one place EV's volatility comes from). `ev_hv` (the key is kept) is the expected
  P/L at `expiry_used` with zero drift and σ² = the forecast's expected average variance from now to that expiry, at
  the ATM IV of the expiry used by EV(IV) (before `iv_shift`; ex-event √(iv² − J/T), floored at 0.25·iv, when the
  earnings react before it), plus J/T for the earnings. Methods (`ev_vol_basis.method`, `ev_hv_basis` without the
  suffix): `har_blend` = w·HAR + (1 − w)·(IV / ratio)² — HAR-RV (Corsi) in variance form, fitted by non-negative least
  squares on the last 1,260 sessions of daily Garman–Klass + overnight-gap realized variance (bars without a usable
  range: close-to-close²; earnings reaction sessions replaced by the median of the 22 before them), iterated to the
  horizon (T·252 sessions); `ratio` = the symbol's log-median IV30 / realized vol over the next 21 sessions, shrunk
  toward the universe's pooled ratio with weight n/21 ÷ (n/21 + 6); `w` ∈ [0, 1] minimises out-of-sample QLIKE on
  rolling origins (every 5 sessions over the last 2 years, HAR refitted at each), shrunk toward the pooled w the same
  way; without an IV for the horizon, HAR alone. `vrp_iv` (under 30 sessions of bars): (IV / ratio)². `reversion`
  (30–249 sessions): the mean of L + (v0 − L)·2^(−k/15) over the horizon (v0 = the last 10 sessions' realized
  variance, L = the median 21-session realized variance of the last year). `hv30`: no fit stored (screeners: until the
  nightly fit; a chain opened alone is fitted on demand). `ev_vol_basis` = `{method, earnings, forecast_vol (ex-event),
  horizon (calendar days to expiry_used), iv (the ATM IV used, ex-event), hv30}`; UI "EV (forecast)" with "forecast
  vol 21% (implied 18%, last 30 days 33%)". `TradeIdea.vol_flag` = "edge relies on realized vol above implied" for a
  long-vega idea with a positive edge whose forecast vol ≥ 1.25 × the implied. Fits: table `vol_forecasts` (params,
  diagnostics, the rolling-origin losses), job `vol_forecast` after the end-of-day job (`eod` + 25 min) for every
  symbol with a served chain, then the pooled ratio / w (medians over symbols with ≥ 3 windows, table
  `vol_forecast_pooled`) used by the next run (before any: 1.15 / 0.5).
- **Volatility forecast** (`GET /api/symbol/{sym}/vol-forecast?horizons=7,30,60` → `VolForecast`; calendar days,
  default 7, 14, 30, 45, 60, 90, 180, 365; at most 20 in 1..1095, else 400): per horizon `forecast_vol` (ex-earnings),
  `vol_with_earnings` (with J when the earnings react inside it), `har_vol`, `vrp_vol`, `weight_har`, `iv` (the
  chain's ATM IV interpolated in total variance, ex-earnings); `method`, `asof` (the last bar fitted), `hv30`,
  `vrp_ratio`, `har` {coef, persistence, long_run_vol}, `reversion` {current_vol, long_run_vol, half_life_days}, and
  `diagnostics` (null without a stored fit): n, n_iv, n_origins, out-of-sample `qlike_oos` / `rmse_oos` (RMSE of vol)
  vs `qlike_hv30_oos` / `rmse_hv30_oos` (HV30 as the forecast) and of each component, in-sample `qlike_is` /
  `rmse_is`, the raw ratio / w and their effective windows, the priors. MCP `symbol_vol_forecast`.
- **Structured legs** (`leg_list`, `analytics/strategies.leg_spec`): every strategy screener row and `TradeIdea`
  (the Seasonality idea included) carries its legs as the calculator takes them, `Leg[]` — option legs
  `{kind: "option", qty, right, strike, expiry}`, stock legs `{kind: "stock", qty}` (shares, ±100 per unit) — next
  to the `legs` display text, which renderers never parse. No price / IV: opened in the calculator they follow the
  live mid and IV. A row with `leg_list` opens in the Calculator tab of its symbol (Trade ideas, Summary ideas, the
  Strategies screener reports), replacing the calculator's legs with an Undo.
- **IV surface** (`GET /api/symbol/{sym}/iv-surface?rows=delta|moneyness|strike&mode=iv|vs_atm|chg_1d` → `IvSurface`,
  `analytics/surface.py`; Skew page "IV surface" panel): IV per expiry (columns: 1 ≤ DTE ≤ 366) × row from the stored
  chain, `cells[row][column]`, rows ascending in strike. Rows: `delta` (default) — 10…45Δ puts, ATM, 45…10Δ calls,
  each the OTM side's feed delta with the IV interpolated linearly in delta as the Skew page's by-delta smile, ATM =
  the expiry's ATM IV (`ExpiryInfo.atm_iv` rule); `moneyness` — K/S − 1 from −20% to +20% in 2.5% steps, IV
  interpolated linearly in ln(K/S) over the OTM contracts (puts below spot, calls at/above); `strike` — the strikes
  the columns list within ±20% of spot (the 41 nearest spot), the OTM contract's own IV (null where the expiry does
  not list the strike). Each cell carries the nearest real contract (`osi`, `strike`, `right`, `bid`, `ask`, `oi`).
  **Reliability** (`thresholds` in the answer): a contract feeds the surface only with an IV of the expiry's IV
  layer (source IVs; engine-computed ones only for an expiry the source gives none, `expiries[].iv_computed`), bid
  > 0, ask ≥ bid, (ask − bid) / mid ≤ 40% (`max_spread_of_mid`: wider, the mid's IV is mostly quote noise; the
  trade screeners' 20–25% would grey most 10Δ wings and long-dated contracts of mid-caps) and open interest ≥ 1
  (`min_oi`: a quote nobody holds). Unreliable contracts never feed a reliable cell; a cell the reliable contracts
  do not bracket is interpolated from all contracts with an IV instead and comes back `reliable: false` with
  `reason` (the nearest input's failing check, or "not bracketed by reliable contracts"); nothing is extrapolated
  (`iv` null: "outside the quoted range"). `value` by `mode`: `iv`; `vs_atm` = IV − the column's ATM IV (vol points,
  0 on the ATM row); `chg_1d` = IV − the same cell (same row value, same expiry) built from the symbol's previous
  stored EOD chain (`prior_date`: the real archive before the chain's session that the OI change uses, §6), null
  without one; a cell is reliable then only when both days' cells are. `earnings` = the next event and its reaction
  session; `expiries[].earnings_expiry` flags the first column on/after the reaction session. The panel greys
  (hatches) unreliable cells, adds a reliable cell's contract to the calculator on click (qty +1, no price: it
  follows live data) and outlines cells whose contract is in the calculator; it reloads with the stored chain.
- **Intraday bars**: `GET /api/symbol/{sym}/bars?interval=1m|5m|15m|1h&range=1d|5d|1m|3m&extended=1|0` →
  `IntradayBars` (types.ts); without `interval` the endpoint is the daily one, unchanged (`Bar[]`, ranges
  1m…10y|max). Offered combinations (else 422): 1d: 1m/5m/15m; 5d: 5m/15m/1h; 1m: 15m/1h; 3m: 1h. A range is 1 or
  5 trade dates (in the overnight session the every-session view adds the trade date that just closed: 1D = that day
  and the night so far, 5D = 6 trade dates, as the regular view still shows that day), or 1 or 3 calendar months, ending now (the latest trade date
  is the newest one whose first session
  has started: its 09:30 ET open, or with `extended` its first extended-hours session — 04:00 ET, or from US 23/5
  trading its overnight session at 21:00 ET the evening before; the window starts at its first trade date's first
  session). Session hours: `analytics/sessions.py` (§9 "Sessions"). `bars[].ts` is the bar's start (UTC, the UI shows
  New York time); `extended` defaults to true: every session the symbol has bars for (US: overnight, pre-market,
  regular, after-hours; Canada: its data hours 04:00–20:00) — what the chart always shows; `extended=0` keeps regular
  hours (09:30 to the close) only. `bars[].session` is each bar's session (`overnight` | `pre` | `regular` | `post`,
  `sessions.kind_at`): the chart lightly shades the non-regular ones and names the session in the bar's tooltip, so
  regular hours stay identifiable without the renderer knowing any hours (its live candles take the session of the
  live quote's tag, §9). `trade_date_end` is where the newest bar's trade date ends (live
  candles after it start no VWAP of the old day), `has_overnight` whether the bars shown include overnight-session
  ones (the chart's note names the sessions shown). Bars are stored per (symbol, interval) in `intraday_bars` with the spans already fetched
  (`intraday_spans`), kept 10 days (1m), 60 days (5m) or a year (15m, 1h); a request fetches only the missing spans.
  Sources are asked for every session of the symbol's market (US: the overnight, pre-market, regular and after-hours
  sessions; Canada: its data hours 04:00–20:00), so one series serves both views; the last 20 minutes
  are never recorded as fetched (the current bar is still forming, delayed feeds deliver late) and are asked for
  again. Source order: Questrade candles (`GET v1/markets/candles/:id?startTime&endTime&interval=OneMinute|
  FiveMinutes|FifteenMinutes|OneHour`, "limited to returning 2,000 candlesticks in a single response", a Market Data
  call under the §8 rate gate): request windows group the spans' session hours into at
  most 2,000 bars each, and a response of 2,000 candles is continued after its last candle. Spans no engine-side
  source could fill come back as `missing` (with `problem`, e.g. "questrade: not connected"): the desktop app then
  asks the IBKR bridge once per series (`DesktopApi.intradayBars`), which requests TRADES bars with useRTH 0 (all
  hours, for the same reason) in windows its bar size allows (1 min: a day, 5/15 min: a week, 1 hour: a month),
  paced by the historical pacer plus IBKR's small-bar rules (no identical request within 15 s, at most 60 in 10
  minutes), and pushes each window:
  `POST /api/ingest/intraday-bars {source, symbol, interval, delayed: bool|null, spans: [{start, end}], bars: [{ts,
  open, high, low, close, volume}]}` → `{stored, symbol}` (spans: what the window covered; bars outside regular hours
  are kept: the chart shows every session). `sources` / `delayed` describe the bars shown (Questrade's `delayed` is the
  account's last seen quote delay; IBKR historical bars: null, unknown). Live-built bars (source `live`): the
  candle source answers the latest minutes late (Questrade's candles end ~15 minutes before now, even on a real-time
  account; each fetch is logged with its window end, count, newest candle and lag), so while a symbol is live (§9,
  streamed or polled, any window, or as a background symbol: holdings, watchlists, recently opened) the engine aggregates its real-time quotes into 1m bars (a minute holds a bar only
  when the day volume rose, or without day volumes the price changed; volume = day-volume deltas; delayed quotes
  build none), stores them in `intraday_bars` as source `live` (1m only, no span, kept 3 days) and serves them,
  aggregated to the interval shown, after the source's newest bar. A source's bar always replaces them (same start:
  stored over it; earlier: live bars are not shown inside the source's bars); a fetched span is recorded only up to
  where live bars alone cover it, so those minutes are asked for again until the source has them. `lag_s`: seconds
  from the end of the source's newest bar to now (null without source bars); the chart notes "latest minutes built
  from live quotes" when it exceeds 2 minutes while live-built bars are shown, and reloads the bars every 60 s while
  visible. `gaps: [{start, end, kind}]`: the holes inside the hours shown (every session with `extended`, else
  the regular sessions; the hours between sessions — nights before 23/5 trading, the 20:00–21:00 ET pause, weekends and
  holidays — never) that hold no bar and that the chart marks instead of collapsing,
  each at least one bar long: `lag` — from the end of the source's newest bar to the first live-built bar after it (or
  the bar forming now), when it starts within 45 minutes of now (a symbol that was not live before its chart opened:
  its candles have not arrived yet; it fills in as they do); `missing` — the parts of `missing` without bars, from 5
  minutes. The chart inserts one empty slot per missing bar (at most 30) and shades it with its times and why, e.g.
  "12:02–12:15 · Questrade candles arrive ~16 min late — filling in" (also in the legend note). Live: while quotes flow the chart's last bar follows the live price (≤ 1 update/s), rolling to a new bar
  at the interval boundary; its volume grows by the quote's day-volume deltas, or stays the source's bar volume
  without them. The live candles (closed ones too) are kept per symbol and interval for the window's lifetime, so a
  reload or remount of the chart keeps them: merged with the loaded bars by start (a loaded bar replaces a closed live
  one; the forming one replaces the loaded bar of its start). **VWAP** — one rule, computed by the engine only (analytics/intraday.day_vwap): per trade date
  (sessions.trade_date), Σ(typical price × volume) / Σ volume over the bars shown so far, typical price =
  (high + low + close) / 3. `bars[].vwap` is that VWAP after each bar: with `extended` (the default, the chart's
  VWAP line), over every bar of the trade date from its first session's first bar through after-hours (with US 23/5 trading it restarts at 21:00 ET, the overnight session of the next trade
  date); with `extended=0`, over the regular-hours bars from 09:30. `vwap_source` is `"computed"` (null without a VWAP). Sources' VWAP fields are never used: Questrade's quote
  `VWAP` was seen equal to the last price (SPY 739.92 at 739.92, 2026-12-02), and its candles' `VWAP` is not the
  candle's own average — a day VWAP weighting it by each candle's volume ran up to 0.7 below the typical-price one on
  SPY, one-signed and widening through the day (it behaves as the running session VWAP, so weighting it again
  double-smooths). **Session VWAP** (services/vwap.py; `Quote.vwap`, the report columns `vwap` / `pct_vs_vwap`, alerts
  on them, the live patches' `vwap` / `vwap_extended`): the same rule over the symbol's stored 1m bars followed by the
  live-built ones; `vwap` = the regular-session VWAP of the latest trade date whose regular session has started (in
  the pre-market and overnight session the one that last closed; the institutional benchmark the symbol header shows
  as "VWAP (regular)", with the price's % against it), `vwap_extended` = the latest trade date's over every session
  so far (the chart's VWAP line). It needs the 1m bars from where it
  starts counting — a fetched 1m candle span holding that start, or live bars built since before it — else null,
  never a VWAP of part of a session. Coverage: symbols whose 1m candles were fetched (a 1m chart) and live symbols (on
  screen, or followed in the background: holdings, watchlists, recently viewed); for live symbols the engine fetches
  the 1m candles itself when they do not reach back to the start or leave a hole before the live bars (at most every
  3 min). Reports read it in bulk (symbols without 1m bars cost nothing and show "—"). Live: every 10 s the hub
  recomputes the live symbols' session VWAPs and patches `vwap` / `vwap_extended` when they change (explicit null when
  unknown); the chart's live candles take `vwap_extended`, the header `vwap`.
  Intraday SMAs are over the loaded bars
  ("SMA 20 (bars)"); earnings / dividend markers are drawn on daily ranges only; the time axis has one slot per bar
  (nights and weekends collapsed).
- **Volume profile**: `GET /api/symbol/{sym}/volume-profile?range=1d|5d|1m|3m|6m|1y|3y|5y|10y|max&extended=1|0&bins=N&start=…&end=…`
  → `VolumeProfile` (types.ts): volume at price over the chart's range, or over the window `start`..`end` of it
  (inclusive, on the bars' start; ISO times for intraday ranges, dates for daily ones; either side optional; a bad
  value is 400): what the chart sends for the part in view once its zoom has rested 200 ms, an open side when the
  window reaches the range's edge so new bars keep counting. The profile stays computed in one place, the engine,
  from the finest stored bars, rather than in the renderer from the displayed bars (which may be coarser). A separate endpoint rather than an option of
  `/bars` because it is built from other bars than the chart shows (the finest stored interval for the whole window,
  so the profile does not change with the chart's interval) and answers a small aggregate instead of bars. 1d and 5d
  from 1m bars (kept 10 days), 1m from 5m (60 days), 3m from 15m (a year), loaded exactly as `/bars?interval=…`
  loads them (missing spans fetched, live-built bars after the source's newest one, every session unless `extended=0`;
  spans no engine-side source could fill come back as `missing` and the desktop app asks the IBKR bridge for them as
  for the chart, one shared request when both want the same spans); 6m and longer from the daily bars (today's from
  the live quote), `interval: "1d"`, `approximate: true`, `extended` ignored. `bins` (default 60, 10–200; else 422)
  equal-width bins from the bars' lowest low to highest high (a range that never moved: ±$0.005). Each bar's volume
  is spread uniformly over its [low, high] (a bar with high = low puts it all in the bin holding its price; missing
  volume counts as 0), so the bins sum to `total_volume`; `up_volume` / `down_volume` split it by the bar's close ≥ open
  (a buy/sell-side proxy, not aggressor data). `poc` = the middle of the bin with the most volume (the lowest on a
  tie); value area = the contiguous bins around the POC holding `value_area_share` (70%) of the volume, grown the
  standard way: each step adds the two bins just above or the two just below, whichever pair holds more volume (above
  on a tie; one side alone at an edge); `value_area_high` / `value_area_low` are its outer bin edges. Without bars or
  volume: `bins` empty, levels null. Unknown symbol: 404, as `/bars`. The chart (toggle "Volume profile", remembered
  in local storage) draws the bins in a panel right of the price plot (`src/lib/priceSide.ts`: the plot's grid gives
  up the panels' width only while they are on): a custom series on a hidden 0–1 x axis of the price grid with an empty
  y dimension, not clipped to the grid, placed by pixels from the plot's right edge, its rows clipped to the plot's
  height; so it shares the price axis exactly (scale, zoom, live updates) without widening it or being filtered by the
  bars' zoom. The longest bin fills the panel, up volume next to the plot and down volume beyond it, value-area bins
  stronger; POC solid and VAH / VAL dashed mark lines across the plot, labelled; hovering a row shows the bin (an item
  tooltip of the series). It reloads with the intraday bars (every 60 s while quotes flow) and with the window in view.
- **Gamma overlays on the chart**: the chart's "Gamma exposure" and "Gamma levels" chips read `GET /gex` (one request
  for both) with the symbol's Gamma exposure tab settings (its remembered query string, docs/ticker-state.md), else
  that tab's defaults `expiries=all&range=15&walls=sides&sign_model=naive`, passing the live `spot` at most every 5 s like the tab
  (`src/pages/symbol/liveGex.ts`). "Gamma exposure": a second side panel (right of the volume profile), one row per
  strike, call GEX right of a centre line and put GEX left, scaled to the largest GEX among the strikes in view; item
  tooltip: strike, call / put / net GEX, OI. "Gamma levels": `call_wall`, `put_wall` and `flip` as mark lines on the
  price axis (hidden by ECharts outside its range, so they never widen it; null ones omitted; tags at the plot's top /
  bottom edge instead), labelled at the plot's right edge, each wall with its `walls_detail` status (unless `away`)
  and zone in short ("Put wall 215 · testing · support · below: short gamma (faster moves)", from `beyond_regime`),
  and `transition_zone` shaded as a mark area (a zone without width is not drawn). A `no_chain` / `no_options` answer
  becomes a one-line note under the chart.
- **Dealer positioning** (`GET /api/symbol/{sym}/gex` → `Gex`, `/gex/cashout` → `GexCashout`, `/gex/clock` →
  `GexClock`, `/gex/heatmap` → `GexHeatmap`, `/gex/history` → `GexHistory`; `GET /api/market/events` → `MacroEvents`; `GET /api/signals/scorecard`
  → `SignalScorecard`; services/symbol_gex.py over analytics `gex`, `dealer_flows`, `walls`, `oi_estimate`,
  `cashout`, `macro_events`, `event_vol`). Focused endpoints keep the live `/gex` request (every 5 s while quotes
  flow) small: the cash-out list and the gamma clock are separate requests. All of them take `expiries`
  (all | near | week | 30d | YYYY-MM-DD; `/gex/clock` defaults to near), `spot` (the live price) and `sign_model`.
  - *One clock.* Every figure is evaluated at `evaluated_at` = now, each contract with its years to the 16:00 ET close
    of its expiry from then (a 0DTE contract: its minutes to the close; calendar time / 365 as everywhere), at `spot`
    (else the chain's). Expiries that closed before now are left out of every set. GEX, vanna, charm, the flip and the
    clock use the same `t`. An index's AM- and PM-settled contracts of one day (SPX, SPXW) both count, the AM ones until
    09:30 ET on their expiry day; so do the open interest and activity views. Prices and IVs per expiry: the PM ones.
  - *Units and signs.* $ in the symbol's currency. GEX: $ per 1% move (gamma × OI × 100 × spot² × 0.01 × dealer
    sign). Vanna exposure (`net_vanna`, `vanna.total`): change of dealers' $-delta for a 1 vol-point IV DROP =
    dDelta/dσ × (−0.01) × OI × 100 × spot × sign. Charm exposure (`net_charm`, `charm.total_per_hour`): change of
    dealers' $-delta per calendar hour passing = dDelta/dt / (365 × 24) × OI × 100 × spot × sign. Hedge flow =
    −(change of dealers' delta in shares) × spot: **positive = dealers BUY the underlying**, negative = sell.
  - *Flows.* `flows.charm_to_close`: spot and IVs held from now to the session's regular close (`until`: today's,
    13:00 on early-close days, else the next session's), dealer delta re-read every 5 minutes (at most 78 steps: longer
    horizons, e.g. over a weekend, step coarser; the steps telescope to the exact integral of charm; a contract
    expiring on the way ends at its intrinsic delta), `path` every 3rd step (15 minutes in a session), cumulative.
    `flows.vanna[]`: an instant IV change of −10/−5/−1/+1/+5/+10 vol points on every contract (full Black-Scholes
    revaluation, IV floored at 1%).
  - *Sign models* (`sign_model`; +1 dealers long, −1 short): `naive` (default) calls +1, puts −1; `otm_customer`
    customers buy OTM options on both sides: OTM (calls with strike ≥ spot, puts ≤ spot) −1, ITM +1 (by parity an ITM
    call is the OTM put plus stock; ITM OI is mostly old OTM positions); `covered_call` customers write calls above the
    money and buy puts: calls ≥ spot +1, calls below spot 0 (unattributed), puts −1 — it differs from naive only on
    ITM calls; `flow` is measured: opposite each contract's customer buys / sells of the last 14 days where at least 50
    contracts were classified and the net is ≥ 20% of them, else naive (`flow_coverage` = the share of OI measured).
    Assumptions, signing rules, why the models diverge and which to use intraday: docs/gamma-sign-models.md. Walls are
    the largest |GEX| strike on each side whatever the sign. `model_shift` = the active model's
    flip / call wall / put wall minus naive's (0 for naive; null where either has none).
  - *Flip band.* `flips {near, week, all, selected}` (each set's flip, ±20% search, null without a crossing) and
    `transition_zone` = [lowest, highest] of them (null without any).
  - *Open interest.* `oi_asof`: the regular close the OI is from — OCC publishes each close's OI by ~07:00 ET next
    morning, so a chain fetched on day d at/after 07:00 has the previous trading day's (before 07:00: the one before;
    a weekend fetch: Friday's) — and `oi_age_hours` to now. `oi_stale`: newer OI than the stored chain's is already
    published (fetch again); a high age alone is not stale (after a holiday weekend the latest OI is > 100 h old).
    `oi_warning`: one sentence (stale, or the ranges today's volume puts the levels in), else null. Per contract the intraday band is [max(0, OI − volume),
    OI + volume] around the reported OI (`*_oi_low` / `*_oi_high` per strike), with the chain's volume only when its
    session is after the OI date (`oi_band.volume_counted`). `oi_band.low` / `high`: total net GEX, flip and walls with
    every contract at the low / high end; `*_range`: [min, max] over low, reported and high.
  - *Walls* (`walls_detail.call` / `put`): `distance` (strike − spot, $) and `distance_pct`; `strength` = |wall GEX| /
    Σ|GEX| of the selected expiries' contracts, `strength_bucket` strong ≥ 15% / moderate ≥ 5% / weak; `status` from
    today's regular-session 1-minute closes (stored and live bars; nothing is fetched; `bars` = how many) then the
    spot: `testing` within max(0.10% of the wall, ¼ strike step (`strike_step`)); `held` tested, then ≥ 0.25% back on
    the defended side without a close beyond; `broken` a 1-minute close ≥ 0.10% beyond (above the call wall / below
    the put wall; broken until price is back at the wall on the defended side); `approaching` none of those, within
    0.5% on the defended side and closer than 15 minutes ago; else `away`. With walls=sides the walls are re-chosen
    at the live spot, so `broken` mostly shows after a failed break-out or with walls=largest. `beyond_regime`: the
    sign of the net GEX profile 0.5% past the wall; `zone`: e.g. "715: support until broken; below it, dealers are
    short gamma — moves speed up". `hold_rate` ({rate, n, min_n, strength_bucket, scope}): held / (held + broken) of
    the logged walls of the same strength bucket, sign model and expiry set (near / week / all; `all` for 30d or one
    expiry) at their first test in finished sessions (*Signal log* below); scope `symbol` once the symbol has
    `min_n` (20) such tests, else `pooled` over every logged symbol; `rate` null while `n` < `min_n` (n always
    shown); null without a strength bucket.
  - *Event mode* (`event`): the next scheduled vol event inside the chain's unexpired expiries: FOMC statements
    (14:00 ET) and CPI releases (08:30 ET) for index and ETF symbols (analytics/macro_events.py: the Federal Reserve's
    and BLS's schedules; `confirmed` false for dates not re-read from the official page; `MacroEvents.coverage` says
    how far each series reaches), the earnings reaction session (09:30 ET) for stocks. One estimator for both
    (event_vol.estimate): the event's variance J from the ATM term structure; `implied_move` = sqrt(J) (± fraction,
    one standard deviation); `iv_drop[]` per expiry containing the event: ATM IV now and its base after the event
    (σ² − J/T, floored as the calculator), in vol points; `vanna_flow`: the hedge flow ($) when J leaves every
    selected contract's IV at the event instant; `reason` when there is no estimate (null estimate fields).
  - *Cash-out* (`/gex/cashout?n=1-50`, default 10): contracts traded today, by a 0-100 closing-flow risk score =
    100 × (0.4 × min(volume/OI, 5)/5 + 0.3 × exp(−|strike/spot − 1| / 2%) + 0.3 × clip(profit, 0, 100%)), profit =
    the customers' (side = −dealer sign; unattributed = long) since the `basis` (IV-rule prices: bid/ask mid, else
    last): `session_snapshot` = each contract's price in the session's first chain the signal logger saw that was
    fetched after the open (`at` = its fetch time), else `prev_close` = the previous session's archived close
    (option_eod; `at` null). `unwind_flow` = dealer sign × min(volume, OI) ×
    delta × 100 × spot: the hedge flow if customers close (+ = dealers buy); `text` e.g. "715P: 331k traded, ~6× OI,
    now in the money, +40% today — customers likely to take profits; dealers then buy (they unwind short puts)".
  - *Gamma clock* (`/gex/clock`): `net_gex[i][j]` = total net GEX at `times[i]` (from now, or the session's open when
    it is ahead, to its close every 15 minutes) if the price were `prices[j]` (spot ± 3% in 0.25% steps), each
    contract's time to expiry shrinking with the clock (expired: no gamma); `flips[i]` per time on the price axis.
  - *Gamma heatmap* (`/gex/heatmap?day&expiries&sign_model&range` → `GexHeatmap`; services/gex_heatmap.py): the past
    counterpart of the clock. `net_gex[i][j]` = net GEX of `strikes[j]` at `columns[i]`: a regular session every 5
    minutes so far (`at` = the slot's end; the slot ending at the close is left out, its expiring contracts are gone),
    each at that time's own price (the symbol's, never a future's). `day` one of `days` (default the latest), `expiries`
    (default near) chosen as of each time, `range` 1 | 2 | 3: strikes within the day's price range ±%, at least 8 beyond
    it on either side. `source` per column: `logged` = the signal log's GEX by strike of that moment (`gex_strikes`:
    near / week / all, strikes within ±6% of spot, kept 90 days; unsigned call / put GEX, so every sign model can be
    applied, plus the flow model's); `rebuilt` = the slot's price with the day's end-of-day archive (else the chain
    fetched in that session, or for the latest session whatever is stored), IVs held for the day (a contract without one
    at the close: the previous archive's), flow up to the day before; null = no price or no chain, left empty. Missing
    1-minute bars are fetched first (5-minute ones for sessions older than 8 days). Rebuilt against logged levels,
    Dec 10-30 2026: totals correlate 0.97-0.99 for SPY and QQQ and 0.86-0.88 for SPX; the same call / put wall in
    76-97% of SPY / QQQ and 84-100% of SPX slots; the sign of the 0-1 DTE total agreed in 91% (SPY), 100% (QQQ) and only
    57% (SPX, 37 slots, logged before 0.1.71 counted AM contracts). `total_naive` and `total_flow` of opposite signs = no
    regime call. `oi_stale`: the column's chain is older than the open interest published by then. OI changes once a
    day: colours change during a day through price, time and IV, not new positions.
  - *Renderer* (src/pages/symbol/GexTab.tsx, GexPanels.tsx, GexParts.tsx, GexHeatmapPanel.tsx; texts in src/lib/dealer.ts): the tab keeps
    `/gex` live (above) and asks `/gex/clock` and `/gex/cashout?n=10` with the tab's `expiries` and `sign_model` and
    the live spot, again every 60 s while quotes flow; `sign_model` is the tab's URL query (per ticker). `hold_rate`
    null reads "collecting"; the scorecard page (My → Signal scorecard, `/signals`) shows "Collecting data" ("Collecting
    since Dec 9" when the answer carries a `since` date) while `available` is false, and the rows' fields otherwise.
  - *Signal log* (services/signal_log.py, jobs/signals.py, repo/gex_log.py; `/gex/history` → `GexHistory`). Job
    `signal_log` runs 20 s after every 5-minute boundary whose preceding 5 minutes lie in a US session (23/5:
    overnight, pre, regular, post); job `signal_nightly` runs after the end-of-day job (`eod` + 15 min). Symbols:
    SPY, QQQ, IWM, then those whose `/gex` was requested in the last 7 days (the Gamma exposure tab and the chart's
    gamma chips; most recent first), then watchlist symbols — beyond the core only symbols with a stored chain — at
    most 40; the live hub keeps them in its background set (§9) so their 1-minute bars are built. Per symbol and
    slot `ts` (its end) in a live session of the symbol's market, written once (`gex_slots`): the underlying's spot
    and OHLC of its 1-minute bars in [ts − 5 min, ts) (spot: the last close, else a stored quote stamped in the
    slot). Option-derived levels only in the regular session (options trade only then) and from a stored chain
    fetched within 2 hours (`gex_levels`): per sign model (naive and the sign model of the most recent `/gex`
    request) and expiry set (near / week / all), the `/gex` figures at the slot's spot and time (`at_spot`,
    services/symbol_gex.snapshot; walls = sides): total net GEX, flip, call / put wall strike, GEX, strength and
    status, vanna / charm totals, `charm_to_close`, the vanna flows of a −5 / +5 vol-point IV change, plus the
    chain's fetch time, OI age, strike step and ATM IV (first expiry ≥ 7 days out). Nothing is fetched for it.
    *Backfill* (origin `backfill`; live rows are `live`): one snapshot per session close rebuilt from each stored
    end-of-day archive (option_eod) at its underlying price and 16:00 — daily resolution, no wall status; the
    nightly job adds each new archive. Retention 365 days (cash-out bases 7, GEX requests 30; `prune`). Size: at
    most ~2.8 M slot rows (≈ 2 M of them extended-hours spots) and ~2.4 M level rows per sign model a year at 40
    symbols: at most ~0.5 GB a year (measured with two sign models and incompressible test values).
    `/gex/history?from&to&expiries&sign_model`: one expiry set and sign model, [from, to] as ISO date (a whole New York day) or date-time, default the last 5 days, at most 366 days; `available`
    once any snapshot of the symbol is logged (else reason "collecting").
  - *Wall tests* (analytics/wall_events.py, `gex_wall_events`), judged once a session is over: each wall as it was
    logged (not re-chosen at a later spot), from the snapshot that first logged it, once per session (its first
    test), with the status machine's thresholds: tested when a bar reaches the testing band (call: high ≥ wall −
    band; put: low ≤ wall + band; a gap through counts); then the first bar closing ≥ 0.10% beyond makes it broken,
    the first closing ≥ 0.25% back on the defended side held; else unresolved (or untested). Strength: the last
    logged at or before the test. Live walls are judged on the logged 5-minute slot bars of their session;
    backfilled walls on the next session's finest stored bars (1m, 5m, 15m, 1h; else its daily bar). Controls: the
    strikes 1 and 2 strike steps either side of each wall on its side of the market (not already beyond it, not a
    logged wall) are judged the same way from the same time with the wall's strength bucket — the baseline.
  - *Signal scorecard* (`/api/signals/scorecard?expiries&sign_model` → `SignalScorecard`; services/signal_score.py
    over analytics/signal_stats.py): per signal, pooled and per symbol: `value`, `baseline` (chance), `n`, `ci`
    (95%), `verdict` — `insufficient data` below `min_n` (20) observations (or baseline / 5 sessions where those
    apply), `useful` when the interval excludes chance on the predicted side and the effect is material, `weak`
    when only one of the two, else `no edge` — and a `note`. `wall_hold` (per strength bucket): hold rate vs the
    controls' (material: +10 points; Wald interval of the difference). `flip_regime` (per resolution: `5m` live,
    `1d` backfilled): mean |return over the next snapshot step| below the logged flip / above it (material ≥ 1.25;
    percentile interval of a bootstrap over sessions; pooled moves scaled by their symbol's mean). `charm_drift`
    (live): sign of the 14:30 `charm_to_close` vs the 14:30 → close drift, hit rate vs 50% (material ≥ 55%,
    Wilson interval; Spearman ρ in the note). `vanna_iv` (per resolution): after the ATM IV moved ≥ 1 vol point
    between snapshots, the earlier snapshot's ±5-point vanna flow scaled to that move vs the sign of the next
    step's return, hit rate vs 50%. `vol_forecast` (resolution `1d`, not from the signal log, per fitted symbol
    and pooled): metric `qlike_reduction` = 1 − Σ QLIKE(forecast) / Σ QLIKE(HV30 as the forecast) over the stored
    rolling origins (21-session targets), baseline 0, material ≥ 0.10, percentile interval of a bootstrap over
    30-day windows (≥ 5 windows), `horizon_minutes` 43200. `available` is true once any snapshot is logged or any
    forecast is fitted. Every stat also carries `hit_rate` (= value for rates), `avg_move` (mean |move| over the
    horizon) and `horizon_minutes`.
- **Markets** (SPEC §3 "Symbols and markets"): `SymbolRef`, `SymbolSummary` and profile peers carry `market` ("US" |
  "CA"), `exchange` ("TSX" | "TSXV" | null) and `currency` ("USD" | "CAD"); report and watchlist rows of a symbol carry
  `currency`. Universe reports take `market` (US default / CA / all; aggregates US / CA; US-only sources none, SPEC §7).
  `Earnings.unavailable` / `Dividends.unavailable` / `Fundamentals.unavailable`: why that data is missing for a
  Canadian listing (null otherwise);
  Canadian listings' earnings come from TMX Money, else Yahoo Finance (§12), so earnings reports take `market` too.
  The renderer labels money by currency (`src/lib/format.ts` MoneyStyle: C$; US$ where a view mixes currencies). A
  stock backtest takes symbols of one market (422 otherwise).
- Current IV30 (`SymbolSummary.iv30` / `iv30_asof`, `Volatility.iv30` / `iv30_asof`, report and peer IV30 columns):
  the latest value of the merged IV history (§6 "IV history semantics") and its date. IV rank / percentile are
  of that same value, and only when it is from the last session of the symbol's market — the latest date of that
  market's IV history — (else null: stale, never shown as today's).
- IV / HV (`SymbolSummary.iv_hv_ratio`, `Volatility.iv_hv_ratio`): that IV30 over the HV20 of the stored daily bars.
  Its richness `iv_hv_z` (also the reports' `ivhv_z` column, fmt `zscore`): (ratio − mean) / sample std of the daily
  IV30 / HV20 over the last 252 bar sessions with both values (analytics `vol.iv_hv_zscore`); null with `reason`
  below 60 such days.

## 6. Ingest API (written by the IBKR bridge; all POST except `wants`, Bearer auth, JSON, idempotent)

**Markets.** The bridge serves every market OptionLens follows (SPEC §3): US listings and Canadian ones (`RY.TO`,
`RCI.B.TO`, `XYZ.VN`). Every body names a symbol by its canonical form, so a Canadian chain, series or bar is stored
under the Canadian symbol and its Montréal Exchange contracts under the codes Questrade's chain has
(`RY.TO261218C00120000`, `sources/osi.py`): the two sources' chains of a symbol merge and "Chain precedence" decides.
Values are in the symbol's currency (CAD for Canadian symbols; nothing is converted or mixed), and every session rule
below (closing snapshots, the session of stats, after-hours fills, history up to the last completed session) uses the
calendar of the symbol's own market (TSX for Canadian symbols).

How the bridge names a symbol at IBKR (`electron/bridge/markets.ts`, the one place that knows; documented IBKR
conventions, **not verified against a live Gateway**):

| | US listing (`AAPL`, `BRK.B`) | Canadian listing (`RY.TO`, `RCI.B.TO`, `XYZ.VN`) |
|---|---|---|
| stock | `STK`, symbol with a space for share classes (`BRK B`), exchange `SMART`, `USD` | `STK`, the ticker with its dots (`RCI.B`, `AP.UN`), exchange `SMART`, primaryExchange `TSE` (`.TO`) / `VENTURE` (`.VN`), `CAD` |
| resolution | none (the contract as it is) | `reqContractDetails` once per symbol — the dotted ticker, then the spaced one (`RCI B`) when IBKR knows no such contract (error 200) — and from then on by the saved conId (`contract-cache/<SYMBOL>.json`); a listing IBKR does not know is left out for the run |
| options | `OPT` on `SMART` (OPRA), `USD`; the `SMART` rows of `reqSecDefOptParams` | `OPT` on `CDE` (Montréal Exchange), `CAD`, multiplier 100; the `CDE` rows of `reqSecDefOptParams` (all rows when it names no `CDE` row); when an expiry is listed under several trading classes, the class named like the ticker before its class / unit suffix (`RY`; `TECK` for `TECK.B`) |
| market-data groups | options: OPRA; stocks: not grouped (the symbol does not say which US exchange lists it) | stocks: TSX, TSX Venture; options: Montréal Exchange |

**Market-data permissions per group** (`electron/bridge/permissions.ts`). IBKR grants market data per exchange, so
the bridge keeps what an account may get per group and one market never holds up the other:
- the options feed state of "No OPRA" (§7) is kept per market (`bridge-options-feed.json` for the US,
  `bridge-options-feed-ca.json`): Canadian option quotes refused (354 / 10089 / 10090 / 10168) make the Canadian feed
  `delayed_only` — asked as delayed data in regular hours, not at all outside them — and leave US chains as they are;
- a refusal of stock data of the TSX or the TSX Venture (streaming: every contract of a stats batch refused; a
  historical request: error 162 "No market data permissions …") while nothing of that exchange was ever served in
  this run denies the exchange for 20 h: its queued stats, IV/HV, dividend-history and intraday work is dropped, none
  is queued, and its symbols leave the live fallback. Once the exchange served anything, a refusal is the symbol's
  own (the per-symbol denial of before). Option-bar history is one group per market in the same way;
- a chain whose underlying quote is refused is centred on the engine's reference price (below), so Montréal Exchange
  quotes do not need the TSX subscription.
Stats batches hold symbols of one market and exchange; the markets' chains and stats batches are queued in turns.
The log names every denial with IBKR's own error text and codes (`bridge: no market-data permission for TSX stocks
(no TSX subscription?); skipping them for 20 h (TWS 354: … (IBKR errors: 10089 ×40))`), the first data of a group
(`bridge: IBKR serves TSX stocks market data`), each listing resolved (`bridge: RY.TO is conId … at IBKR ("RY", TSE,
CAD)`) and the first chain of each market (`bridge: first Canadian options chain pushed: RY.TO, 180 contracts, 97%
quoted, options delayed, underlying real-time`).

Times are ISO-8601 with offset; dates `YYYY-MM-DD`; IV/percent as fractions; prices per share.

```
POST /api/ingest/chain
{ "source": "ibkr", "symbol": "AAPL", "fetched_at": "...",
  "final": false,                       // true = closing snapshot for session `session_date`
  "session_date": "2026-11-20",         // required when final
  "contracts_from_cache": false,        // optional (default false): the contract list is a saved one (§7)
  "contracts_listed_at": null,          // required when contracts_from_cache: when that list was listed
  "listed_expiries": ["2026-11-20", ...], // optional: every unexpired expiry IBKR lists (reqSecDefOptParams); null /
                                        // absent = not known (a saved contract list). Stored per (symbol, source):
                                        // the expiry pickers offer them all (§6 "Expiries")
  "expiry": null,                       // optional: the chain of this one expiry fetched on demand (§7): served for
                                        // that expiry only, never a metrics row or archive; not with `final`
  "underlying": { "price": 349.1, "bid": 349.0, "ask": 349.2, "open": ..., "high": ..., "low": ...,
                  "prev_close": ..., "volume": 123, "ts": "...",
                  "rth_close": 348.7 },             // final chains: regular-session close of session_date
                                                    // (daily TRADES bar, useRTH); optional, null if unknown
                  // "reference": true — optional (default false): `price` is the engine's reference price and `ts`
                  // its time, because TWS sent no underlying price (GET /api/ingest/reference-price, below)
  "contracts": [ { "expiry": "2026-12-18", "strike": 350.0, "right": "C",
                   "bid": 9.1, "ask": 9.3, "last": 9.2, "last_ts": "...",   // last_ts: when `last` traded (optional)
                   "volume": 812, "oi": 15321,
                   "iv": 0.251, "delta": 0.52, "gamma": 0.011, "theta": -0.12, "vega": 0.41 } ] }
→ 200 {"stored": n_contracts, "symbol": "AAPL"}
```
For `final` chains the engine uses `rth_close` (when given) as the underlying price of the snapshot: the
session's close in metrics, the archive's `underlying` and the moneyness reference. After 16:00 ET the live
`price` is an extended-hours trade and tick 9 is still the previous session's close, so neither is the
session's close. The bridge centres a closing chain's strikes on `rth_close` too. Greeks (`iv`, `delta`, ...)
are TWS's model values computed from the live underlying, i.e. possibly an after-hours price; the engine
stores them as sent.

**IV rule** (`analytics/iv_rule.py`, the one rule for every IV the engine shows or uses). A contract's IV is solved
(Black-Scholes, one vectorized solver: `analytics.bs.implied_vol_array`) from a price, against the underlying price
**at the time of that price**, with T measured from that same moment (calendar time to 16:00 ET on expiry):
- the price: a given one (the calculator's pinned price), else the quote's bid/ask midpoint when both are > 0, else
  its `last` when that trade is from the quote's session (`last_ts` at/after its 09:30 ET open; without `last_ts`, a
  volume > 0);
- the time: the quote's own — `OptionContract.quote_ts` (stored `option_latest.quote_ts`) when the option quote is
  older than the chain (Questrade's option quotes carry `delay` minutes: `fetched_at − delay`; the stock quote is
  real-time), else `fetched_at` during the session or the session's close for an evening / weekend snapshot;
- the underlying then (`services/underlying_at.py`): the close of the symbol's 1-minute bar of that minute (stored
  candles, stored live bars or the live bars not stored yet; else the latest bar within 5 minutes before), else the
  chain's own underlying quote (an after-hours snapshot: the session's stored daily close); the current price only
  for a real-time quote. It is stored with the row (`option_latest.quote_underlying`), so a later read solves the
  same IV.
- no IV (null, with the reason: `iv_rule.REASONS`) for a quoted zero bid against an ask, a price at/below intrinsic
  value or above the no-arbitrage bound, no underlying price at the quote's time, an expired contract. The source's
  own IV field is used only for a contract **without any price** (labelled with the source), never next to a price
  from another time.

Greeks are computed from the rule's IV at the same underlying and time (a source's greeks only with its fallback
IV). `r` comes from the rates table, `q` from the dividend-yield helper; `theo` is never computed. Every row says where
its values came from — `OptionRow.iv_source`: `"computed_mid"` | `"computed_last"` | the chain source (its fallback
IV, no price) | null; `OptionRow.greeks_source`: `"computed"` | the chain source | null — and the chain shows a
source's fallback IV in italics with an explanation (a missing IV shows the rule's reason). `OptionRow.last_ts` is the
last trade's time when the source gave it (a weekend `last` can be days old). Reconstructed archives (option-bars) are
labelled `computed_last` / `computed` the same way.

Where it applies: ingest (`analytics/computed_iv.fill_iv_greeks`, through `ChainArrays`), every `ChainArrays` read
(stored rows the rule already solved are kept; a source-labelled or legacy row is solved again from its stored
quote), the live hub (`services/live_iv.py`: each option patch's IV, greeks, `iv_source`, `quote_ts`,
`quote_underlying`), the calculator (below), the strategy screeners / trade ideas (each leg's IV solved from the price
it is entered at, natural or mid, so a row and the calculator at the same prices agree to the cent), the chain IV
column and greeks, ATM IV / term structure / skew / IV surface / event-vol estimate, gamma exposure and the portfolio
(the IV of the price a position is marked at).

IV metrics never mix layers silently. ATM IV per expiry (`ExpiryInfo.atm_iv`, term structure, implied moves,
strategy probabilities) is computed from one IV layer per expiry: the IVs solved from prices when they give one, else
the sources' fallback ones (`ExpiryInfo.atm_iv_computed` / `TermPoint.atm_iv_computed` = true for the former). The
chain-wide metrics of a session (IV30…IV360 constant-maturity interpolation, front ATM IV, 25-delta skews) use one
layer for the whole chain: the expiries with an ATM IV solved from prices when there is at least one, else the
fallback ones; the metrics row's `iv_computed` says which (null: no IV at all).

Server builds OSI codes, stores through the same pipeline as any other chain source (latest chain,
quote, today's metrics row; `final` also writes the end-of-day archive for `session_date`). Which source's chain
is the session's chain follows "Chain precedence" below. The bridge posts only contracts that got
data, and sends `final: true` only when at least 95% of the contracts it requested were quoted; a less
complete closing chain is posted with `final: false` (live chain only, never archived) and retried later.

```
POST /api/ingest/no-options                // IBKR lists no options for the symbol (reqSecDefOptParams
{ "source": "ibkr", "symbol": "DELL" }    // returned no parameters / no future expiries)
→ 200 {"symbol": "DELL", "optionable": false}   // 404 for unknown symbols. The bridge's answer (§5 Listed
                                                // options: optionable false once every serving source answered
                                                // "none", else null). A later chain push sets it true again;
                                                // stored data is kept. Such symbols leave the bridge's chain
                                                // universe (opening one still asks the bridge, §7)
GET /api/ingest/reference-price/{symbol}   // Reference price: the engine's own current price (its newest stored
→ 200 {"symbol": "XSP", "price": 700.49,  // quote, else its latest daily close) for a chain whose underlying TWS
       "ts": "...", "source": "ibkr"}     // sent no price for (no market-data subscription for it, e.g. a CBOE
                                          // index); 404 when none is stored. The bridge centres the strike band
                                          // on it and posts the chain with `underlying.reference: true` (`price`
                                          // = that price, `ts` = its time) and `delayed: true`; the engine uses it
                                          // as the chain's underlying (IVs, moneyness) and stores it as the quote
                                          // only when none is stored.
POST /api/ingest/iv-history
{ "source": "ibkr", "symbol": "AAPL", "kind": "iv30",   // IBKR OPTION_IMPLIED_VOLATILITY daily close
  "bars": [ { "date": "2025-11-20", "value": 0.243 }, ... ] }
→ 200 {"stored": n}
POST /api/ingest/hv-history   (same shape, kind "hv30": IBKR HISTORICAL_VOLATILITY)     → 200
POST /api/ingest/index-bars               // IBKR daily TRADES bars of an IND contract (an index has no bid/ask)
{ "source": "ibkr", "symbol": "VIX", "bars": [ {"date": "...", "open":..,"high":..,"low":..,"close":..} ] }
→ 200 {"stored": n}   // SPX, NDX, RUT, XSP: stored as the index's daily bars (the one bar series every price,
                      // return, range, HV and chart computation of a symbol reads); VIX family: market series
POST /api/ingest/quotes
{ "source": "ibkr", "quotes": [ { "symbol": "VIX", "price": 27.8, "change": 3.26, "change_pct": 0.1327,
  "ts": "...",
  "bid": .., "ask": .., "open": .., "high": .., "low": .., "prev_close": .., "volume": .. } ] }   // optional
→ 200 {"stored": n}   // field-wise upsert: fields sent replace the stored quote's, others are kept
POST /api/ingest/heartbeat
{ "client": "optionlens-mac 0.1.0", "ibkr_connected": true, "account_type": "live"|"paper"|null,
  "farms": { "market_data": "ok", "historical": "ok", "sec_def": "down" } | null,   // optional; per farm
                       // "ok" | "inactive" | "connecting" | "down" | "unknown", as the Gateway reports them (§7)
  "options_subscription": "unknown" | "realtime" | "delayed_only" }               // optional (§7 "No OPRA")
→ 200 {"server_time": "..."}
```

```
POST /api/ingest/underlying-stats          // universe-wide per-underlying option stats (IBKR generic ticks
                                           // 100 option volume, 101 option OI, 104 HV, 106 IV on the stock)
{ "source": "ibkr", "session_date": "2026-11-20", "ts": "...",
  "stats": [ { "symbol": "AAPL", "price": 349.1, "change_pct": -0.0098, "volume": 4.1e7,
               "call_volume": 338000, "put_volume": 251000, "call_oi": 2960000, "put_oi": 2730000,
               "iv30": 0.251, "hv30": 0.27 } ] }
→ 200 {"stored": n}   // fills that session's metrics row fields where no chain-derived value exists
                      // (chain-derived values for the same session win); iv30 also feeds IV history.
                      // One push holds symbols of one market (400 otherwise); session_date must be that
                      // market's session of ts (400 otherwise, e.g. a fill queued before the open and sent
                      // after it); ts at/after 20:00 ET of session_date = after-hours fill
POST /api/ingest/option-bars               // historical daily bars of individual contracts (gap catch-up)
{ "source": "ibkr", "symbol": "AAPL",
  "bars": [ { "expiry": "2026-12-18", "strike": 350.0, "right": "C", "date": "2026-11-19",
              "open": .., "high": .., "low": .., "close": 9.2, "volume": 812 } ] }
→ 200 {"stored": n}   // stored as end-of-day rows with source "reconstructed" (bid/ask/oi null, IV and delta
                      // computed server-side from close + underlying close); never overwrite real rows.
                      // Pushes add to the session's reconstructed archive (same contract = replaced):
                      // the bridge pushes contract by contract
POST /api/ingest/refresh-result            // an on-demand refresh's state (§7): "pending" when the bridge accepted it,
{ "source": "ibkr", "symbol": "DELL",      // then its outcome: "refreshed" | "fresh" | "no-options" | "unavailable" |
  "status": "unavailable",                 // "failed" (RefreshResult)
  "message": "IBKR's contract server is unavailable; …", "waiting_for": "contract-server" }   // both optional
→ 200 RefreshStatus (§7)
GET /api/ingest/live-wants                 // the symbols on screen to snapshot now (§9): only while the bridge is
→ 200 {"symbols": ["AAPL", ...], "interval_s": 5,  // the live fallback (Questrade unavailable), else []. The bridge
       "positions": true,                  // polls it every 5 s while connected (and before each wants poll) and
       "options_open": {"US": true, "CA": true}}  // runs one "live" task at a time
                                           // (a weighted share of TWS time, weight 6; never pre-empts), posting the
                                           // quotes to /api/ingest/quotes as the stats pass does. `positions`: the
                                           // engine wants the IBKR positions feed (§11: "Show my positions" for IBKR).
                                           // `options_open`: per market, whether its listed options trade now (the
                                           // engine's session definition, analytics/sessions.py): the bridge's only
                                           // notion of session hours (a market not named: closed)
POST /api/ingest/positions                 // the IBKR accounts' positions, read-only (§11)
{ "source": "ibkr", "fetched_at": "...",
  "positions": [ { "account": "U1234567", "sec_type": "STK" | "OPT" | ..., "symbol": "AAPL", "currency": "USD",
                   "qty": 100, "avg_cost": 182.5,            // as TWS reports it: per share (STK), per contract (OPT)
                   "multiplier": 100, "expiry": "2026-12-18", "strike": 350, "right": "C",   // options
                   "trading_class": "AAPL", "con_id": 265598,
                   "exchange": "NASDAQ" } ],                 // optional: the exchange TWS names (a stock's venue)
  "accounts": [ { "account": "U1234567", "currency": "USD",          // the account's base currency
                  "net_liquidation": 50000, "cash": 10000, "buying_power": 80000 } ],
  "fx": [ { "currency": "CAD", "base": "USD", "rate": 0.72 } ] }    // 1 CAD = 0.72 USD ($LEDGER ExchangeRate)
→ 200 {"stored": n_positions, "accounts": n, "ignored": false}      // ignored: true (nothing kept) while "Show my
                                                                   // positions" is off for IBKR. Replaces the previous
                                                                   // push; kept in memory only, never on disk
POST /api/ingest/ack-wants                 // the bridge accepted (queued) these wants
{ "kind": "option_bars", "items": [ { "symbol": "AAPL", "sessions": ["2026-11-18"] } ] }
→ 200 {"recorded": n_session_symbol_pairs}
```
Only accepted `option_bars` offers count: GET wants records nothing. A (session, symbol) is offered while it has
no archive or only a reconstructed (possibly partial) one, until it was accepted 3 times, and again only 6 h
after an accepted offer. The bridge keeps an accepted plan until every contract of it is done (per-contract
attempt ledger), so a reconnect or restart resumes it without repeating finished contracts.

**`delayed` flag.** `/api/ingest/chain`, `/api/ingest/quotes` and `/api/ingest/underlying-stats` bodies carry a
top-level boolean `delayed` (always present): true when at least one value in the push came from IBKR delayed
data (no real-time subscription for that contract class; the bridge uses reqMarketDataType(4), so subscribed
classes stay real-time). Unknown values are sent as null, never 0 (delayed data often lacks generic ticks
100/101/104/106, so call/put volume, OI, iv30 and hv30 may be null). The engine stores the flag with the data and
exposes it as `delayed: boolean` on `Quote` and `Chain` JSON so the UI can badge delayed data.

`GET /api/ingest/wants` → what the server would like the bridge to fetch now (the bridge polls it every
5 min while connected, and immediately after connecting). **Version 2**: `underlying_stats`, `chain_universe` and
`eod_chains` are lists with one plan per market (`market`: "US" | "CA"), each on its market's calendar — on a US-only
holiday the Canadian plans are a live session while the US ones are an after-hours fill of the day before; on an
early close each market's closing window starts at its own close + 20 min. (Version 1 gave one object each, US only;
the bridge reads a single object as one plan.) The flat lists (`iv_history`, `hv_history`, `dividend_history`,
`option_bars`) hold symbols of both markets, each judged by its own market's sessions. The bridge runs one task at a time, always
within IBKR pacing: on-demand refreshes (user-triggered) first — they even run between the market-data
batches of a longer task, and a running historical request (IV/HV history, index bars, option bars) is
aborted and re-queued (no attempt used) so the refresh does not wait behind a long download — and every other kind gets a weighted share of TWS time (eod_chains 8,
chain_universe 4, underlying_stats 3, index quotes/bars 2, option_bars 1, iv_history 1), so each kind with
work makes progress in every cycle (dividend_history 2, between option_bars and iv_history in tie-breaks).
```
{ "version": 2,
  "iv_history": [ {"symbol": "AAPL", "from": "2016-01-01"}, {"symbol": "RY.TO", "from": "2016-01-01"} ],   // IV30 series to fetch (see below)
  "hv_history": [ {"symbol": "AAPL", "from": "2026-11-20"} ],   // HV30 series, same rule per series
  "history_symbols": 836,                                       // symbols kept (wanted or already current)
  "underlying_stats": [ { "market": "US", "session_date": "2026-11-20", "symbols": ["AAPL", ...], "max_age_s": 1800 },
                        { "market": "CA", "session_date": "2026-11-20", "symbols": ["RY.TO", ...], "max_age_s": 1800 } ],
                                                                // the market's universe, its open-20:00 ET, pushed
                                                                // with session_date; else an after-hours fill
                                                                // (below) with "as_of_session"
  "chain_universe": [ { "market": "US", "symbols": ["AAPL", ...], "max_age_s": 3600,   // watchlists + most liquid N
                        "expiries": 6, "moneyness": 0.20, "monthlies": true }, // (config, default 150, over both markets)
                      { "market": "CA", "symbols": ["RY.TO"], ... } ],     // + recently opened symbols; 09:00-20:00
                                                                // ET on the market's trading days; else an
                                                                // after-hours fill (below) with "as_of_session"
  "eod_chains": [ { "market": "US", "session_date": "2026-11-20", "symbols": ["AAPL", ...], "not_before": "...", "deadline": "..." },
                  { "market": "CA", "session_date": "2026-11-20", "symbols": ["RY.TO"], "not_before": "...", "deadline": "..." } ],
                                                                // the market's chain-universe symbols (US: + the
                                                                // indices SPX, NDX, RUT, XSP) after its close+20m
                                                                // until 20:00 ET
  "option_bars": [ {"symbol": "AAPL", "sessions": ["2026-11-18"], "expiries": 6, "moneyness": 0.15} ],
                                                                // sessions without a real end-of-day archive
                                                                // (see ack-wants)
  "index_symbols": ["VIX", "VIX9D", "VIX3M", "VIX6M"],                // quotes
  "index_bars": [ {"symbol": "SPX", "from": "2016-11-21"} ],            // daily history of SPX, NDX, RUT, XSP and
                                                                // the VIX family: 10 years when missing, else from
                                                                // the day after the last stored bar
  "dividend_history": [ {"symbol": "KO", "from": "2016-11-01"} ],     // daily adjusted + raw closes (§ Dividends)
  "monthly_expiries": { "US": ["2026-12-18", ..., "2027-06-17", ...], "CA": [...] },   // standard monthly expiry
                                                                // dates within a year per market (§ Expiries): a plan
                                                                // with "monthlies": true (and closing / on-demand
                                                                // chains) adds those IBKR lists
  "chains_on_demand_max_age_s": 120 }
```
**Dividends** (every listing; Nasdaq has per-symbol histories for Nasdaq listings only, none for Canadian ones, whose
histories come from TMX Money: §12.2). Four sources, merged per (symbol, ex-date) on read (`repo/dividends.py`):
**Nasdaq** (calendar + histories, table `dividends`) when it has the row, else **TMX Money** (`tmx`, Canadian
listings), else **IBKR-derived** (`ibkr-adjusted`), else **Questrade's current dividend** (`questrade`); the merged row takes
its missing pay / record / declared dates from the other sources, and `discrepancy` is true when the sources' amounts
for the ex-date differ by more than $0.01. Every dividend consumer reads the merged set (`Dividends.history[].source` /
`discrepancy`, the dividend calendar, future ex-dates, announcements, increases, best dividends, capture, REITs, the
screeners' yield, the event lists and the trailing yield used as q in Black-Scholes). Specials (≥ 2.5 × the usual
payment, or typed so) are flagged as before, whatever the source.
`dividend_history` lists the universe and watchlist stocks / ETFs never fetched (from 10 years back) or last fetched 7
days ago (from 10 days before the last close the fetch covered); the bridge runs one task per symbol (job kind
`dividend-history`: after on-demand / closing chains, before the IV backfill; weight 2) of two paced daily-bar requests
— whatToShow `ADJUSTED_LAST` and `TRADES`, 1 day bars, useRTH, duration up to 10 Y — and pushes the closes:
```
POST /api/ingest/dividend-history
{ "source": "ibkr", "symbol": "KO", "adjusted": [ {"date": "2026-11-18", "close": 59.49} ],
                                    "trades":   [ {"date": "2026-11-18", "close": 60.0} ] }
→ 200 {"stored": n_dividends, "symbol": "KO"}
```
IBKR adjusts with the CRSP method: on each ex-date t every earlier close is multiplied by f = 1 − D / C(t−1), C the raw
close. So the ratio r = adjusted / raw is constant between ex-dates and steps up at t by r(t−1) / r(t) = f, and the
engine derives **D(t) = C(t−1) · (1 − r(t−1) / r(t))** (`analytics.dividends.from_adjusted_closes`). Both series are
split-adjusted, so splits cancel and amounts are in today's shares; steps under $0.001, within the rounding of a
cent-rounded adjusted series, the wrong way, or removing 25% of the price or more (a split one series lacks) are
ignored. The derived rows replace what an earlier fetch derived over the same span; the fetch is recorded also when
nothing was paid. Backfill: ~1,150 universe symbols × 2 requests at the historical pacer's ≥ 1 s spacing (plus IBKR's
answer time, ~1–2 s for 10 years of daily bars), sharing TWS with the IV/HV backfill — roughly 1.5–3 hours on the
first connection, minutes a week afterwards.
Questrade's current dividend (`dividend`: one payment, see §8) with `exDate` / `dividendDate` is stored once per
symbol per day with the reference snapshot.

**After-hours fills.** Outside those hours (evening, weekend, weekday before the open; per market, so also on a
day only the other market trades) the engine asks for the market's current
session's data (`session_date`: its last completed session) when it is missing — so a first launch on a weekend
populates the universe reports, dashboard, IV rankings and screeners instead of waiting for Monday:
```
"underlying_stats": [ { "market": "US", "session_date": "2026-11-20", "symbols": [...], "max_age_s": 21600, "as_of_session": "2026-11-20" }, ... ],
     // when > 20% of the market's universe has no metrics row for as_of_session: those symbols (else [])
"chain_universe": [ { "market": "US", "symbols": [...], "max_age_s": 21600, "expiries": 6, "moneyness": 0.20, "as_of_session": "2026-11-20" }, ... ],
     // the market's chain-universe symbols without a chain fetched since as_of_session's open
```
Symbols come in fill order: watchlists, recently opened, most liquid (stored option volume), the rest. `max_age_s`
6 h: a fill is pushed once; a symbol IBKR sent nothing for is asked again 6 h later. The bridge runs them on its
normal scheduler (on-demand still first) right after connecting, the stats pass before the chains (it takes a few
minutes for the whole universe, and its option volumes rank the chain universe): it asks for the chains again once
no stats work is left (a market in its live session is not held back by the other market's fill). The session-wide market data type 4 (delayed-frozen) makes TWS answer with the session's
frozen values; generic ticks 100/101/104/106 are often absent then and are posted as null (never 0) — current IV30
then comes from the IV history (§5). The stats push uses `session_date` = `as_of_session`. The bridge status reports
`populate: {sessionDate, done, total}` ("Populating last session's data: 340/1145" in Settings, Status and empty
views) while a fill runs.

Precedence of one session's `metrics_daily` row (jobs/chains.py), with `after_hours` = the row is a fill:
- the session's own data — chains fetched before close + 20 min or a closing snapshot (`final`), stats with `ts`
  before 20:00 ET — replaces a fill, and among itself follows "Chain precedence" below (chain-derived values win
  over stats);
- a fill (a non-final chain fetched later, stats with `ts` at/after 20:00 ET) only creates the row of a session
  that has none, or refreshes an earlier fill; it never touches a row of the session's own data, not even its
  NULL fields. Its close, change and volume come from the session's stored daily bar when there is one (a
  frozen stock price can be an extended-hours trade);
- `option_latest` and `quotes_latest` always hold the newest data (`after_hours` on Chain / Quote says when it
  was collected); `option_eod` (the archive) is written only from a closing snapshot (`final`), never from a fill.

**Expiries** (analytics/expiries.py). A chain — swept, closing, or a symbol's on-demand refresh — covers the first 8
listed expiries (IBKR's chain universe: 6) within ±25% of spot (universe: ±20%), plus, for the deep symbols, every
listed standard monthly within a year (third Friday, or the trading day before when it is a holiday, e.g. Thursday
2027-06-17 for Juneteenth; Montréal Exchange monthlies on the TSX calendar). Deep symbols (jobs/bridge_plan.py
`deep_symbols`): watchlists, symbols opened in the last 7 days and the most liquid `chain_universe_size` (150) by stored
option volume — IBKR's chain universe, the same set for Questrade. The bridge gets the monthly dates from the engine
(`wants.monthly_expiries`, one list per market; a plan with `monthlies: true` adds them), so one calendar decides.
Every chain reports every expiry its source lists (`listed_expiries`, stored in `option_expiries`); any other listed
expiry is fetched on demand when the user picks it (§7), with a strike band widened by time to expiry:
±max(25%, 2.5·σ·√T), σ the ATM IV of the nearest stored expiry (else the symbol's IV30), at most ±90%.
The served chain is kept per expiry: a chain replaces the rows of the expiries it covers; the symbol's other stored
expiries stay served while they were fetched in the same session (on/after its New York day), older ones and expired
ones are dropped. So a far expiry fetched on demand, or a monthly one source swept and the other did not, stays until
the next session's first chain. Cost (measured on the real AAPL chain of 2026-11-19, ±25%): the first 8 expiries are
714 contracts, the monthlies within a year add 8 expiries and 430 contracts (+60%); over ~170 deep symbols (index ETFs
like SPY / QQQ add ~4,000 each) that is ~125,000 more `option_latest` rows (replaced, not accumulating) and ~125,000
more `option_eod` rows per trading day, ~38 bytes each in DuckDB: ~5 MB a day, ~1.2 GB a year. Questrade: no extra
call (the monthlies are more filters in the same `markets/quotes/options` request); IBKR: more contracts to quote per
deep chain (closing chains still fit their window). The rest of the universe keeps its first 8 expiries.

**Chain precedence** (jobs/precedence.py). IBKR and Questrade are equal sources: whichever chain is better is used, no
source is preferred. A chain is compared with the served rows of the expiries it covers. One rule decides the served chain (`option_latest`, what every chain endpoint reads), the session's
metrics row (within one tier: own data / fills) and its archive (`option_eod`). A chain of a later session always
replaces the served one. Within one session, two non-final chains fetched more than 15 min apart are not the same
snapshot: the fresher one wins. Otherwise: (1) a closing snapshot (`final`) beats a chain that is not one; (2)
real-time data beats delayed or unknown (`delayed`); (3) more quoted contracts — an ask > 0 and some bid, OI or volume,
i.e. the rows the archive keeps — wins; (4) the fresher fetch wins. The same chain stored again (same source and fetch
time) replaces itself. Stored for the rule: `option_latest.final`, `metrics_daily.chain_final` / `chain_quoted` /
`chain_fetched_at`, `option_eod.delayed` / `fetched_at` (rows from before a column existed count as unknown: intraday,
not real-time, fetched long ago). A reconstructed archive never replaces a real one. Every row keeps its `source`.
`quotes_latest` holds the newest quote whatever chain is served. `eod_chains` (wants) leaves out a session's symbols
whose archive is real-time (an IBKR closing chain could win only with more quoted contracts) and those a healthy
server-side source covers ("Splitting chain work" below).

**IV across sources.** The IV rule's fallback (a contract without any price) may come from another source: a contract
without a price nor a source IV takes the IV (and the greeks, when it has none) that another source sent for the same
contract in the same session (the served chain, fetched since the session's open), keeping that source's
`iv_source` / `greeks_source`. And when a chain loses to the served one of the same session, the served chain takes
the losing chain's source IVs (with its source greeks, when it has them) for its contracts without an IV; its metrics
row and archive are rebuilt from it where they hold that chain. An IV solved from a price is never replaced.

**Splitting chain work** (jobs/bridge_plan.py `for_bridge`). While a server-side source (Questrade) is healthy —
connected, not needing attention (§8 "Errors"), and not failing (more than half of its last 50 fetches failed,
jobs/source_health.py) — it sweeps the whole universe itself, so `chain_universe` (also its after-hours fill) and
`eod_chains` ask the bridge only for the symbols that source did not cover: its last attempt for the symbol failed, or
it does not list the symbol (a symbol it was not asked yet counts as covered). IV/HV history, dividend history, underlying
stats, index quotes / bars and option-bar catch-up stay the bridge's: only IBKR provides them. When Questrade is unavailable or
failing, the wants give the bridge the full lists again at the next poll.

The underlying-stats pass also posts each stock's quote (last or mid, bid/ask, open/high/low, previous close,
volume) to `/api/ingest/quotes` from the same streams. Without a quote of the latest session (none pushed,
weekends, no chain), `SymbolSummary.quote` and the universe tables (`price`, `volume`, OHLC, change) show the
latest daily bar: its close, OHLC and volume and the change vs the previous close, with `source` the bars'
source (`"nasdaq"`, `"ibkr"` for the cash indices) and `ts` that session's close.

The cash indices' daily bars are IBKR's pushes and the EOD job's closing quotes. The daily `prices_backfill` job fills the
sessions of the last year that have no bar, or one without a usable open, high, low or close, from Questrade's daily
candles when Questrade is connected (jobs/prices.py `repair_indices`); every other stored bar is kept.

Coverage: without Questrade there is no free, licensed source of full option chains for the whole universe that
this user can use (CBOE's website feed is blocked and not licensed for collection; Alpaca does not serve Canadian
residents): chains then come from the bridge for the chain universe only. With Questrade connected (§8) the engine
sweeps the whole universe itself. Reports that need full chains (strategy screeners, option screener, OI changes,
large volume contracts) cover the symbols with a stored chain; their `notes` say so. Universe-level reports (unusual volume,
IV rankings, put/call, broad view) use underlying-stats for every symbol.

History wants: a series (IV30 or HV30, each on its own) is wanted from 10 years back only when the symbol has no
backfilled history of it — none, or one spanning under 30 days; the IV30 values that underlying-stats pushes add
to the history are single days (stored with source `<source>:stats`) and never count as one. A backfilled series
is wanted from the day after its last point when that predates the last completed session, and not at all when
current. The bridge shows IV/HV backfill progress over all `history_symbols` (two series each): series already
current, or attempted within the last 20 h, count as done, so a restart or update does not reset the count.

IV history semantics: values ingested via `/api/ingest/iv-history` populate a per-symbol daily IV30
series used for IV rank/percentile, vol history charts and the model-pricing IV proxy, wherever the
server's own collected IV30 for that date is missing (collected values win; both are kept, tagged by source).

## 7. Client-triggered refresh

**One refresh round from every connected source** (services/refresh.py). When the user opens a symbol page (or clicks
Retry) the renderer calls `POST /api/symbol/{sym}/refresh`: the engine starts a round, fetches its own connected
sources (Questrade) in the background, and marks IBKR pending while the bridge's heartbeat says it is connected. The
renderer then asks the bridge (renderer → main) for the IBKR chain; the bridge reports `pending` and then its outcome
to the same round (`POST /api/ingest/refresh-result`). Each chain is stored as it arrives, so the first one is served at
once and a better second one replaces it (§6 "Chain precedence"). A round still pending is joined, not repeated; a
source that delivered within 2 min is not asked again; an IBKR attempt without a report after 5 min counts as failed.
A source that is set up but unusable (e.g. Questrade needing attention) is listed as failed with its reason, without a
call; a source not set up is not listed. Chain endpoints themselves fetch nothing (they record the visit).

**One expiry.** `POST /api/symbol/{sym}/refresh?expiry=YYYY-MM-DD` starts a round of one listed expiry (BadRequest for
an expiry no source lists and none stored): each server-side source fetches that expiry alone (Questrade: one
`markets/quotes/options` filter, paced by the rate gate like every call) with the expiry's strike band (§6 "Expiries",
the round's `moneyness`), and the renderer asks the bridge for the same expiry and band
(`refreshSymbol(sym, {expiry, moneyness})`, queued like any on-demand refresh, reported to that round with `expiry` in
`POST /api/ingest/refresh-result`; an expiry IBKR does not list is `unavailable`, never "no options"). The chain is stored
for that expiry only (jobs/chains.py `store_expiry_chain`: precedence against that expiry's served rows; no metrics row,
no archive). Rounds of a symbol and of each of its expiries are separate. The app starts one when the user picks an
expiry with `stored: false` (a pill, "More expiries", the GEX and calculator expiry selects): the pick is applied once a
source delivered ("Jun 16 ’28: Fetching chain (Questrade)…" meanwhile); a link to such an expiry shows "Fetching
AAPL’s 2028-06-16 option chain…" in place of the view.

`GET /api/symbol/{sym}/refresh[?expiry=]` (and the POST's answer) → `RefreshStatus` (types.ts):
`{ symbol, expiry, moneyness, started_at, pending, sources: [{ name: "ibkr" | "questrade", state: "pending" | "ok" | "no_options" |
"unavailable" | "failed", message, waiting_for, reason, at }], served: { source, fetched_at, delayed } | null }`
(`reason`: the short form of a failure, e.g. "403 code 1016 (missing market-data permission)"). The renderer polls it
every 1.5 s while a source is pending and reloads the page each time a source delivered. The wording is source-neutral:
"Fetching chain (IBKR, Questrade)…", then the served chain's source badge; a source is named only when it is the one with
a problem and no other source delivered ("IBKR contract server unavailable; Questrade: missing market-data
permission").

The on-demand refresh (US and Canadian symbols alike) runs at any time, also outside market hours and on weekends: the bridge requests
market data type 4 (delayed-frozen), so TWS answers with the last values of the session. Its result
(`RefreshResult`, electron/shared/api.ts, also reported to the round) is `refreshed` / `fresh` / `no-options` (IBKR lists no options:
the bridge POSTed `/api/ingest/no-options`) / `unavailable` (bridge off, not connected or paused; asked again
when the bridge connects while the page is open) / `failed`. After `refreshed` or `no-options` the page reloads.

Chain fetch details (bridge): the first 8 expiries listed by `reqSecDefOptParams` (underlying symbol, futFopExchange
"", secType STK/IND, the underlying's conId; the rows of the market's option exchange: SMART, or CDE for a Canadian
symbol, §6 "Markets") plus the market's listed monthlies within a year (§6 "Expiries"), strikes within ±25% of spot;
every listed expiry goes with the chain (`listed_expiries`). The option parameters are kept
per underlying for the New York day; an answer without rows (the end message alone) means IBKR lists no options
(`no-options`, at once). When TWS does not answer within 60 s the request is sent once more with a 120 s wait. Every
listed contract of every picked expiry is posted, those TWS sent nothing for with null fields (shown as "no quote"); an
expiry whose contract list TWS did not deliver is skipped, not fatal. The bridge status names the gaps of the last chain
("Incomplete IBKR chain for DELL: 62% of contracts quoted; no quotes for 2026-11-27; no contracts from IBKR for …").
Frozen / weekend quotes: an ask ≤ 0 is no quote, a 0 bid counts only against a real ask (−1 is always no quote).
`contracts[].last_ts` is the time of the last trade (ticks 45 / 88) when TWS sends it.

**IBKR server farms.** IB Gateway reports its connections to IBKR's server farms as connection-level messages
(reqId −1; @stoqey/ib emits them as `info` events): 2104/2103 market data OK/broken, 2108 market data inactive,
2119 connecting, 2106/2105 HMDS (historical) OK/broken, 2107 HMDS inactive, 2158/2157 sec-def OK/broken (the farm
is taken from the message text where it names one). The bridge keeps each farm's state (worst of its servers) in its
status (`farms`, Settings / Status: "IBKR servers") and the heartbeat. The sec-def farm answers contract details and
option parameters; on weekends IBKR often takes it down for maintenance while market data and HMDS keep working.

**Saved contract lists.** After each resolution the bridge saves, per underlying (in the app's data dir,
`contract-cache/<SYMBOL>.json`): the underlying's conId, the option parameters (expiries, trading classes, multipliers,
strikes) and, per expiry, the resolved option contracts (conId, expiry, strike, right, trading class) with when they
were fetched. While the sec-def farm is reported broken or connecting, or for 15 min after a contract request went
unanswered (then the next request is the one probe), the bridge asks IBKR for no contract definitions: a chain is built
from the saved list when it is at most 7 days old (expired expiries dropped; expiries listed since then are missing)
and its quotes are requested by conId on the market's option exchange (SMART / CDE; the market-data farm serves them). Such a push carries
`contracts_from_cache: true`. Without a usable saved list, chain work (universe, closing chains, option-bar catch-up)
is parked — not failed, not retried — until the Gateway reports the sec-def farm OK (2158) or the 15 min probe time;
an on-demand refresh answers `unavailable` with `waitingFor: "contract-server"` ("IBKR's contract server is
unavailable; will fetch automatically when it's back") and the page asks again once the bridge reports
`contractsAvailable`. Settings / Status: "IBKR sec-def server: unavailable since 18:42 (often weekend maintenance) —
chains use saved contract lists".

**No OPRA (US options delayed only).** Without an OPRA subscription TWS sends delayed option quotes during the regular
session but refuses delayed-frozen option data outside it (354 on a weekend). After a 354 / 10089 / 10090 / 10168 on
option quotes the bridge records `options_subscription: "delayed_only"` (persisted, `bridge-options-feed.json`; the
state is kept per market, §6 "Market-data permissions per group": the heartbeat and `optionsSubscription` report the
US one, the Canadian one shows as a status note "Canadian options: delayed only (no Montréal Exchange subscription)"). Then,
outside 09:30–16:00 ET (and on a day even delayed option data was refused, e.g. a holiday), no option market data is
requested: closing and universe chains are not queued, and an on-demand refresh answers `unavailable` with
`waitingFor: "market-hours"` ("Option quotes update during market hours (no real-time options subscription); showing
the last stored chain"; a neutral chip, not a failure). During the session option quotes are requested as delayed data
(market data type 3); the day's first option request is a probe with type 4, and real-time option quotes end the mode
(`realtime`). Stock-side work (underlying stats, quotes, IV/HV history, index bars) is unaffected. Settings / Status:
"US options: delayed only (no OPRA subscription)".

## 8. Questrade (server-side chain source)

The engine fetches option chains and underlying quotes itself from the user's Questrade account
(`engine/optionlens/sources/questrade/`), next to or instead of the IBKR bridge. Off until the user pastes a token.

**Verified in Questrade's API documentation** (questrade.com/api/documentation, read 2026-11-22):
- *Getting started / Security*: a personal app is registered in the API Centre; "New manual authorization" →
  "Generate new token" gives a refresh token. It is redeemed at `https://login.questrade.com/oauth2/token` with
  `grant_type=refresh_token&refresh_token=…` (the Security page shows a POST with a form body; the engine sends the
  token that way, never in a URL). The answer has `access_token`, `token_type` "Bearer", `expires_in` (samples: 300
  and 1800 s), a new `refresh_token` and `api_server` (samples with and without a trailing `/v1`); calls go to
  `<api_server>/v1/...` with `Authorization: Bearer`. API Centre → Revoke (or `oauth2/revoke`) cancels a token.
- *Rate limiting*: market data calls (`markets`, `markets/quotes/:id`, `markets/candles/:id`, `symbols/:id`,
  `symbols/:id/options`) allow 20 requests/s and 15,000/h (account calls 30/s, 30,000/h). Limited responses carry
  `X-RateLimit-Remaining` (requests left against the current limit) and `X-RateLimit-Reset` (Unix time it expires);
  over the limit: HTTP 429 (error code 1006) with the same headers.
- *Error handling*: `{"code", "message"}`; the full table is in `sources/questrade/errors.py` (404 1001 invalid
  endpoint, 400 1002-1004, 413 1005, 429 1006 rate limit, 500 1007-1009, 502 1010, 503 1011, 405 1012, 400 1013,
  401 1014 missing authorization header, 400 1015 malformed authorization header, 403 1016 "Request is out-of-allowed
  OAuth scopes", 401 1017 access token invalid, 404 1018 account / 1019 symbol / 1020 order not found, 500 1021).
- *symbols/search* (`prefix`) → symbols (`symbol`, `symbolId`, `securityType` Stock/Option/Index/…, `listingExchange`,
  `currency`); *symbols/:id* → `prevDayClosePrice`, `hasOptions`, …; *symbols/:id/options* → per expiry
  (`expiryDate`) per root (`optionRoot`, `multiplier`) per strike (`strikePrice`, `callSymbolId`, `putSymbolId`);
  *markets/quotes?ids=* → Level 1 quotes (`bidPrice`, `askPrice`, `lastTradePrice`, `lastTradePriceTrHrs` = last
  regular-hours trade, `volume`, open/high/low, `delay`, `isHalted`); *markets/quotes/options* (POST) → per option
  `bidPrice`, `askPrice`, `lastTradePrice`, `lastTradeTime`, `volume`, `openInterest`, `volatility` (sample
  52.374257: percent), `delta`, `gamma`, `theta`, `vega`, `rho`, `delay` ("how much is data delayed"). Request body:
  `filters` [{`underlyingId`, `expiryDate` (both required), `optionType`, `minstrikePrice`, `maxstrikePrice`}] — "if
  you need multiple expiries, specify multiple filters" — and/or option ids.
- *Real-time vs delayed*: "Questrade user needs to be subscribed to a real-time data package, to receive market
  quotes in real-time, otherwise call to get quote is considered snap quote and limit per market can be quickly
  reached … the response will return delayed data. (Please check "delay" parameter in response always)".
- Some field tables and samples disagree (search results under `symbols` / `symbol`; chain under `options` /
  `symbols`, root under `optionRoot` / `root`; option quotes under `optionQuotes` / `quotes`): the engine reads both,
  and `optionChain` for the chain. Not stated in the docs, so not relied on: the refresh token's lifetime and
  single use (each redemption returns a new token and the engine always switches to it; reportedly an unused token
  lapses after about 7 days, hence a daily keep-alive refresh), theta / vega units (stored as sent, like IBKR's), and
  index symbology (an `Index` search result whose name before any `.` suffix is the symbol, e.g. SPX; untested
  against the live API).

**Errors** (errors.py, client.py). Every failed call is a `QuestradeError` with a class and a grouping reason
("403 code 1016 (missing market-data permission)"):
- *auth / permission*: codes 1014-1017, or HTTP 401 (after the one token refresh) / 403 without a code. Every further
  call would fail the
  same way, so the source **needs attention** at once (circuit breaker): state `needs_attention` (persisted with the
  token), the running sweep or refresh stops asking (at most the calls already in flight), nothing is retried, and no
  Questrade job runs — sweeps, fills, on-demand refreshes, the keep-alive — until a new token is saved. The detail says
  what to do; for 1016: "Your Questrade app lacks the 'Retrieve delayed and real-time market data' permission. In
  Questrade's API Centre enable it for your personal app, generate a new manual token, and paste it here." Meanwhile the
  bridge's chain work resumes its full role (§6 "Splitting chain work").
- *rate limit*: 429 / 1006: wait for the reset (Pacing), then retry.
- *transient*: 5xx, timeouts, connection errors: client backoff, then the sweep's one retry pass.
- *entitlement*: code 1022 (HTTP 401, not in the documented table: "You can't view quote information for this security
  with your current market data package"). It refuses ONE security, never the token: no refresh, no needs attention.
  Batch calls (`markets/quotes?ids=`, `markets/quotes/options` ids or filters) are split in halves until the refused
  ids / expiry filters are isolated; those are remembered for the New York day (skipped by later calls), the rest is
  quoted, and one log line names them ("questrade: not in your market data package: XYZ (code 1022); quoted the other
  N"). A one-symbol call (the chain's underlying quote, candles) fails for that symbol only; a chain whose every
  expiry is refused fails (never "no options"), so the bridge may serve it. Diagnostics only: the symbol's refresh
  status ("Questrade: not included in your market data package"), `QuestradeStatus.not_in_package` and the Status
  line. Live data leaves them out (a refused stream request: one snapshot isolates them, then the stream reopens
  without them). A stored `needs_attention` set by a 1022 (before 0.1.49) is dropped when the engine starts.
- *other* (e.g. 404 1019, or an unknown code with 401 / 403): that symbol fails; not retried.
Failure reasons are counted per source over 24 h (jobs/source_health.py) and shown grouped: `QuestradeStatus.failures`
(`[{reason, count}]`, top 3), the sweep detail ("failures: 1,141 × 403 code 1016 (missing market-data permission)")
and the Status line. The IBKR source shows its own the same way (`BridgeStatus.failures`).

**Accounts (read-only, for My → Portfolio, §11)** (`sources/questrade/accounts.py`, `account_mapping.py`). Questrade's
account pages refuse automated readers, so the shapes are the documented field tables and samples as client libraries
reproduce them, read tolerantly (fixtures `tests/fixtures/questrade/doc_accounts*.json`): `GET v1/accounts` → `accounts`
[`type`, `number`, `status`, `isPrimary`, …]; `GET v1/accounts/:id/positions` → `positions` [`symbol`, `symbolId`,
`openQuantity`, `closedQuantity`, `currentMarketValue`, `currentPrice`, `averageEntryPrice` (per share), `openPnl` /
`openPnL`, `closedPnl` / `closedPnL`, optional `dayPnl`, …]; `GET v1/accounts/:id/balances` → `perCurrencyBalances`,
`combinedBalances` (+ start-of-day copies) [`currency`, `cash`, `marketValue`, `totalEquity`, `buyingPower`, …];
`GET v1/symbols?ids=…` (a market-data call, once per symbol per New York day) → currency, `prevDayClosePrice` and the
option terms (`optionType`, `optionRoot`, `optionExpiryDate`, `optionStrikePrice`, `optionContractDeliverables.
underlyings[0].multiplier / underlyingSymbol`). Only GETs; no order, execution or trading call exists anywhere. They
need the personal app's permission **"Retrieve balances, positions, orders and executions"** (OptionLens reads only
accounts, positions and balances). Without it `GET v1/accounts` answers **403 code 1016**: that is *not* a market-data
failure — the account client is built with `flags_forbidden=False`, so the token is not flagged, chains and live quotes
keep working — the Portfolio's Questrade state is `needs_permission` with "Enable 'Retrieve balances, positions,
orders and executions' for your Questrade app (API Centre → your personal app), then generate a new manual token and
paste it in Settings → Data sources → Questrade. …" (also `QuestradeStatus.account_access`, shown on the Questrade
card); it is asked again only on demand or after a new token is saved (saving a token checks it at once). Account
calls are paced by their own documented limit (30/s, 30,000/h; 70% of it). The account number appears only in those
request paths: errors name the path with it masked (`accounts/•••145/positions`), nothing logs it. The FX rate is the
one Questrade applied: combined CAD total equity ÷ combined USD total equity of an account.

**Connection** (`POST /api/sources/questrade/token {"refresh_token": "…"}` → `QuestradeStatus`, `DELETE` same path,
`GET /api/sources/questrade`; types.ts `QuestradeStatus`). The engine redeems the pasted token at once (422
`code: "token_rejected"` when Questrade refuses it, `"upstream"` when its login is unreachable; nothing is stored
then) and stores the rotated refresh token in `DATA_DIR/secrets/questrade.json` — written atomically (temp file,
fsync, rename), mode 0600 in a 0700 directory (Windows: the user profile's default ACL) — before the access token is
used, on every refresh. Tokens are never logged, returned or put in URLs. The access token is refreshed 60 s before
`expires_in` runs out and after a 401 (one retry). `state`: `disconnected` | `connected` | `expired` (Questrade
refused the stored refresh token: "paste a new one"; no further logins until then) | `error` (login unreachable or
the file could not be saved; the token is kept, calls fail fast for 60 s, then retry) | `needs_attention` (see
"Errors"). Saving a token clears `needs_attention` and the earlier failure counts, then checks it with one market-data
call (`symbols/search?prefix=SPY`): `verification` = `{ok: true, message: "Token OK: market data permitted"}` or the
classified error (e.g. the 1016 text above, the source needing attention again); only a passed check starts the
pending sweep (in the session) or after-hours fill. Settings → Data sources shows IBKR and Questrade side by side with
the same fields — state, data (real-time / delayed), last chain, last sweep, top failure reasons, usage (calls this
hour / market-data lines) — plus, for Questrade, the token check, a password field and the API Centre steps; Status lists
`questrade` in `sources` (detail: state · data type · failures · calls this hour · last sweep).

**Pacing** (ratelimit.py): at most 70% of each documented market-data limit — calls spaced 1/14 s, at most 10,500 in
any rolling hour — and of the headers' current limit: when calls used against it (documented limit − remaining)
reach 70%, calls pause until its reset (the hourly window when the reset is > 2 s away, else the per-second one; the
docs do not say which the headers describe). A 429 pauses until the reset (else 5 s) and retries, up to 5 times;
5xx / timeouts back off 0.5 s · 2^n, 3 times.

**Fetching one chain**: symbol id (`symbols/search`, cached in `DATA_DIR/questrade_symbols.json`; not-found answers
re-asked after 7 days and the symbol is skipped; ids cached by an older resolution version are resolved once more).
Of the search results matching the symbol in its market (an `Index` result by its part before `.`: `SPX.IN`), the
listing of the type that fits the symbol is taken first — `Index` for the cash indices, another type for every other
symbol — and the choice is logged once (`questrade SYM: resolved to SPX.IN (symbolId 28987, Index, <description>,
USD <exchange>); other listings: …`). `symbols/:id` once per New York day; when that listing lists no options
(`hasOptions` false, or no standard contracts in `symbols/:id/options`) the symbol's other matching listings are
tried once per New York day (`symbols/:id`, and `symbols/:id/options` where `hasOptions`), the first with options is
adopted and cached, and one log line lists every listing tried with its `hasOptions` and contract count
(`questrade SYM: lists no options; tried …` / `questrade SYM: adopted symbolId N (it lists options); tried …`). An
index's options are asked for by the index listing's own id (SPX.IN's chain, quotes `SPX18Dec26C7000.00` with
underlying `SPX.IN`). Then `markets/quotes?ids=`, `symbols/:id/options`, and one `markets/quotes/options`
POST with one filter per expiry (first `QUESTRADE_EXPIRIES` on/after today, strikes within ±`QUESTRADE_MONEYNESS`
of the price): 3 calls per chain (plus 2 per symbol per day). Mapping: OSI from root/expiry/right/strike (standard
roots and 100 multiplier only; an SPX/NDX/RUT day listed under both the AM and the PM root, in one listing or in the
index's and its PM root's own, keeps both contracts under their own roots: analytics/roots.py); every listed contract in the
band is stored, unquoted ones with null fields; prices ≤ 0 are no price, a 0 bid counts only against a real ask;
volume / OI as reported (null when absent); `volatility` / 100; greeks null without a volatility; `delayed` when the
underlying's or any option's `delay` is set. A closing snapshot takes the underlying's `lastTradePriceTrHrs`. Rows
are tagged `source: "questrade"`; missing IV / greeks are borrowed or computed as for pushed chains.

**Reference data** (`services/reference.py`, `analytics/fundamentals.py`). The daily `symbols/:id` the sweeps already
fetch per symbol (cached per New York day) is stored after every sweep without another call: one
`fundamentals_snapshot` per symbol per day — `pe`, `eps`, `marketCap`, `outstandingShares`, `highPrice52` /
`lowPrice52`, `averageVol20Days` / `averageVol3Months`, `industrySector` / `industryGroup` / `industrySubGroup`
(the sample's spelling), `yield` (percent → fraction), `prevDayClosePrice` — and the current dividend into the dividends
model (source `questrade`). `dividend` is ONE payment, not the annual rate: the documented AAPL sample has dividend
0.47 and yield 1.84 at prevDayClosePrice 102.5, and 4 × 0.47 / 102.5 = 1.83%; `exDate` is its ex-date, `dividendDate`
its pay date. The snapshot is the single source of those figures (§5 "Key stats").

**Extended hours** (`jobs/extended.py`): during the US extended-hours sessions (§9 "Sessions": the overnight session
21:00–04:00 ET once US 23/5 trading starts, pre-market 04:00–09:30 ET, after-hours close–20:00 ET, to 17:00 after a
13:00 early close) the
`extended_quotes` job asks every 5 min for the universe and watchlist US listings' Level 1 quotes
(Canadian ones have no extended-hours trading)
(`markets/quotes?ids=`, 100 ids per call, ids the sweeps cached — no searches: ~12 calls a round) and stores the latest
per symbol and session kind (`market`: overnight / pre / post) of its trade date (an overnight session's is the next
day) (`lastTradePrice`, `lastTradePriceTrHrs`, `volume` as reported for the day, `lastTradeTime`)
plus the halt flags. The pre-market / after-hours / overnight movers reports show every symbol whose last trade falls
in the window (change = lastTradePrice − lastTradePriceTrHrs; overnight: − the stored close of the session that just
closed, where stored; an overnight row needs its `lastTradeTime` inside the session), `source` per row; Nasdaq's extended-hours quotes (pre-market and after-hours only) remain the
fallback for the watchlist and most active symbols Questrade has no quote for (not connected, no cached id).

**Quotes**: `VWAP` is not read (on quotes it reads as the last price, on candles it is not the candle's own average:
§5 "VWAP"), `isHalted` as is (halt_status keeps the state and when it changed).

**Canadian listings** (SPEC §3): `symbols/search?prefix=RY.TO` resolves the TSX listing (exact symbol, currency CAD,
`listingExchange` TSX / TSXV; never the NYSE `RY`). The documentation's `symbols/:id/options` sample is itself an MX
chain (Bank of Montreal: `listingExchange` "MX", root "BMO", multiplier 100, American); MX contracts map like OPRA ones
with the root = the ticker before any class / unit suffix and the OSI-like code rooted at the canonical symbol
(`BMO.TO150117C00060000`). Daily history: `markets/candles/:id` with interval `OneDay` (2,000 per response, continued).
The Canadian universe (`universe_ca`, weekly and when a token is saved) is selected from `symbols/:id` fields:
`hasOptions`, `marketCap`, `industrySector`, `description` (the reference snapshot and current dividend above are
stored for Canadian listings like for US ones).
Not verified against the live API: how far back daily candles go, whether they are split-adjusted, and Canadian
symbols' behaviour in search beyond the documented sample (BMO.PRJ.TO).

**Schedule** (jobs/scheduler.py; each run skips Questrade when it is not connected): `sweep` every
`SWEEP_INTERVAL_MIN` (60) from 09:45 to the close; `sweep_final` at close + 20 min (until 20:00 ET, also as a
catch-up after a late start): the closing snapshot, archived per "Chain precedence"; `sweep_fill` hourly at :35
outside the session (evening, weekend, before the open): an after-hours fill of the universe symbols without a chain
fetched since the current session's open, watchlists / recently opened / most liquid first (the bridge's fill order) —
never archived, never over the session's own data; it also refreshes an idle token daily. Per market: a sweep asks for
the symbols of the markets trading today, the closing snapshot is taken per market at its close + 20 min (once per
session: on a US early close, NYSE at 13:20 and the TSX at 16:20), a fill covers the markets whose session is over, and
the EOD archive closes the markets whose latest completed session is the latest one. Coverage is a stored chain
(or a confirmed "not listed" / "no options", asked again after 6 h), never an attempt: a symbol whose fetch failed is
asked again 30 min later, and the run says "N symbols … failed recently" instead of "covered". Swept: the universe plus SPX, NDX, RUT, XSP. With ~1,150 symbols a sweep is ~3,500 calls (the day's first ~5,800
with the daily symbol info), under the 10,500/h budget; the on-demand refresh of an opened symbol also uses Questrade
when it is connected (§7).

---------------------------------------------------------------------------------------------------
## 9. Live quotes (everything on screen updates while the market is open)

**Verified in Questrade's API documentation** (questrade.com/api/documentation, "Streaming", "Rate limiting",
"markets/quotes/:id", "markets/quotes/options"; read 2026-11-24):
- L1 streaming: "you can use either WebSocket or RawSocket"; "You must specify stream=true (or '"stream": true' in
  JSON) and then the mode": `GET v1/markets/quotes?ids=…&stream=true&mode=WebSocket` for equities, and **options can
  be streamed** the same way: `POST v1/markets/quotes/options` with `"stream": true, "mode": "WebSocket"` and `filters`
  and/or `optionIds` (also `markets/quotes/strategies`). The answer is `{"streamPort": N}`; "Ports for L1 are separate
  but still remain same for the same URL within the same day".
- Handshake: on a WebSocket "send the access token as a message without any delimiters"; "Do not use the word Bearer
  in sockets"; a recognized token is answered `{"success": true}` (RawSocket: token + a space within 5 s).
- Session: "Keeping a socket open does not extend your session. You need to send requests at least every 30 minutes
  otherwise your socket will get disconnected when the session expires."
- "If you use L1 Streaming in Trading API, then your market data will freeze in any other IQ Platform that you are using
  simultaneously." — hence polling is the default and streaming opt-in (Settings switch / `PUT /api/live/mode`).
- Rate limits: market-data calls 20/s and 15,000/h (§8); the table lists `markets/quotes/:id` but not
  `markets/quotes/options` or how streams count, so every quote and stream-port request goes through the same 70% gate.
- Snap quotes: without a real-time data package "call to get quote is considered snap quote and limit per market can be
  quickly reached … the response will return delayed data (check "delay")". The user's account answers `delay` 0
  (real-time), verified live during development.
- **Verified live** (v0.1.12 on a real-time account, 2026-11-24, during market hours): Questrade allows **one streaming
  connection per session**. The equity stream request (`GET markets/quotes?…&stream=true&mode=WebSocket`) and the option
  stream request (`POST markets/quotes/options {"optionIds", "stream": true, "mode": "WebSocket"}`) both handshake and
  answer the **same `streamPort`** (18101); **one connection carries both message kinds**, `{"quotes": [...]}`
  (equities: `symbol`, `symbolId`, `tier`, `bidPrice`, `bidSize`, `askPrice`, `askSize`, `lastTradePriceTrHrs`, …) and
  `{"optionQuotes": [...]}` (options: `underlying`, `underlyingId`, `symbol` e.g. `DELL27Nov26C285.00`, `symbolId`,
  `bidPrice`, `bidSize`, …); **opening a second connection closes the first** (`1005`, no status). So the stream requests
  only register ids on the session's port; v0.1.12's two connections kicked each other off (3 drops in 5 min → polling).
- **Not documented** (so not relied on, or marked unverified in code): the maximum symbols per stream or per quote
  call, keep-alive / ping behaviour, the socket URL path (the engine connects to the first stream request's path:
  equities' when any are wanted), and whether stream messages carry only changed fields (they are merged per symbolId,
  as client libraries do). Quote calls carry at most 100 ids (our choice).

**Architecture** (engine `optionlens/live/`, renderer `src/live/`): one subsystem behind a narrow contract.
- `POST /api/live/subscribe {client_id, symbols[], option_contracts[] (OSI), chains[{symbol, expiry, strike_min,
  strike_max}]}` replaces that window's set (≤ 500 symbols, 1,000 contracts, 8 chain views; chain views resolve to the
  served contracts of that expiry in the band). → `{client_id, symbols, contracts, status}`.
- `GET /api/live/stream?client_id=` (text/event-stream, same Bearer token; the renderer reads it with fetch streaming,
  so no token in a URL): `event: status` `{state, source, session, mode, interval_s, symbols, contracts, background,
  detail}` (`symbols` / `contracts`: the windows' set live now; `background`: the background symbols live now) and
  `event: patch` `{quotes: {SYM: {price, change, change_pct, bid, ask, open, high, low, prev_close, volume, delayed,
  halted, session, source, ts, vwap, vwap_extended}}, options: {OSI: {bid, ask, mid, last, volume, oi, iv, delta, gamma, theta, vega, delayed,
  source, ts}}}` with only changed fields (`session`: the symbol's market's session when the quote arrived, so the
  renderer keeps no session hours of its own: a live candle takes the session of its first quote's tag, an
  `extended` one the pre-market's or after-hours' by the bar before it; `vwap` / `vwap_extended`: the engine's session
  VWAPs, §5 "VWAP", null when unknown); a `: keep-alive` comment every 15 s. A window without an open stream for 30 s is dropped.
  `GET /api/live/status` is the current status.
- **Sessions** (`analytics/sessions.py`, the one definition of session hours; America/New_York). Each session belongs
  to a trade date (a trading day of the market's calendar). US listings: `pre` 04:00–09:30, `regular` 09:30 to the
  close (13:00 on early-close days), `post` the close to 4 h after it (20:00; 17:00 after a 13:00 early close: Nasdaq
  ETA2025-99, NYSE Arca's late session), and with **US 23/5 trading** `overnight` 21:00 the
  evening before to 04:00 — Nasdaq ("23/5", https://www.nasdaq.com/23-5-trading) and NYSE Arca (overnight session,
  https://www.nyse.com/trade/equities/extended-hours-trading) are scheduled to trade US equities Sunday 21:00 to
  Friday 20:00 ET from Sunday 2026-12-06 21:00 ET, pending SIP readiness. The overnight session belongs to the NEXT
  trade date (Sunday 21:00 is Monday's), so there is none on a Friday evening or the evening before a holiday (there
  is one on a holiday's evening before a trading day; every NYSE early close is followed by a non-trading day, so none
  follows an early close); 20:00–21:00 is a pause. `US_OVERNIGHT_FROM` (trade date
  2026-12-07) is the one place to move if the launch slips: before it the 04:00–20:00 schedule applies. Canadian
  listings: prices move in the regular session only (the only live session); their `pre` 04:00–09:30 and `post`
  close–20:00 windows are data hours (bars are asked for there: the closing auction, the 16:15–17:00 closing-price
  trades), unchanged. Listed options (OPRA, Montréal Exchange) trade in the regular session only; US
  options and Canadian markets are not changed by 23/5 trading. The live status' `session` is `regular`, `extended`
  (pre / post), `overnight` or `closed`; quote patches carry it per market, from the moment each quote arrives; the
  bridge gets `options_open` (§6 `live-wants`); `GET /api/status` has `market_session` (the US one; `market_open` is the
  regular session), shown as the Status / Dashboard "Market" badge in the live indicator's words.
- `state`: `live` (data flowing, real-time) · `delayed` (flowing, `delay` set) · `connecting` · `stale` (no success for
  max(10 s, 3 × the poll interval), detail = the last error) · `market_closed` (outside every session of the markets
  shown — before 23/5 trading outside 04:00–20:00 ET on NYSE trading days, after it in the 20:00–21:00 pause and from
  Friday 20:00 to Sunday 21:00 —, or only options wanted outside 09:30–close; nothing is fetched; the detail says when
  live quotes resume; Canadian symbols: outside 09:30–close on TSX trading days — the TSX has no pre-market trading and
  its 16:15–17:00 session trades at the close only; each symbol follows its own market, `session` is the most open
  session of the markets shown) · `not_connected` (no usable source) · `idle` (nothing subscribed). The extended-hours
  sessions (pre-market, after-hours and overnight) keep underlyings live, never options (detail "Extended hours: stock
  quotes only." / "Overnight session: stock quotes only.").
- **Overnight quotes** (`analytics/overnight.py`, the rules; `repo/regular_closes.py`, the closes): an overnight quote
  belongs to the next trade date, so its `change` / `change_pct` / `prev_close` are against the regular close of the
  session that just closed (Monday 22:00: Monday's close) — never the source's own previous close (Questrade's
  `prevDayClosePrice` is cached per New York day and is Friday's until midnight; IBKR's close tick may not have rolled
  yet). The basis is that session's stored daily close (read at most every 5 min per session: a close stored later is
  found), else its regular-hours price as observed (the closing snapshot's price; Questrade's `lastTradePriceTrHrs`);
  without either the change fields are explicitly null (the renderer clears a stale change). A quote whose last trade
  (`lastTradeTime`; IBKR ticks 45 / 88, pushed as `last_trade_at`) is from before the overnight session carries no
  trade fields (bid / ask only). The hub applies both rules to live patches; `quotes_repo.upsert_quotes` /
  `merge_quotes` — where every stored quote passes (live persistence, `POST /api/ingest/quotes`, chain stores) — to the
  stored ones. An overnight quote changes no daily bar (`jobs._util.quote_bar_session`, for `load_bars`, the report
  frame and the EOD bars), is not an after-hours fill (`after_hours` false), and an after-hours fill (chain or stats)
  takes close / change / volume from the session's stored bar, else its own price / change / volume when observed
  for that session (e.g. a weekend fill of Friday), else the session's regular-hours price (regular_closes; change vs
  the previous close, no volume), else none — never an overnight price (`chains.fill_values`). In the overnight
  session every live patch carries change / change_pct / prev_close against the basis, from the price the hub holds
  when the tick has none (a stale trade). The EOD job's daily bars take the closing price noted for the session, else
  a closing snapshot's metrics close (`chain_final`, never an intraday sweep's), else the quote, and never a later
  session's quote (a late EOD after 21:00); a final chain push fetched at/after the EOD deadline (20:00) is rejected;
  archives it writes for chains not archived at their closing snapshot take the session's regular close as
  `underlying` (`chains.session_underlying`: stored close, else the observed closing price, else the chain's own quote
  of that session, else null).
- Source: Questrade while it is usable (connected, not needing attention); when it is unavailable, or failing for 30 s,
  and the IBKR bridge is connected, the bridge snapshots the visible symbols (`live-wants`, §6; option cells keep the
  stored chain) — the Questrade driver keeps retrying and takes over again on its first success.
- **Background symbols** (`live/background.py`): the 1-minute bars a chart shows after the lagging candles (§5
  "Intraday bars") exist only for symbols kept live, so while Questrade is usable the driver also keeps the symbols the
  user follows live although no window shows them: the underlyings of the portfolio's holdings (when positions are in
  the engine, §11; largest position by cost first), then the watchlist symbols, then the signal logger's symbols
  (§5 "Dealer positioning", *Signal log*: SPY, QQQ, IWM and symbols whose GEX was opened in the last 7 days), then the
  15 symbols opened most recently in the last 3 days (`symbol_views`), each once, **at most 40** (`BACKGROUND_MAX`),
  re-read every 60 s.
  Equity Level 1 quotes only (no option contracts), each symbol in its own market's session (closed: not kept), on
  the same one stream / poll round as the windows' keys (still one streaming connection). They change nothing a window
  receives (patches go only to the windows that subscribed a key), never ask the IBKR bridge, do not keep the driver
  running while Questrade is unusable, and alone do not change `state` (`idle` with nothing on screen); their values
  are kept in memory (a window opening one gets its fresh value at once) and persisted like the windows'.
- The hub keeps the union of all windows' sets live (Registry/diff) plus the background symbols, coalesces to at most one update per key per
  250 ms per window, keeps the latest values in memory and persists the changed ones every 60 s: `quotes_latest`
  field-wise (`source` the live source) and the served `option_latest` rows' market fields with the IV rule's IV,
  greeks, labels, `quote_ts` and `quote_underlying` (`services/live_iv.py`: every option patch is solved from its own
  price at the underlying of its quote's time — a Questrade quote `delay_min` minutes old at that minute's 1-minute
  bar, a real-time one at the live underlying; the source's IV only without a price; the chain's fetch time, source
  and `delayed` unchanged, so
  "Chain precedence" is unaffected). Never `option_eod`: archives come only from the closing snapshot job. The chain
  cache of patched symbols is dropped. On shutdown open streams are ended first (uvicorn would wait for them).
- Polling cadence (`live/questrade.py`): one round = ⌈symbols/100⌉ GET `markets/quotes` + ⌈contracts/100⌉ POST
  `markets/quotes/options {"optionIds"}`; every `max(2 s, calls / ((10,500 − 6,000)/3600 s))`: live polling uses at
  most the 4,500/h left after a 6,000/h reserve for the sweeps (the day's first sweep ~5,800), all within the 70% gate
  (10,500/h, 14/s). E.g. a quote header: every 2 s; a chain window of ±10 strikes (42 contracts) + its underlying: 2 s;
  300 contracts + 1 underlying (4 calls): 3.2 s; 1,000 contracts (11 calls): 8.8 s. A changed set is polled at once
  (at most once a second). Ids: `symbols/search` (cached), `symbols/:id` once a day (previous close), `symbols/:id/options`
  once per underlying per day (option ids).
- Live mode (`live/mode.py`): `GET /api/live/mode` → `{mode: "stream"|"poll", default, saved}`; `PUT /api/live/mode
  {"mode"}` saves it in `DATA_DIR/live_mode.json` and puts it into effect at once (streams opened / closed, no engine
  restart). `OPTIONLENS_QUESTRADE_LIVE` is only the default until the user chooses (default `poll`). Settings → Data
  sources → Questrade: switch "Stream live quotes (tick-by-tick)" (on = stream, off = poll), Questrade's freeze warning
  under it, and the live status line (from `GET /api/live/status`).
- Streaming mode: ONE stream connection for the union of underlyings and contracts (Questrade allows one per session,
  see above; no per-stream limit is documented or observed, so the set is not split). Opening it: the stream request of
  each wanted kind (registering its ids; all answered ports must be equal, else "handshake failed"), then one socket;
  messages are dispatched per key (`quotes` → underlyings, `optionQuotes` → contracts; a message may hold both). A
  changed set (1 s debounce) reopens it: the old socket is fully closed first, then both stream requests are re-issued
  and one socket connects (never two at once). Renewed (new stream requests with a fresh token) 60 s before the access
  token expires and within 2 s after it was refreshed elsewhere (e.g. by a sweep); reopened after a drop with backoff
  (1, 2 s). **Falls back to polling** — status `mode: "poll"`, `fallback: <reason>`, header "LIVE · Questrade (polling
  fallback: <reason>)" — when a handshake fails (port request, socket or token not answered `{"success": true}`), when a
  the stream sends no message within 15 s of its handshake in the regular session, or after ≥ 3 drops in 5 min; streaming
  is retried every 5 min. Diagnostics: the handshake result and the first 3 raw messages of every connection are logged (label `live stream`)
  (INFO, ≤ 300 chars, fields named like token / session / account / key masked; the access token never logged);
  `GET /api/live/status` adds `questrade: {setting, streaming, fallback, fallback_detail, retry_at, messages_per_s (10 s
  window), last_message_at, drops_recent, streams: [{ids: {equity, option}, open, port, opened_at, last_message_at,
  messages, connects}]}` (`streams`: the one connection, empty while not streaming). Unverified against the live API: whether Questrade sends an initial snapshot after subscribing (if not,
  a quiet stream in the regular session falls back to polling after 15 s).
- Renderer: `useLive(subscription)` registers what a view shows (refcounted; the window's union is posted, debounced
  250 ms); `useLiveQuote(symbol)` / `useLiveOption(osi)` / `useLiveCell` read values; `merge.ts` patches Quotes,
  OptionRows, report cells and the last daily bar. A changed value gets a 600 ms static tint (no animation, no layout
  shift; same with prefers-reduced-motion). A hidden or minimized window (Electron background throttling) unsubscribes
  and closes its stream. What updates: the symbol header quote; the chain (visible expiry and strike window only); the
  calculator (live spot, legs' live mid for legs without a typed price, its IV solved by the engine, recomputed via `/api/calc/strategy` at most
  once a second); watchlist tables; dashboard index cards, gainers / losers / watchlist rows; report pages (price,
  change, bid / ask / last / mid, volume, IV / greeks of option rows on the current page; the report re-runs quietly every
  45 s while live, keeping sort, filters, page and scroll); the chart's last candle (at most once a second).
  History-based metrics (IV rank, HV, returns, backtests) are not live.

---------------------------------------------------------------------------------------------------
## 10. AI agents (MCP)

An AI agent on the same computer (Claude Code, Claude Desktop, any MCP client) can use OptionLens like the user does:
read every page's data, run reports, see what the user is looking at, and edit watchlists, alerts and presets. No
trading or orders exist anywhere in OptionLens. Off by default (Settings → AI agents (MCP)). The user's portfolio
(§11) is a second, separate permission, also off by default: "Allow agents to see my portfolio".

**Server** (`engine/optionlens/mcp/`, the official MCP Python SDK `mcp` 2.x, bundled with the app's Python): a stdio
MCP server, `python -m optionlens.mcp [--data-dir DIR] [--check]`. It connects to the **running** engine; when the
app is not running every tool answers "OptionLens is not running…", when agent access is off "…access is off. Turn it
on in Settings → AI agents (MCP)". `--check` builds the tool catalog, prints a summary and exits (CI). Launchers that
run the bundled Python (`-I -B -m optionlens.mcp`):
- macOS: `OptionLens.app/Contents/Resources/mcp/optionlens-mcp` (shell script);
- Windows: `<install dir>\resources\mcp\optionlens-mcp.cmd`, started as `cmd /c "<path>"` (MCP clients spawn without a
  shell);
- Linux: the AppImage itself, `"<AppImage>" --no-sandbox --ozone-platform=headless --mcp` (the AppImage mounts at a new
  path on every run; `--mcp` runs the server over the process's stdio instead of the app: no window, no engine, no
  display needed); an unpacked build: `<dir>/resources/mcp/optionlens-mcp`.
Settings shows the resolved command for this computer with copyable snippets (Claude Code `claude mcp add optionlens --
"<launcher>"`, the Claude Desktop JSON config, the generic stdio command). Data folder: `--data-dir`, else
`OPTIONLENS_DATA_DIR`, else the app's (§1).

**Discovery and auth.** Agent access on = a long-lived random MCP key (32 random bytes, URL-safe base64). Its one home is
the connection file `DATA_DIR/mcp-connection.json` = `{"port": <engine port>, "mcp_token": "<key>"}`, written atomically
with mode 0600 (Windows: the user profile's default ACL); the engine rewrites the port on every start (it binds a random
port) and the MCP server reads the file on every call (a restart or a new key needs no MCP-server restart). The engine
accepts the key besides the per-launch app token (§2), and only:
- from a loopback client (127.0.0.0/8, ::1), and without an `Origin` header (never from a web page);
- for the operations of the MCP tool catalog (below), and a gated tool only while the user allowed its gate (the
  portfolio tools: "Allow agents to see my portfolio", kept as `"portfolio": true` in the connection file, so the MCP
  server can hide them; off again whenever access is turned off). Anything else with the key:
  `403 {"detail", "code": "mcp_forbidden"}` (for the portfolio the detail says where to allow it).
Off removes the file and revokes the key at once (`401`); on again, or Regenerate, makes a new key. The key is never
logged, returned by the API or put in an error message. The app token's access is unchanged.

```
GET  /api/mcp              → {enabled, portfolio, connection_file, port, last_call: {at, operation, client} | null,
                              clients: [{name, last_seen_at}]}     // clients that called in the last 10 min
PUT  /api/mcp {"enabled"?, "portfolio"?} → same                    // on: new key if it was off; off: revoke (and
                                                                   // portfolio off); portfolio: 409 while access is off
POST /api/mcp/regenerate   → same (409 while off)
```
App token only. `operation` is the endpoint template (`GET /api/symbol/{sym}/summary`), never arguments; `client` is
the MCP client's `name/version` from its initialize request (header `X-OptionLens-MCP-Client`).

**Tools** are generated from the engine's OpenAPI schema (`app.openapi()`, built in the MCP process from the same
engine package, so tools list even while the app is closed) plus a thin curated layer (`mcp/catalog.py` `CURATED`:
snake_case names in groups — `symbol_*`, `report_*`, `market_*`, `compare_*`, `watchlist_*`, `alert_*`, `preset_*`,
`notification_*`, `live_*`, `source_*`, `calc_*`, `backtest_*`, `system_*` — descriptions with unit notes, write
annotations). JSON-schema inputs come from the endpoint's path / query parameters and request body (titles dropped,
optional `anyOf [X, null]` collapsed, enums kept: report ids, alert kinds). Policy, enforced by tests:
- every GET under `/api` is a read-only tool unless excluded (a new GET endpoint becomes a tool by itself, named from
  its path);
- any other method is a tool only when curated; every operation is a tool or excluded with a reason.
Read-only POSTs (they compute, nothing is stored): `calc_strategy`, `backtest_stock`, `backtest_options`. Writes
(annotated `readOnlyHint: false`, `destructiveHint` / `idempotentHint` as they are): `watchlist_create`,
`watchlist_update`, `watchlist_delete`, `watchlist_add_symbol`, `watchlist_remove_symbol`, `alert_create`,
`alert_update`, `alert_delete`, `preset_save`, `preset_delete`, `notification_mark_read`. Gated (read-only, listed and
callable only while the user allows agents to see the portfolio): `portfolio_positions` (`GET /api/portfolio`),
`portfolio_risk` (`GET /api/portfolio/risk`); `get_current_view` on the Portfolio page replays them only then too. `report_run` takes
`report_id` (enum) and `params` (the report's typed params, `report_list` with `report_id` describes them); its query
is built from them. Plus `describe_units` (local).

**Excluded** (never tools, the key is refused): `/api/ingest/*` (the IBKR bridge's ingest and work lists),
`GET /api/health`, `POST /api/symbol/{sym}/refresh` (a refresh round is orchestrated with the app's bridge),
`POST|DELETE /api/sources/questrade/token` (a secret), `POST /api/live/subscribe` and `GET /api/live/stream` (the
renderer's live channel), `PUT /api/live/mode` (switching to streaming freezes the user's other Questrade platforms),
`GET|PUT /api/mcp`, `POST /api/mcp/regenerate` (agent access administration), `PUT /api/view`,
`GET|PUT /api/portfolio/settings` (the user's "Show my positions" switches; `POST /api/ingest/positions` is under the
ingest prefix). Data import, engine
restart / quit, updates and the bridge's connection settings are not engine endpoints at all (main-process IPC).

**Output** for agents: compact JSON; every array longer than `limit` (default 100, max 1000) is cut to
`[offset, offset + limit)` (`offset < 0` counts from the end) and a top-level `_page` `{json.path: {total, offset,
returned}}` says what was cut; `columns` keeps only those keys in table rows (and a ReportResult's `columns`).
Numbers keep the API's units (fractions for percentages and IV, per-share prices, position dollars); `describe_units`
and the `optionlens://conventions` resource explain units and provenance flags (source, delayed, after_hours, model,
iv_source / greeks_source computed, contracts_from_cache, null = unknown).

**Current view.** The renderer reports what the user is looking at (`PUT /api/view`, debounced 300 ms, on navigation
and whenever the page's data, table state or details change; memory only, the latest wins):
```
{ "route": "/reports/iv-rankings?min_price=5", "title": "IV rankings", "symbol": null, "tab": null,
  "report_id": "iv-rankings", "details": {"expiry": "2026-12-18", ...},      // page details (chain: expiry, side…)
  "data": [ { "method": "GET", "path": "/api/reports/iv-rankings?min_price=5",   // exactly as the page requested it
              "table": {"sort": {"key", "dir"} | null, "filters": {col: {min, max, text, values}}, "hidden": [col],
                        "symbols": [...] },                                   // "Watchlist only"
              "rows": {"offset": 0, "limit": 100, "total": 412} } ] }        // the rows on screen
```
`data` holds the engine requests of the main content's data hooks (`useApi` inside `<ViewScope>`: not the header's
search or notifications), at most 20; GETs and the read-style POSTs (calculator, backtests). `GET /api/view` →
`{view, reported_at, age_s}`. The tool `get_current_view` (and the resource `optionlens://current-view`) returns the
view and the data the page shows: each request is matched to its tool (only read-only tools are replayed), re-run with
the same path, query and body, and report-like results (`rows` + `columns`) get the user's filters and sort (the same
rule as the renderer's tables: `src/lib/table.ts` / `mcp/shaping.py`, shared cases in
`engine/tests/fixtures/table-state-cases.json`), the visible rows (`rows.offset` / `limit`, at most 100) and the visible
columns, unless the agent passes `offset` / `limit` / `columns`. Each entry also names the `tool` and its `arguments`, so
the agent can vary them.

**Resources:** `optionlens://current-view`, `optionlens://status` (`system_status`), `optionlens://conventions`
(text/markdown), and the template `optionlens://symbol/{symbol}/summary`.

`GET /api/live/quotes?symbols=&contracts=` → `{status, quotes: {SYM: fields}, options: {OSI: fields}}`: the live values in
memory (§9) of what some window keeps live (default: all of them); the tool `live_quotes`.

---------------------------------------------------------------------------------------------------
## 11. Portfolio (My → Portfolio; read-only)

The user's own positions from Questrade and IBKR, valued with OptionLens' market data. **Strictly read-only**: no
order, trade, execution or account-changing endpoint exists anywhere (engine, bridge, renderer); Questrade gets only the
GETs of §8 "Accounts", TWS only `reqPositions` / `reqAccountSummary` (allowed with the API's "Read-Only API" setting).
Positions and balances stay in the engine's memory (never on disk, never sent anywhere but this computer's renderer
and, only if allowed, a local AI agent, §10). Account numbers are masked everywhere they are shown or logged — the
engine answers only `account` ("Margin •••145": the last 3 characters) and `account_id` (an HMAC of the number under a
per-process random key: stable while the engine runs, not reversible); the bridge logs `•••567`.

**Sources** (engine `services/portfolio.py`, pure parts in `optionlens/portfolio/`):
- Questrade: fetched by the engine (§8 "Accounts") when `GET /api/portfolio` finds its data older than 55 s (the
  Portfolio page polls while it is visible, so: about once a minute while visible, never otherwise) or at once with
  `?refresh=true` (the page's Refresh). States: `ok`, `needs_permission` (403 code 1016 on `GET v1/accounts`; what to do
  in `detail`; market data unaffected), `not_connected`, `error` (the last good data stays, as of its time), `disabled`.
- IBKR: pushed by the bridge (`POST /api/ingest/positions`, §6) while the engine wants it (`live-wants.positions`):
  `reqPositions` (every account; then each change) and `reqAccountSummary` group "All", tags `NetLiquidation,
  TotalCashValue,BuyingPower,$LEDGER:ALL` (ExchangeRate per currency); pushed once the first position list is
  complete, 1 s after a change (debounced) and every 60 s. States: `waiting` (no push yet), `ok`, `stale` (last push
  older than 3 min: shown as of its time), `disabled`. IBKR's option `avgCost` is per contract: the engine divides it by
  the multiplier. IBKR names a contract by ticker, currency and exchange: the engine maps it to its canonical
  symbol (`portfolio/ibkr.py` `canonical`) — `BRK B` → `BRK.B`; a CAD contract → the Toronto listing of its venue
  (`exchange` TSE → `.TO`, VENTURE → `.VN`; when TWS names no listing venue, as for an option, the listing OptionLens
  knows, the TSX first), and a Montréal Exchange option gets the code every chain source uses. A CAD contract that
  maps to no listing OptionLens follows keeps IBKR's ticker (shown, not valued).
- Settings → Data sources → each broker: **"Show my positions"** (`GET|PUT /api/portfolio/settings {questrade?, ibkr?}`
  → `{questrade, ibkr}`, `DATA_DIR/portfolio.json`; default on). Off hides the broker's positions and stops fetching
  them (no Questrade account call; the bridge cancels its subscriptions; pushes are ignored).

**`GET /api/portfolio?currency=USD|CAD&refresh=`** → `Portfolio` (types.ts):
- `positions` (in `underlyings[].positions`): qty in shares / contracts, `avg_cost` and `price` per share; money in the
  position's currency. `price`: the live value (§9) while some window keeps the contract live — the Portfolio page
  subscribes the held listed stocks, option contracts and SPY — else the fresher of the stored quote / chain row and
  the broker's own price (`price_source` live | stored | broker). OptionLens' own data values a holding only when it
  is of a listing OptionLens follows, held in that listing's currency (`linkable`: USD for a US symbol, CAD for a
  Canadian one — a CAD position is never valued with the US listing's price); any other holding has the broker's
  price (Questrade) or none (IBKR reports no price). Market value = price × qty × multiplier; cost basis =
  avg cost × qty × multiplier; unrealized P/L and % of |cost basis|; day P/L = the broker's figure (`day_pnl_basis`
  "broker", Questrade's `dayPnl` when sent), else (price − previous close) × qty × multiplier ("prev_close": the live /
  stored quote's previous close; for options the broker's previous close or the last archived session's mid; exact
  only for a position held through that close), else null. Greeks from the IV (live, else the chain's, else implied
  from the price; Black-Scholes as the calculator): `delta` (shares), `delta_dollars` (× underlying price), `gamma`
  (shares per $1), `theta` ($/day), `vega` ($/vol pt); a stock: delta = qty. `beta` (1-year vs SPY) and
  `bwd_delta_spy` = delta × price × beta / SPY price (US positions only). Unknown values are null, never 0.
- Aggregates per underlying (adds `delta`, `gamma`), account, broker and total: `by_currency` sums each currency on its
  own; `converted` into the reporting currency only with a broker's FX rate (Questrade: combined CAD ÷ combined USD
  balances; IBKR: `$LEDGER` ExchangeRate; the freshest rate of a pair; direct, inverse or one hop), labelled in
  `rates` / `fx[].label`; `values: null` with `missing_fx` when a currency has no rate (never a silent cross-currency
  sum); `unknown` counts the positions a value was unknown for. `balance_totals`: net liquidation, cash, buying power
  the same way. `beta_weighted`: Σ bwd_delta_spy (SPY shares), × SPY price, positions weighted / excluded.
- `sources[]`: each broker's `{state, detail, fetched_at, accounts, positions}`; `live`: what the page keeps live.

**`GET /api/portfolio/risk?underlying=`** → `PortfolioRisk`: everything held on one listed underlying (US or Canadian, in its currency), across accounts and
brokers, as one calculator position (analytics.payoff, the calculator engine): each leg at its cost basis (the
average cost is the entry price), options at their IV (as above); P/L at the nearest expiry and today across underlying
prices, breakevens, max profit / loss, greeks; legs without an IV or a cost are left out and named in `skipped`.

**Renderer** (`src/pages/Portfolio.tsx`, helpers `src/lib/portfolio.ts`): a totals header (net liquidation, cash,
buying power, market value, unrealized and day P/L, delta $, theta/day, vega, beta-weighted delta), the FX rate used,
positions grouped by underlying with expandable legs (source badge Questrade / IBKR, masked account), live P/L with
600 ms flashes (re-read every 3 s while live quotes flow, else every 60 s, only while the window is visible), a risk
graph per underlying, "Open in calculator" (the positions at their cost basis as pinned prices — your price, live quotes
do not move them — the same contract in several accounts as one leg, up to the calculator's 8), each source's state
with what to do, and empty states ("No open positions", "Connect a broker").

## 12. Earnings sources

US listings' earnings come from Nasdaq's earnings calendar (jobs `earnings` daily 05:30 for today−10 … today+90,
`earnings_backfill` 3 years back, resumable). Canadian listings (`.TO` / `.VN`) never go to Nasdaq; their earnings come
from two **unofficial** endpoints, in this precedence (`sources/ca_earnings.py`), and US listings never go to these:

1. **TMX Money** (`sources/tmx.py`) — the GraphQL endpoint behind money.tmx.com, `POST https://app-money.tmx.com/graphql`:
   - `getEnhancedEarningsForDate(date)`: the TSX / TSX Venture earnings calendar of a day (symbol, `announceTime` BTO /
     AMC / N/A, `estimatedEps`, `actualEps`, `epsSurprisePercent`). Its tickers are bare Toronto tickers (RY, TECK.B,
     AP.UN): a ticker maps to the known Canadian listing with that ticker, else to the TSX one (`.TO`). A day without
     reporters is answered with an error ("Cannot read properties of undefined") and counts as empty.
   - `getWSHEventData(symbols)` (Wall Street Horizon events, 50 tickers per request): each company's next earnings
     announcement (`EAD`, "Q4 2026 Earnings Announcement-Before Mkt" / "-After Mkt" / "-During Mkt" = unknown time),
     listing named by `qmSymbol` ("TECK.B:CA").
2. **Yahoo Finance** (`sources/yahoo.py`) — a cookie from `fc.yahoo.com`, a crumb from
   `query2.finance.yahoo.com/v1/test/getcrumb`, then `v10/finance/quoteSummary/{RY.TO | RCI-B.TO | XYZ.V}?modules=
   calendarEvents`: the next earnings date (time of day only when the timestamp says before the open / after the
   close; an estimated window keeps its first day with an unknown time) and the EPS estimate. Yahoo gives no past
   report dates, so history comes from TMX only.

Jobs: `earnings_ca` (daily 05:35) fetches TMX's calendar for each weekday of today−10 … today+90 (replacing TMX's rows
of each non-empty day), then asks for each Canadian stock's next date: TMX (its per-company date, else its calendar's),
and for the stocks TMX has none for, Yahoo. The first source with a date wins; the symbol's other pending Canadian rows
go (a moved date). A symbol answered earlier the same day is not asked again (`earnings_lookups` keeps each symbol's
last lookup: when, which source answered, else why none). `earnings_backfill_ca` (daily 04:15, resumable, no-op once
complete) reads TMX's calendar 3 years back. Without any Canadian listing (Questrade not connected) neither job asks
anything.

Health: a source that fails (transport error, HTTP error, throttling, an answer of an unknown shape) is unavailable for
the rest of the run; what it answered before stays, and the remaining symbols go to the next source. The run's detail
ends with each source's state (`{"tmx": "ok", "yahoo": "not needed"}`), which `Status.sources` shows as the entries
`tmx` and `yahoo`; the run fails only when no source could be reached. `Status.earnings_backfill_ca_progress` is the
TMX backfill's progress.

Politeness: both are asked as `OptionLens/<version>` (never a browser User-Agent), at most once a second, one request
at a time, once a day. A 403 block page suspends the host for an hour (as for Nasdaq / CBOE); a 429 is not waited
out (`max_throttles=0`): the source counts as unavailable and the fallback is used. Yahoo throttles clients that do not
look like a browser, so it may simply be unavailable (on 2026-11-26 its crumb endpoint answered 429 to OptionLens).

What the app shows: every stored event carries `source` (`nasdaq` | `tmx` | `yahoo`; `EarningsEventRow.source`,
`NextEarnings.source`, earnings-report rows), shown as a source badge. `Earnings.unavailable`: a Canadian listing with
no stored event says why from its last lookup ("TMX Money and Yahoo Finance were unavailable (…)" or "TMX Money has no
upcoming date; …"); `Earnings.next_missing` / `SymbolSummary.next_earnings_missing` say why there is no next date. A
Canadian listing's next event feeds `ChainArrays.next_earnings` / `next_reaction` (the calculator's IV-crush model,
`earnings_before_expiry`), with reaction sessions on the TSX calendar. These endpoints are not documented by TMX or
Yahoo and may change or close without notice: the parsers fail loudly (the source turns unavailable) rather than guess.

### 12.1 Company data of Canadian listings (About, News, Insiders)

`GET /api/symbol/{sym}/profile`, `/news` and `/insiders` are answered from the source of the symbol's market
(`jobs/ondemand.py` `source_of`): Nasdaq for US listings (unchanged), **TMX Money** for Canadian ones
(`sources/tmx_company.py`, the same endpoint, client and politeness as above; US listings are never asked of TMX, and
Canadian ones never of Nasdaq). Operations, as the site's company page sends them (bare Toronto ticker: RY, RCI.B):

- `getQuoteBySymbol(symbol, locale)` → `Profile`: `name`, `longDescription`, `website` (linked only as https; a bare
  host such as "www.ishares.com" gets the scheme), `sector`, `industry`, `exShortName` (TSX / TSXV) as `exchange`.
  Funds answer too (no sector / industry). An unknown ticker (error code "404"): the symbol's stored name, no
  description. `peers` stay the same-industry symbols of the symbols table (TMX offers none).
- `getNewsForSymbol(symbol, page 1, limit 20, locale)` → `NewsItem[]`: `headline`, `datetime` (ISO with offset, as
  `published`), `source` ("Canada Newswire via QuoteMedia"); `url` is the story's page,
  `https://money.tmx.com/quote/<ticker>/news/<newsid>`. A release repeated by a second wire (same headline and time)
  is listed once; `summary` is null.
- `getCompanyInsidersActivities(symbol)` + `getInsiderTransactions(symbol, monthDuration 12)` → `Insiders` with
  `source: "tmx"`: `summary` = TMX's own totals over 3 and 12 months (buy / sell / total trades, shares bought / sold,
  net activity); `trades` = the SEDI insider reports of the last 12 months, newest first, at most 200, without the
  issuer's own reports (buybacks). Per report: `insider` (filer), `relation` ("Senior Officer of Issuer"), `date`,
  `transaction` = the report's type and security ("Exercise of options · Options"; a public-market trade reads
  "Acquisition / Disposition in the public market · Common Shares"; "· price in USD" when the price is not in CAD),
  `shares` **signed** (negative = disposed), `price`, `value` = shares × price, `shares_held` (balance after). US
  payloads carry `source: "nasdaq"` (unsigned shares, Nasdaq's "Sell" / "Automatic Sell" wording).

Caching: the on-demand `http_cache` with the TTLs of the Nasdaq-backed data (profile 7 days, insiders 12 h, news
30 min; a "no data" answer 6 h), one fetch per tab view at most, the stored answer served when TMX fails. When TMX
fails and nothing is stored the endpoint answers 502 with a plain sentence (`{"detail": "News could not be loaded
right now. Try again in a few minutes."}`; likewise "Insider data …", "The company profile …", for US listings
too), which the tab shows in its error box with Retry.

### 12.2 Dividend histories of Canadian listings; what TMX Money does not have

Source `sources/tmx_dividends.py`: one request per listing asks two fields of the same endpoint,
`getDividendsForSymbol(symbol, page 1, batch 500)` (`exDate`, `amount`, `currency`, `payableDate`,
`declarationDate`, `recordDate`; newest first, declared future ex-dates included) and `getSplitsForSymbol(symbol)`
(`splitDate`, `ratio` = old shares per new share: 0.5 for 2:1; an error and null for a listing that never split).
Stored as source `tmx` in `dividends_derived` (which carries record and declared dates since this version) and read
through the merged set like every other dividend (§6 "Dividends"), so the Dividends tab, the dividend reports, the
chart's ex-dividend markers, the event lists and the yield used as q see them without knowing the source:

- **Today's shares.** TMX lists amounts as declared (CNQ: 1.05 before its 2:1 split of 2024-06-11, 0.525 after); an
  amount declared before a split is multiplied by the ratios of the splits after its ex-date, so the history compares
  with the split-adjusted prices (rate, growth, capture). Nasdaq's US amounts stay as Nasdaq lists them.
- **The listing's currency only.** A row paid in another currency (MG, NTR, BAM: USD) is left out and counted, never
  converted; `Dividends.unavailable` then says "This listing pays its dividends in USD, not in CAD: its history is not
  shown …" (or that some payments are left out).
- Rows without a positive amount (a fund's non-cash year-end distribution, a date declared without an amount) are not
  stored; two payments with one ex-date are one row (their sum); `kind` is "cash" (TMX does not type payments;
  one-offs are found by amount as for Nasdaq).
- A fetch replaces TMX's earlier rows of the listing; an answer without any dividend leaves them (it may be a glitch).

When: on demand, when a Canadian symbol's Dividends tab is opened (`ondemand.fetch_cached("dividends", sym)`: the
outcome `{dividends, other_currency}` is cached 20 h in `http_cache`, the rows live in the dividends tables), and the
job `dividends_ca` (daily 05:50) for every known Canadian stock and ETF, the universe first, skipping listings
answered in the last 20 h. A failing request ends the job's run (what it stored stays; it fails only when its first
request does). On a failure the tab shows what is stored and "The dividend history could not be loaded right now. …".
Dividend reports take `market` like the others (US by default). The IBKR-derived rows and Questrade's current
dividend stay the fallbacks (and flag a `discrepancy` when their amount differs from TMX's).

**Financial statements**: TMX Money has none of its own. Its Financials page embeds QuoteMedia's licensed widget
(`qmod.quotemedia.com`, loaded with TMX's own customer id), and the GraphQL schema has no statement field
(checked 2026-11-26), so OptionLens does not fetch any: `Fundamentals` of a Canadian listing has empty tables and
`unavailable` ("Financial statements and the other key statistics are not available for Canadian listings: no free
source has them. The key figures above are Questrade's."), which the Fundamentals tab shows between the key figures
(Questrade) and the peer comparison.

**Not used yet, but there** (same endpoint, checked 2026-11-26): `getSplitsForSymbol` (used above only to adjust
dividend amounts; it could feed a Canadian splits calendar and the bars' split check), and index quotes:
`getQuoteBySymbol("^TSX")` / `("^TX60")` answer price, change and previous close (15-minute delayed on the site), and
`getIndexPriceHistory(symbol, start, end)` daily bars.
