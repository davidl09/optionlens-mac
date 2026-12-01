# US 23/5 trading: audit of every place that encodes or depends on market sessions

Nasdaq ("23/5", https://www.nasdaq.com/23-5-trading) and NYSE Arca (overnight session,
https://www.nyse.com/trade/equities/extended-hours-trading) are scheduled to trade US equities Sunday 21:00 to Friday
20:00 ET from Sunday 2026-12-06 21:00 ET, pending SIP readiness. Overnight 21:00–04:00 belongs to the NEXT trade date;
pre-market 04:00–09:30, regular 09:30–16:00 (13:00 on early-close days), post-market 16:00–20:00 (20:00 on early-close
days: to 17:00 after a 13:00 early close, Nasdaq ETA2025-99 / NYSE Arca's late session), pause 20:00–21:00. US options (OPRA) and Canadian markets (TSX / TSXV, Montréal
Exchange) do not change.

**The one definition**: `engine/optionlens/analytics/sessions.py`. `US_OVERNIGHT_FROM = date(2026, 12, 7)` (the trade
date of the session that starts 2026-12-06 21:00 ET) is the only place to move if the launch slips; before it the old
04:00–20:00 schedule applies, so history and tests before the switch are unchanged. API: `windows(day, market)` (the
sessions of a trade date), `window(day, kind, market)`, `window_at(ts, market)`, `kind_at`, `trade_date`,
`change_basis`, `span(day, market, extended)`, `next_start`, `EXTENDED_KINDS`.

Method: the whole repository (engine, renderer, bridge, main process, e2e, docs, tests) was searched for `04:00`,
`4:00`, `09:30`, `9:30`, `16:00`, `20:00`, `20:05`, `21:00`, `time(4`, `time(20`, `time(16`, `.hour`, `pre_market`,
`premarket`, `post_market`, `after_hours`, `afterHours`, `extended`, `is_regular`, `inRegularHours`,
`nyRegularHours`, `session`, `session_at`, `for_sessions`, `market_closed`, `MARKET CLOSED`, `is_market_open`,
`next_live_start`, `close_time`, `OPEN`, `trading day`, `prev_trading_day`, `last_completed_session`,
`session_date`, `after_session`, `market hours`, `frozen`, `reqMarketDataType`, `delayed`, `interval_s`, `todayNY`,
`nyDate`, `EOD_DEADLINE`, `CHAIN_HOURS`, `overnight` and the scheduler entries. Line numbers are of the branch head.

Legend: **C** = changed, **R** = reviewed, unchanged (with the reason).

## Consolidation (refactor commit: one definition before any new behaviour)

Session hours were duplicated in five places; all now ask `analytics/sessions.py`:

| # | Place (before) | What it encoded | Now |
|---|---|---|---|
| 1 | `engine/optionlens/live/session.py` (`EXTENDED_OPEN/CLOSE`, `_EXTENDED`) | live session per market | C: thin view over sessions (`session_at`, `next_live_start`, `options_trade`) |
| 2 | `engine/optionlens/analytics/intraday.py` (`EXTENDED_OPEN/CLOSE`, `extended_window`, `extended_market`, `is_regular`, `in_sessions`, `session_windows`) | bar windows, regular filter | C: built on sessions; helpers take the market code |
| 3 | `engine/optionlens/jobs/scheduler.py` `extended_hours` + `jobs/extended.py` | extended-quotes windows | C: session windows |
| 4 | `src/lib/chartRange.ts` `inRegularHours` (weekday 09:30–16:00) | renderer gate of live ticks on regular-hours charts | C: removed; quote patches carry the engine's `session` (`tickCounts`, `src/live/candles.ts:60`) |
| 5 | `electron/bridge/ny.ts` `nyRegularHours` (weekday 09:30–16:00) | when option market data may be requested (delayed-only accounts) | C: removed; `GET /api/ingest/live-wants` sends `options_open` per market (`engine/optionlens/live/hub.py:320`), the options feed asks it (`electron/bridge/options-feed.ts:33`, `bridge.ts:153/170/406/430`, `wants.ts:213`) — now also holiday-aware |

## Inventory

### 1. Session model

| Place | What | | Why |
|---|---|---|---|
| `engine/optionlens/analytics/sessions.py:35` | `US_OVERNIGHT_FROM`, overnight window (prev evening 21:00 → 04:00), candidate days, `change_basis` | C | the definition |
| `engine/optionlens/analytics/calendar.py:25-27` `OPEN`, `REGULAR_CLOSE`, `EARLY_CLOSE` | regular session bounds | R | regular hours unchanged; sessions.py builds on them |
| `engine/optionlens/analytics/calendar.py:177` `is_market_open` | regular session | R | means the regular (options / sweeps) session; callers: `jobs/chains.py:525` (sweeps), `services/system.py:146` (status "Market open", beside the next sweep time) — options and sweeps do not change |
| `engine/optionlens/analytics/calendar.py:182` `last_completed_session` | last closed regular session | R | daily bars / EOD data are regular-session data |
| `engine/optionlens/analytics/markets.py` | market of a symbol | R | no hours |
| `engine/optionlens/live/session.py:15` `session_at` | live session | C | adds `"overnight"`; pre/post stay `"extended"` |
| `engine/optionlens/live/session.py:22` `options_trade` | options only in the regular session | C (refactor) | one rule, used by subscriptions, hub status, bridge `options_open` |
| `engine/optionlens/live/session.py:27` `next_live_start` | "Live quotes resume …" | C | next session start (Mon 21:00 after the pause, Sun 21:00 after Friday) |
| `engine/optionlens/jobs/_util.py:28` `session_date` | regular-session date of data (today from 09:30) | R | closing-data / daily-bar date; an overnight quote at Mon 22:00 belongs to Monday's *regular* data (`quote_session`) and is excluded where that would be wrong (see §3) |
| `engine/optionlens/jobs/_util.py:45` `after_session` | after the closing data arrived | R | chain / stats fill semantics; overnight quotes handled in `context.quote_dict` (§3) |
| `src/live/store.ts:9` `LiveSession` | status / patch session type | C | adds `"overnight"` |
| `src/api/types.ts:163` `LiveStatusReport.session` | type | C | adds `"overnight"` |

### 2. Live quotes hub

| Place | What | | Why |
|---|---|---|---|
| `engine/optionlens/live/hub.py:125` `_SESSION_RANK` | most open session shown | C | adds overnight |
| `engine/optionlens/live/hub.py:274` `publish` | patches carry `session`; overnight change rebased | C | renderer gating, change baseline |
| `engine/optionlens/live/hub.py:332` `_overnight_change`, `_read_overnight_basis` | change vs the close that just closed | C | §3 |
| `engine/optionlens/live/hub.py:320` `bridge_wants` | IBKR fallback symbols + `options_open` | C | US symbols overnight are asked of the bridge (via `for_sessions`); options never |
| `engine/optionlens/live/hub.py:489` options-only → `market_closed` | | C (refactor) | `options_trade` instead of `== "extended"`: also true overnight |
| `engine/optionlens/live/hub.py:516` status detail | "Overnight session: stock quotes only." | C | new words for the new session |
| `engine/optionlens/live/hub.py` `_compute_status` closed branch | "Live quotes resume {next start}" | R | follows `next_live_start` (Mon 21:00 / Sun 21:00) |
| `engine/optionlens/live/hub.py` `_background_possible` / `_background_live` | background set while any market not closed | R | overnight is not closed: followed US symbols stay live (1m bars overnight) |
| `engine/optionlens/live/subscriptions.py:55/63` `for_session(s)` | stocks unless closed, options only when `options_trade` | C (refactor) | overnight keeps stocks, drops options |
| `engine/optionlens/live/questrade.py:80` `_regular_now` / `:49` `STREAM_SILENT_S` | silent stream → poll, regular session only | R | an overnight stream may be quiet; not a failure |
| `engine/optionlens/live/questrade.py:222` `_prev_closes` | Questrade `prevDayClosePrice` (cached per NY day) | R | overnight baseline is corrected in the hub, not here |
| `engine/optionlens/live/__init__.py:105` | hub gets `basis=context.overnight_basis` | C | |
| `engine/optionlens/live/persist.py:43` halt hook date `now_ny().date()` | | R | calendar date of the alert, not a session |
| `src/live/index.tsx:133` pill labels / `liveTitle` | LIVE / MARKET CLOSED … | R | states unchanged; the detail carries "Overnight session" / "resume Mon 21:00 ET" |
| `src/lib/liveMode.ts:16` "Market closed: … when it opens." | | R | generic |

Pill per window (US symbols shown): overnight 21:00–04:00 **LIVE** ("Overnight session: stock quotes only."), pre
04:00–09:30 **LIVE** ("Extended hours: stock quotes only."), regular **LIVE**, post 16:00–20:00 **LIVE** ("Extended
hours…"), pause 20:00–21:00 **MARKET CLOSED** ("resume Mon 21:00 ET"), Friday 20:00 → Sunday 21:00 **MARKET CLOSED**
("resume Sun 21:00 ET"); options only outside the regular session: **MARKET CLOSED** ("Options trade 09:30-16:00 ET").

### 3. Quote semantics

| Place | What | | Why |
|---|---|---|---|
| `engine/optionlens/services/context.py:286` `overnight_basis` | stored regular close of `sessions.change_basis` (Mon 22:00 → Monday's close) | C | an overnight quote belongs to the next trade date |
| `engine/optionlens/services/ingest.py:191` `quotes` | IBKR pushes rebased before storing | C | IBKR's close tick may still be the session before |
| `engine/optionlens/live/hub.py` `rebased` | change / change_pct / prev_close from the basis; before the basis is read no change is sent | C | never a wrong change |
| `engine/optionlens/services/context.py:360` `after_hours` | an overnight quote is not "Last session's close (collected after hours)" | C | it is live data of the next trade date |
| `engine/optionlens/services/context.py:274` `load_bars(live=True)` | an overnight quote never becomes a daily bar | C | not any regular session's close |
| `src/live/merge.ts:64` `withLiveBar` | overnight patch changes no daily bar | C | same rule in the renderer |
| `src/live/merge.ts` `withLiveQuote` (`after_hours = false` on a live patch) | | R | still right |
| `src/components/ui.tsx:129` `AFTER_HOURS_TEXT` badge | | R | fills only; overnight quotes no longer flagged |
| `engine/optionlens/sources/questrade/mapping.py:250` `parse_quote` | price = last trade, change vs given prev close | R | baseline corrected downstream overnight |
| `electron/bridge/ticks.ts:166` `changeFromClose`, `jobs.ts:548` `assembleQuote` | IBKR change vs tick 9 | R | rebased by the engine on ingest |
| `engine/optionlens/repo/quotes.py` `merge_quotes` | field-wise upsert (`session` is not a stored field) | R | |
| halts (`repo/halts`, `HaltedBadge`) | | R | flags as reported, any session |
| `delayed` flags | | R | session-independent |

### 4. Intraday bars and charts

| Place | What | | Why |
|---|---|---|---|
| `engine/optionlens/analytics/intraday.py:56/64` `latest_trade_date`, `window` | 1D extended starts at 21:00 the evening before once that session started; regular view from the latest regular session; month ranges start on a trade date | C | |
| `engine/optionlens/analytics/intraday.py:77` `is_regular` | | C (refactor) | |
| `engine/optionlens/analytics/intraday.py:101/115` `session_windows`, `request_windows` | sources asked for every session incl. overnight (one span per trade date; the pause and weekends excluded) | C | Canadian listings: their 04:00–20:00 data hours, as before (review item 5) |
| `engine/optionlens/analytics/intraday.py:146` `in_sessions` | live-built 1m bars overnight | C | |
| `engine/optionlens/analytics/intraday.py:201` `chart_gaps` | overnight hours are session hours (holes marked when unfilled), the pause and weekends never | C | via `session_windows` |
| `engine/optionlens/analytics/intraday.py:225` `day_vwap` | VWAP per trade date: restarts at 21:00 | C | |
| `engine/optionlens/analytics/intraday.py:151` `bucket` / `aggregate` (same-NY-day grid) | | R | every interval divides 24 h: the clock grid is the same across midnight |
| `engine/optionlens/live/bars.py:62` | live 1m bars in any session (overnight too) | C | |
| `engine/optionlens/services/intraday.py:79/165` `_gaps`, `has_overnight` | | C | `has_overnight` for the chart note |
| `engine/optionlens/services/volume_profile.py` | builds on `intraday.load` | R | extended includes overnight automatically |
| `engine/optionlens/sources/questrade/source.py:291` candle request windows | | C | overnight hours asked for; whatever Questrade has is accepted |
| `electron/bridge/jobs.ts` intraday push (useRTH 0) / `intraday.ts` chunks | engine-given spans | R | spans come from the engine; IBKR sends what it has |
| `src/pages/symbol/StockTabs.tsx:112` `useLiveCandle` gate | regular-hours chart takes regular-session ticks only | C | engine tag (`tickCounts`) |
| `src/pages/symbol/StockTabs.tsx:160` chart note | names the overnight session when shown | C | new words |
| `src/pages/symbol/StockTabs.tsx:242` Extended hours toggle title | mentions the overnight session | C | new words |
| `src/live/candles.ts:26` `bucketStart`, `:79` `liveVwapFor` | | R | clock grid; extended VWAP carried from the last loaded bar |
| `src/lib/chartRange.ts` `barLabel`, `barTitle` | | R | times only |
| `src/api/types.ts:62` `has_overnight` | | C | |

### 5. Jobs / scheduler

| Place | What | | Why |
|---|---|---|---|
| `engine/optionlens/jobs/scheduler.py:93` `extended_hours` | every 5 min in overnight, pre, post (clipped to each NY day: Sun 21:00–23:55, Mon 00:00–03:55 …) | C | |
| `engine/optionlens/jobs/extended.py:45/53` `store`, `collect` | trade date of the session (overnight → next day), label | C | |
| `engine/optionlens/repo/extended.py:2` market kinds | from `EXTENDED_KINDS` | C | |
| `engine/optionlens/schema.sql:258` `extended_quotes` comment | | C | |
| `engine/optionlens/jobs/scheduler.py:142` `EOD_AFTER_PUSHES` 20:05 / `_util.py:20` `EOD_DEADLINE` 20:00 / `_util.py:51` `eod_deadline` | closing chains, daily bars, digest | R | regular-session / options data; done before the 21:00 overnight start |
| `engine/optionlens/jobs/scheduler.py:143` `FILL_MINUTE`, `jobs/chains.py:483` `sweep_fill` | after-hours chain fills | R | options / regular-session data |
| `engine/optionlens/jobs/scheduler.py` `intraday`, `after_close` (sweeps 09:45–close, close + 20) | | R | options |
| `engine/optionlens/jobs/scheduler.py:165` `earnings_backfill` 04:00 | | R | a time of day, not a session |
| `engine/optionlens/jobs/bridge_plan.py:52` `CHAIN_HOURS` 09:00–20:00 | bridge chain collection | R | options; a collection schedule, not a market session |
| `src/lib/status.ts:60` `nextCollectionWindow` (09:00–20:00) | | R | mirrors `CHAIN_HOURS` (a collection schedule of option chains, unchanged by 23/5) — a remaining duplicate of a *schedule*, not of session hours |
| `engine/optionlens/jobs/chains.py`, `precedence.py`, `catchup` | session dates of chains / stats | R | regular-session data |
| `engine/optionlens/jobs/prices.py:107` daily bars cut-off `last_completed_session` | | R | Nasdaq daily bars are regular sessions |

### 6. Reports

| Place | What | | Why |
|---|---|---|---|
| `engine/optionlens/services/reports/stocks.py:437` `overnight-movers` | new report (Questrade overnight quotes) | C | |
| `engine/optionlens/services/reports/stocks.py:349` `questrade_extended` | session window from sessions; overnight change vs the stored close of the session before | C | |
| `engine/optionlens/services/reports/stocks.py:427` `NASDAQ_EXTENDED` | Nasdaq fallback pre / post only | C | Nasdaq's endpoint has no overnight market type |
| `engine/optionlens/sources/nasdaq.py:401` `fetch_extended` (pre / post) | | R | |
| `engine/optionlens/analytics/stats.py:350` `intraday_overnight` | open vs previous close of daily bars | R | a return decomposition of daily bars, not the session |
| `engine/optionlens/services/alerts.py:291` 08:00 digest pre-market movers | | R | pre-market prices already include the overnight move vs the close |
| `engine/optionlens/services/reports/common.py` `after_hours_rows` | fills flag | R | |

### 7. Bridge (IBKR)

| Place | What | | Why |
|---|---|---|---|
| `electron/bridge/options-feed.ts:33/47/58/67` | options open from the engine | C (refactor) | |
| `electron/bridge/ny.ts` `nyRegularHours` | | C (refactor) | removed |
| `electron/bridge/wants.ts:213` `parseLiveWants` | `options_open` | C (refactor) | |
| `electron/bridge/bridge.ts:153/170/406/430` | options-open state, live-wants first | C (refactor) | |
| `electron/bridge/bridge.ts` `pollLive` → `pushLiveQuotes` (`jobs.ts:570`) | US snapshots overnight when the engine asks | R | engine-gated; read-only; SMART contracts kept (no `OVERNIGHT` venue, no order routing) |
| `electron/bridge/ib-adapter.ts:326` `reqMarketDataType(DELAYED_FROZEN)` | | R | frozen / live per subscription, any session |
| `electron/bridge/jobs.ts:466` `sessionClose` (daily RTH bar) | | R | regular close |
| `electron/bridge/ny.ts:6` `nyDate` | NY calendar date for days of chain / probe ledgers | R | dates, not sessions |
| Canadian listings in the bridge | | R | no extended session |

### 8. Questrade source

| Place | What | | Why |
|---|---|---|---|
| `engine/optionlens/sources/questrade/source.py:291` candles | overnight windows requested | C | |
| `engine/optionlens/sources/questrade/source.py:188` `fetch_extended`, `mapping.py:266` `extended_quote` | any time | R | the job decides when |
| `engine/optionlens/sources/questrade/source.py:169` `symbol_info` cache per NY day | `prevDayClosePrice` | R | overnight baseline from stored closes instead |

### 9. Alerts / notifications / digest

| Place | What | | Why |
|---|---|---|---|
| `engine/optionlens/services/alerts.py` price alerts on live / persisted quotes | | R | fire on any price, overnight too (persisted every 60 s) |
| halts `halted` / `resumed` | | R | from quotes in any session (extended collection includes overnight) |
| digest 08:00 | | R | see §6 |

### 10. UI text and docs

| Place | | |
|---|---|---|
| `src/pages/InfoPages.tsx:104/123` About: data sources, "US 23/5 trading" note | C | |
| `README.md` Questrade paragraph, "US 23/5 trading" under Live quotes | C | |
| `docs/INTEGRATION.md` §5 intraday, §6 `live-wants`, §8 extended hours, §9 sessions / states / patch `session` / overnight change | C | |
| `docs/SPEC.md:386` movers reports | C | |
| `docs/analytics-api.md` `sessions` | C | |
| `engine/optionlens/mcp/conventions.py:55`, `mcp/catalog.py:95/129/132` | C | |
| `src/components/Collection.tsx:10`, `src/lib/refresh.ts:26` "market hours" (options) | R | options hours unchanged |

### 11. Tests

| Place | | |
|---|---|---|
| `engine/tests/test_sessions_23x5.py` (49: week after the switch, holidays / early close, same instants before, Canada / options, change basis, next start, hub status / gating / background / session tag / rebasing, intraday window / day boundary / VWAP / gaps / request windows, live bars, schedule, collection) | C (new) | |
| `engine/tests/test_overnight_quotes.py` (basis, IBKR ingest, after-hours flag and daily bar, overnight movers) | C (new) | |
| `engine/tests/test_intraday.py` (month windows start on a trade date; overnight extended 1D via the service) | C | |
| `engine/tests/test_live.py` (`options_open`) | C | |
| `engine/tests/api/test_reference_api.py` (`extended_job.store` takes the trade date) | C | |
| `src/live/candles.test.ts`, `src/live/live.test.ts` (tick gate by session, overnight daily bar) | C | |
| `electron/bridge/*.test.ts` (options open from the engine: `engineOptionsOpen` test double, parseLiveWants, holiday / overnight gating) | C | |
| `e2e/intraday.spec.ts` (extended 1D with overnight bars and overnight ticks; regular chart ignores them), `e2e/realtime.spec.ts` (pill overnight / pause), `e2e/mocks/*` | C | |
| Existing tests dated 2026-11-17..24 (before the switch) | R | unchanged and passing: the old schedule applies before `US_OVERNIGHT_FROM` |

## Review fixes (independent review of the first version)

Each item has a test written first and seen failing on the reviewed head (`6b73595`; engine: 15 of the 16 tests in
`engine/tests/test_23x5_review.py` failed there, the 16th confirms the calendar fact of item 6; renderer and bridge
tests likewise). Commits: `R` = the refactor commit (one rule for the daily bar a stored quote stands for), `F` = the
fix commit after it.

| # | Finding | Fix | Commit | Test |
|---|---|---|---|---|
| 1 | `services/reports/universe.py` `with_live_bar` still made an overnight quote the day's bar | `jobs._util.quote_bar_session` (one rule; `context.live_bar_session` delegates) used by `load_bars`, `with_live_bar` and the EOD bars | R, F | `test_1_universe_reports_never_take_an_overnight_quote_as_the_days_bar` |
| 2 | overnight change basis: missed stored closes cached all night, fallback = source's previous close (Friday's), stripped fields left a stale change in the renderer | `analytics/overnight.py` (the rules) + `repo/regular_closes.py` (stored closes re-read every 5 min, else the observed regular-hours price: closing snapshot, Questrade `lastTradePriceTrHrs`), explicit nulls without a basis; renderer `withLiveQuote` applies the nulls | F | `test_2_overnight_change_never_uses_the_sources_previous_close`, `test_2_stored_quotes_are_rebased_where_every_write_passes`; `test_sessions_23x5.py::test_patches_carry_the_session_and_overnight_change…` (the old "source's change stands" assertion corrected); `src/live/live.test.ts` (null change) |
| 3 | a late EOD built the daily bar from the overnight quote; post-market prints as close | `jobs/chains.py` `store_quote_bars`: close = the session's own metrics close (closing snapshot), else the quote; never a later session's quote | F | `test_3_a_late_eod_builds_the_bar_from_the_closing_snapshot_not_an_overnight_quote` |
| 4 | quote writes outside the hub stored unrebased overnight changes; fills took an overnight price as the close | the rules applied in `quotes_repo.upsert_quotes` / `merge_quotes` (every stored quote: chain stores, ingest, live persistence; ingest's own copy removed); `chain_metrics_row` / `stats_row` after-hours fills take close / change / volume only from the session bar | F | `test_2_stored_quotes_are_rebased_where_every_write_passes`, `test_4_an_after_hours_fill_never_takes_an_overnight_price_as_the_close`; `test_after_hours_fill.py` (a fill without a bar: no close) |
| 5 | Canadian bar fetching narrowed to 09:30–16:00 | `sessions.windows` gives Canada `pre` / `post` data hours (04:00–20:00, as before); `sessions.live` / `live_kind_at` keep its live session regular-only | F | `test_5_canadian_bars_keep_the_04_to_20_window_and_the_live_session_stays_regular` |
| 6 | post-market ran to 20:00 after an early close | `POST_LENGTH` 4 h after the close (17:00 after 13:00); no overnight session follows any early close 2026–2040 | F | `test_6_after_an_early_close_post_market_ends_at_17`, `test_6_no_overnight_session_follows_an_early_close` |
| 7 | Status / Dashboard "Market" said closed overnight | `GET /api/status` `market_session`; `MarketSessionBadge` with `SESSION_WORDS` (`src/live/session.ts`) | F | `test_7_status_says_the_session_as_the_pill_does`, `src/live/session.test.ts` |
| 8 | extended chart carried the old day's VWAP onto overnight live candles | bars carry `trade_date_end` (engine); live candles past it get no VWAP (per candle since F2, item B) | F, F2 | `test_8_bars_say_where_their_trade_date_ends`, `src/live/candles.test.ts` (next trade date) |
| 9 | 1D extended dropped Monday at 21:00 | in the overnight session the extended 1D/5D add the trade date that just closed | F | `test_9_the_1d_extended_view_keeps_the_previous_trade_date_overnight`; `test_intraday.py` overnight test |
| 10 | full-day `bars_on` per IBKR push | `RegularCloses` caches per basis session (TTL 5 min) | F | `test_10_the_basis_is_read_once_per_basis_date` |
| 11 | session tag from the last reconcile | `LiveHub._quote_rules`: the injected session at the tick's own time | F | `test_11_a_tick_is_tagged_with_the_session_at_its_own_time` |
| 12 | overnight movers without a trade time | an overnight row needs `last_trade_at` inside the session | F | `test_12_an_overnight_mover_needs_an_overnight_trade_time` |
| 13 | stale `IntradayBar.vwap` comment | corrected | F | — |
| 14 | stale last trades taken as overnight ticks | `overnight.stale_trade` in the hub and `merge_quotes`; Questrade patches carry `last_trade_at`, the bridge pushes TWS tick 45 / 88 | F | `test_14_a_quote_whose_last_trade_is_from_an_earlier_session_is_no_overnight_tick`, `electron/bridge/jobs.test.ts` `assembleQuote` |

| A | a late EOD archive (`archive_unarchived` → `repo/options.write_option_eod`) took the underlying from `quotes_latest` (an overnight price after 21:00) | `jobs/chains.session_underlying`: the session's regular close from `repo/regular_closes.py` (stored daily close, else the observed closing-snapshot / `lastTradePriceTrHrs` price), else the chain's own quote only when it is not a later session's (`quote_bar_session`), else NULL | F2 | `test_A_a_late_eod_archive_never_takes_an_overnight_underlying`, `test_A_a_late_archive_falls_back_to_the_chains_own_quote_of_the_session` |
| B | `liveVwapFor` dropped the VWAP of every live candle once the newest one crossed the trade-date end | `vwapValues(bars, liveVwap, trade_date_end)`: only live candles starting at/after the boundary get none; earlier ones keep theirs (`liveVwapFor` back to its original signature) | F2 | `src/live/candles.test.ts` "vwapValues across a trade-date boundary" |

| R2-1 | a stale overnight tick (trade fields dropped) sent no change fields, so field-wise merges kept the post-market change vs Friday | `LiveHub._quote_rules`: in the overnight session every patch carries change / change_pct / prev_close against the basis, from the tick's price or the price the hub holds; only the stale trade fields are dropped | F3 | `test_R2_1_a_stale_overnight_tick_still_moves_the_change_onto_the_overnight_basis` (ported from the reviewer's scratch test) |
| R2-2 | `DataTable` `LiveCell` ignored explicit null changes | `merge.liveField` — one rule for `withLiveQuote` and `LiveCell`: a null change / change_pct / prev_close clears the value | F3 | `src/live/live.test.ts` "liveField" |
| R2-3 | an intraday (15:45) metrics row could become the EOD close | `store_quote_bars`: noted closing price (`RegularCloses.noted`) → a closing snapshot's metrics close (`chain_final`) → the quote | F3 | `test_R2_3_eod_bar_close_prefers_the_closing_price_over_an_intraday_metrics_row` |
| R2-4 | final pushes after the EOD deadline were accepted | `ingest._check_final` rejects fetched_at ≥ `eod_deadline(day)` | F3 | `test_R2_4_a_final_push_after_the_eod_deadline_is_rejected` |
| R2-5 | docstring | 5D extended in the overnight session covers 6 trade dates | F3 | — |
| R2-6 | after-hours fill without a bar stored no close | `chains.fill_values`: the fill's own price / change / volume when observed for that session (`jobs._util.bar_session`), else the session's regular-hours price (`CLOSES.lookup`) with its change and no volume, else none; never overnight | F3 | `test_R2_6_a_fill_without_a_bar_takes_the_regular_hours_price_never_an_overnight_one` |

`F2` = the commit after `F` (follow-up review items A and B); `F3` = the commit after `F2` (second review).

## Count

Inventory rows: 59 changed (the 5 consolidated duplicates are among them) and 49 reviewed and left unchanged, each
with its reason above.

## Uncertain (depends on the venues once 23/5 trading is live)

- What Questrade and IBKR send overnight (whether Questrade's candles and Level 1 quotes include the overnight
  session; whether IBKR's SMART snapshots include Nasdaq / Arca overnight quotes; how their day volume resets). Every
  path accepts overnight data when it comes and shows nothing wrong when it does not.
- Whether a holiday's evening has an overnight session before the next trading day (modelled: yes, as on Sunday).
