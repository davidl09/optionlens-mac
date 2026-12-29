# Gamma exposure: dealer sign models, walls and open interest

How `GET /api/symbol/{sym}/gex` (MCP: `symbol_gamma_exposure`) decides who is long and short each contract, and how to
read the result. Code: `engine/optionlens/analytics/gex.py` (`dealer_sign`, `walls`), `analytics/flow.py`,
`analytics/oi_estimate.py`. The endpoint's contract is in INTEGRATION.md §5 "Dealer positioning".

GEX of a contract = dealer sign × gamma × OI × 100 × spot² × 0.01 ($ per 1% move). Every model sees the same gamma and
OI; **only the sign differs**. +1 = dealers long the contract (long gamma), −1 = dealers short, 0 = not attributed.

## The models

| `sign_model` | Assumption | Call < spot | Call ≥ spot | Put ≤ spot | Put > spot | Uses trades? |
|---|---|---|---|---|---|---|
| `naive` (default) | Customers sell every call and buy every put | +1 | +1 | −1 | −1 | no |
| `covered_call` | Customers write calls at / above spot and buy puts; ITM calls belong to nobody | 0 | +1 | −1 | −1 | no |
| `otm_customer` | Customers buy OTM options on both sides; dealers are long the ITM ones | +1 | −1 | −1 | +1 | no |
| `flow` | Dealers are opposite each contract's recent customer trades | measured, else +1 | measured, else +1 | measured, else −1 | measured, else −1 | yes |

- Moneyness is the only test in `otm_customer` and `covered_call`. "Covered call" does not identify covered calls: no
  stock leg or trade is looked at.
- The sign is fixed at the current spot, for the flip search too: a contract keeps its side at every hypothetical price.
- No model excludes contracts for moneyness or size. Left out of all four: expired contracts, contracts without OI, and
  contracts with neither a source gamma nor an IV (`contracts_without_gamma`, `without_gamma`). `covered_call` also
  gives ITM calls zero weight.

### How `flow` signs a contract

1. Between two chain snapshots on one day, the contract's volume grew by *dv* (first snapshot of a day: the whole day's
   volume so far).
2. *dv* is split by where the **last trade** sits in the new snapshot's quote: customer buys = dv × (last − bid) /
   (ask − bid), clipped to 0–1; the rest are sells. At the ask: all buys; at the mid: half each. Without a last price or
   a usable quote it is not counted.
3. Buys and sells are summed over 14 calendar days. The contract is *measured* when at least 50 contracts were
   classified and |buys − sells| is at least 20% of them. Net bought: dealers −1. Net sold: dealers +1.
4. Every other contract keeps its **naive** sign. `flow_coverage` says how much of the OI is measured.

Limits:
- The measured sign is applied to the contract's **whole** OI, however small the flow was next to it.
- Opening and closing trades look the same: a customer selling out of a long call counts as a customer sale.
- One last trade classifies everything since the previous snapshot. Few snapshots a day = coarse signs.

## Why the levels diverge: SPX, 2026-12-28

Stored chain of 20:28 ET, spot 7418.97, all expiries, $bn per 1%. Gross gamma before any sign: calls 92.4, puts 73.6.

| Bucket | Gross | naive | covered_call | otm_customer |
|---|---|---|---|---|
| Calls ≥ spot | 57.5 | +57.5 | +57.5 | −57.5 |
| Calls < spot | 34.9 | +34.9 | 0 | +34.9 |
| Puts ≤ spot | 47.1 | −47.1 | −47.1 | −47.1 |
| Puts > spot | 26.5 | −26.5 | −26.5 | +26.5 |
| **Net** (from unrounded figures) | | **+18.7** | **−16.1** | **−43.2** |

`flow` on the same gamma:

| | Unmeasured (naive sign) | Measured, same sign as naive | Measured, opposite sign | Total |
|---|---|---|---|---|
| Calls | +30.2 | +26.5 | −35.7 | **+21.0** |
| Puts | −18.8 | −30.3 | +24.5 | **−24.6** |

**Naive does not over-count call GEX.** 92.4 against 21.0 is one gross figure signed two ways: `flow` moves 35.7 of
calls to dealer-short, and each moved dollar changes the total by two (92.4 − 2 × 35.7 = 21.0). The 4.4× compares a
gross figure with a netted one.

**The totals are small differences of large numbers.** `flow`'s −3.6 is 2% of the 166 gross; re-signing a few large
contracts changes its regime. Its own OI band that evening ran from −3.4 to +11.9. Treat it as "near zero", not as short
gamma.

### `otm_customer`: no flip is expected, not a bug

The gamma comes mostly from OTM calls above spot and from OTM puts below it, and this model makes dealers short both.
Here its profile is between −25 and −108 everywhere within ±20% of spot, so it never crosses zero: `flip` is null and
`flip_reason` says so. Use the model for how short dealers could be, not for a flip.

### `otm_customer`: the put wall's sign is not inverted

A wall is the strike with the largest **absolute** GEX and is reported with that model's sign. With `walls=sides` the put
wall is 7000 at −7.1, the same as naive. With `walls=largest` it is the 8000 put, which is ITM, so the model makes dealers
long: +7.2 (naive: −7.2). Likewise its `sides` call wall at 8000 is −6.9: dealers short an OTM call.

## Walls: `sides` and `largest`

- `sides` (default): call wall = largest |call GEX| at or **above** spot (resistance); put wall = largest |put GEX| at or
  **below** spot (support). Both can be one strike only when spot is exactly on it.
- `largest`: the largest |call GEX| and |put GEX| anywhere, each on its own. Both can be the same strike, on either side
  of spot. They are concentrations of gamma, not support and resistance.

| 2026-12-28 | `sides` call / put | `largest` call / put |
|---|---|---|
| naive | 8000 / 7000 | 7400 / 8000 |
| covered_call | 8000 / 7000 | 8000 / 8000 |
| otm_customer | 8000 / 7000 | 7400 / 8000 |
| flow | 8000 / 7250 | 8000 / 8000 |

So `flow` with both walls on 8000 is `walls=largest`. That strike holds almost equal call and put OI in the June
(97k / 91k), September (62k / 60k) and December 2027 (152k / 147k) expiries. Matched OI like that is typical of
combinations (boxes, synthetics), which carry little net gamma; no model recognises them. Naive's call wall is 7400
(7.0); `flow` signs those calls both ways, leaving −4.5, so 8000 (6.6) becomes its largest. These are far expiries: for
intraday levels use `expiries=near` or `week`.

## Which model for the intraday regime

**Use `expiries=near` (0–1 DTE) or `week` first; that matters as much as the model.** The default, `all`, includes
LEAPS gamma. Then:

- **Baseline: `naive`**, as the simplest rule and the one with the most logged history, not because it is proven. The
  scorecard (`/api/signals/scorecard`, `flip_regime`: mean 5-minute |return| below the flip over above it) calls it
  "useful" to 2026-12-24 (all symbols pooled, `near`: 1.33, n = 3,717; SPX, `all`: 1.36, n = 527), but:
  - SPX's moves above the flip come from one session for `all` (Dec 18: 34 moves, against 493 below over 9 sessions) and
    two for `near` and `week` (Dec 17 and 18). The verdict's minimum number of sessions counts all sessions, not each side's.
  - On the symbol-days that had moves on both sides of the flip (at least 5 each, adjusted for time of day) the ratio is
    1.01 for `near` (95% CI 0.95–1.14, 15 symbol-days), 1.02 for `week` (0.92–1.19, 17) and 1.18 for `all` (0.92–1.43, 9).
    So the flip has not been shown to separate calm from fast moves within a day; the pooled figure compares different
    days.
- **Cross-check: `flow`.** Pooled, `near`: 0.99, n = 208 over 2 sessions, "insufficient data".
- **When they disagree, there is no regime call.** `otm_customer` and `covered_call` are scenarios, not regime signals.

Did `flow` match the Dec 22–28 tape better? That period cannot tell (SPX, $bn):

- On Dec 22, the only day of the period with logged `flow` levels, both models were short gamma (day averages over all
  expiries: flow −28.9, naive −12.9). Naive stayed short on Dec 23 (−9.7) and Dec 24 (−1.5).
- On Dec 28 `flow` is short only over all expiries. It is **long** for `near` (+2.4), `week` (+3.8) and `30d` (+0.4), as
  naive is (+2.8, +17.0, +20.0).
- Naive's long gamma does come from the short expiries: +20.9 through Jan 7, −2.1 for the rest. They are real OI that
  the SPX chain did not hold before 0.1.70, so this is a change of coverage rather than an artifact; levels before and
  after 0.1.70 are not comparable.
- `flow`'s signs for those expiries rest on a single snapshot, taken after the close on Dec 28.

**Read `regime`, not `spot_above_flip`.** `regime` is the sign of net GEX at spot. "Above the flip = long gamma" holds
only when net GEX rises through the flip. `flow` can cross zero several times: here at about 7160 (to long), 7355 (to
short) and 7590 (to long). `flip` is the nearest, so spot is above it *and* dealers are short. The app's regime sentence
goes by the flip (`gexRegimeText`), so in this case it says "long gamma" while net GEX is negative.

## Open interest: cadence and staleness

OCC counts OI once per session; no source has intraday OI. A close's OI is available from about 07:00 ET the next trading
morning, and the engine derives `oi_asof` from the chain's fetch time by that rule (it is not a date the source reports).

| Chain fetched | OI is from |
|---|---|
| Trading day, 07:00 ET or later | the previous trading day's close |
| Trading day, before 07:00 | the close before that |
| Weekend or holiday | the last close before it |

Refreshing during the day or evening cannot bring newer OI. On Dec 28 at 21:00 ET the OI was from Dec 24, 13:00 (early
close; Dec 25 was a holiday, then the weekend): 104 hours old **and the latest that existed**. The Dec 28 close's OI
arrives on Dec 29 from about 07:00.

- `oi_stale`: newer OI is already published than the stored chain has. **Fetch the chain again.** False in the case above.
- `oi_age_hours`: hours since `oi_asof`. Can be large without being stale.
- `oi_warning`: one sentence; either that the OI is stale, or the range today's volume puts the flip and walls in.
- `oi_band`: net GEX, flip and walls if all of today's volume closed (`low`) or opened (`high`) positions.
- App: the OI badge turns amber when `oi_stale` or older than 72 hours; its tooltip is `oi_warning`.

## SPX, NDX, RUT: AM- and PM-settled contracts

These indices list some days twice: the monthly under the index's own root (SPX: AM-settled) and a contract of the same
strikes under the PM root (SPXW, NDXP, RUTW). Both are stored under their own OSI code (`analytics/roots.py`). GEX, open
interest and volume count both; prices, IVs and the calculator use the PM contract of such a day. An AM contract stops
counting at 09:30 ET on its expiry day, when it settles.

**0.1.70 dropped the AM contracts of those days (Questrade).** SPX OI for the January–May 2027 monthlies was 7.52M
contracts in the Dec 24 chain and 0.71M in the Dec 28 one, so every Dec 28 `expiries=all` figure above is without them.
The Dec 28 chain with the Dec 24 AM contracts put back:

| | Net in 0.1.70 | Net with AM contracts | Flip in 0.1.70 | Flip with AM contracts |
|---|---|---|---|---|
| naive | +18.7 | +16.8 | 7365 | 7383 |
| covered_call | −16.1 | −62.7 | 7449 | 7516 |
| otm_customer | −43.2 | −82.8 | none | none |
| flow | −3.6 | −5.6 | 7355 | 7479 |

`near` and `week` did not change: they held no monthly expiry.

Limits:
- Before the fix AM contracts were stored under the PM code. Where a day has no PM contract, that history is still read as
  the AM contract's. On days with both it stays with the PM contract, so `flow` can sign those days wrongly until the old
  trades leave its 14-day window. (If the AM trades are given to the AM contracts, `flow` above is about −25.)
- The IBKR bridge still sends one contract per day: the AM one, stored under the PM code.
