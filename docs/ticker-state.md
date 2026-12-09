# Per-ticker view state

Every symbol tab keeps its view state while the user stays on the ticker: change a control, go to another tab of the
same symbol, come back, and the tab looks as you left it. Going to another symbol (or to a page outside the symbol
pages) starts that symbol at the defaults. Nothing here is saved to disk; the one stored preference, the chart's
volume-profile chip, stays what it was (a saved preference for every symbol).

## The mechanism (`src/state/tabState.tsx`)

One `ViewMemory` per symbol: `<SymbolViewState>` in `SymbolLayout`, mounted under the layout's `key={sym}`, so a new
symbol gets a new, empty memory. Each tab route is wrapped in `<TabView tab=…>` (the route registry in
`SymbolLayout`), which names the tab its controls belong to. A tab reaches the memory two ways:

- **`useTabState(key, initial)`** — a drop-in for `useState` for in-page controls. The value starts at the remembered
  one (else `initial`) and is remembered as it changes, under `tab:key`. Outside a symbol's pages it is plain local
  state. `DataTable` uses it for its sort, filters and hidden columns when given a `stateKey`.
- **The tab's URL query** (`useQueryValue`: chart range, chain expiry, GEX expiries…). `TabView` remembers the tab's
  query string; when the tab is opened without one (the sub-nav, "Open calculator →"), it restores the remembered
  string with a `replace` navigation *before* the tab mounts, so the tab fetches once, with the restored values (the
  location state, e.g. calculator legs handed over, is kept). A link that brings its own query wins and becomes the
  remembered one. URL state stays in the URL, so the current view reported to agents (INTEGRATION.md §10) still
  shows it.

A tab can read another tab's remembered query with **`useTabQuery(tab)`** (empty when it has none): the chart's gamma
overlays use the Gamma exposure tab's settings that way.

The calculator's legs stay in `LegsProvider` (`src/state/legs.tsx`), scoped to the symbol the same way.

## Inventory

Control → where it lives → stateful per ticker now? ("table" = the table's sort, column filters and hidden columns,
`DataTable stateKey`.)

| Tab | Control | Where it lives | Per ticker |
| --- | --- | --- | --- |
| Summary | Top trade ideas table | `table.ideas` (useTabState) | yes |
| Chart | Range, interval | URL `range`, `interval` (TabView; an old `ext` / `extended` parameter is ignored: intraday charts always show every session) | yes |
| Chart | SMA chips | `smas` (useTabState) | yes |
| Chart | VWAP chip (intraday, on by default) | `vwap` | yes |
| Chart | Gamma exposure and Gamma levels chips | `gex`, `gammaLevels` (their GEX settings: the Gamma exposure tab's remembered query) | yes |
| Chart | Volume profile chip | saved preference `chart.volumeProfile` (all symbols) | unchanged (saved) |
| Chart | Zoom / pan inside the chart (and the volume profile's window, which follows it) | the chart component | no (resets with the range) |
| Price action | Range | URL `range` | yes |
| Price action | Daily history table | `table.history` | yes |
| Dividends | Capture and history tables | `table.capture`, `table.dividends` | yes |
| Chain | Expiry | URL `expiry` | yes |
| Chain | Side, strikes (±10 / ±20 / all), greeks | `side`, `strikes`, `greeks` | yes |
| Activity | Expiry | URL `expiry` | yes |
| Activity | Top contracts table | `table.topContracts` | yes |
| Open interest | Expiry | URL `expiry` | yes |
| Open interest | Max pain, OI increases / decreases tables | `table.maxPain`, `table.increases`, `table.decreases` | yes |
| Gamma exposure | Expiries (set or single expiry), strike range, walls, sign model | URL `expiries`, `range`, `walls`, `sign_model` (the chart's gamma overlays and the tab's gamma clock and cash-out list use them too) | yes |
| Gamma exposure | Vanna & charm by-strike switch | `flowGreek` | yes |
| Gamma exposure | Cash-out tracker table | `table.cashout` | yes |
| Calculator | Legs | `LegsProvider` | yes (as before) |
| Calculator | Base expiry, template, evaluation date, IV shift, IV crush switch | `base`, `template`, `evalDays`, `ivShift`, `crush` | yes |
| Calculator | P/L by price table | `table.pl` | yes |
| Trade ideas | Strategy family (All / Verticals / …) | `family` | yes |
| Trade ideas | By-edge and by-win-rate tables | `table.edge`, `table.winRate` | yes |
| Straddle | (no inputs) ATM straddle table | `table.straddles` | yes |
| Volatility | Extra series (HV10 / HV60 / IV90) | `hv` | yes |
| Volatility | Constant-maturity table | `table.constantMaturity` | yes |
| Skew | Expiry | URL `expiry` | yes |
| Skew | Smile axis (by strike / by delta) | `smile` | yes |
| Skew → IV surface | Rows, colour | `surface.rows`, `surface.colour` | yes |
| Implied moves | Table | `table.moves` | yes |
| Vol seasonality | Table | `table.months` | yes |
| Earnings | Reaction statistics scope (last 12 / all) | `scope` | yes |
| Earnings | Strategy backtest entry, exit, lookback; the strategy whose trades are listed | `entry`, `exit`, `lookback`, `strategy` | yes |
| Earnings | Strategies, trades and history tables | `table.strategies`, `table.trades`, `table.history` | yes |
| Seasonality | Monthly and weekday tables | `table.months`, `table.weekdays` | yes |
| Events | (no controls) | — | — |
| Fundamentals | Statement, annual / quarterly | `statement`, `period` | yes |
| Fundamentals | Peers table | `table.peers` | yes |
| Insiders | Summary and transactions tables | `table.summary`, `table.transactions` | yes |
| News, About | (no controls) | — | — |

Not kept (by design): one-off notes (the "Added … to the calculator" and "Undo" notes), a table's page number, page
size and "show empty columns" switch, open popovers, scroll position, and the contract page (`/s/:sym/contract/:osi`,
not a tab).

## Adding a control

Keep its value in `useTabState("name", default)` (or in the URL with `useQueryValue`, when a link should be able to
set it); give a new non-trivial `DataTable` a `stateKey`; add a row to the inventory above.
