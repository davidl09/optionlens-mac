// Option-chain planning and assembly (pure): which underlying contract, which expiries and strikes,
// and how accumulated ticks become the POST /api/ingest/chain body (INTEGRATION.md §6).
import type { IngestChain, IngestContract, IngestUnderlying, ReferencePrice } from "./ingest";
import { listingOf } from "./markets";
import { nyYmd } from "./ny";
import { bestPrice, quoteSides, type QuoteSnapshot } from "./ticks";
import type { OptionParams, TwsContract } from "./tws";

/** Cash-settled indices (and the VIX family) and their listing exchange at IBKR. */
const INDEX_EXCHANGE: Record<string, string> = {
  SPX: "CBOE", XSP: "CBOE", NDX: "NASDAQ", RUT: "RUSSELL", VIX: "CBOE", VIX9D: "CBOE", VIX3M: "CBOE", VIX6M: "CBOE", DJX: "CBOE",
};

/** The underlying of the engine's `symbol` as IBKR names it (markets.ts: US and Canadian listings; the indices). */
export function underlyingContract(symbol: string): TwsContract {
  const sym = symbol.toUpperCase();
  const idx = INDEX_EXCHANGE[sym];
  if (idx) return { symbol: sym, secType: "IND", exchange: idx, currency: "USD" };
  const l = listingOf(sym);
  return { symbol: l.ticker, secType: "STK", exchange: "SMART", currency: l.currency, ...(l.primaryExchange ? { primaryExchange: l.primaryExchange } : {}) };
}

/** The contracts to ask IBKR's contract server for `symbol`'s underlying, in order: the first it knows is the listing. */
export function underlyingCandidates(symbol: string): TwsContract[] {
  const und = underlyingContract(symbol);
  return und.secType === "STK" ? [und, ...listingOf(symbol).tickerAliases.map((t) => ({ ...und, symbol: t }))] : [und];
}

/** The request for the option contracts of one expiry of `symbol`: on its market's option exchange, in its currency. */
export function optionContractsRequest(symbol: string, und: TwsContract, e: ExpiryPick): TwsContract {
  const l = listingOf(symbol);
  return {
    symbol: und.symbol, secType: "OPT", exchange: e.exchange ?? l.optionExchange, currency: l.currency,
    lastTradeDateOrContractMonth: e.expiry, tradingClass: e.tradingClass, multiplier: e.multiplier,
  };
}

/**
 * The option parameters of `symbol`'s option exchange (SMART for OPRA, CDE for the Montréal Exchange), else all: the
 * other exchanges repeat them. A cash index's trading classes can be split across exchanges (SPX on SMART, the SPXW
 * dailies and weeklies on CBOE only): for an index, a class its option exchange does not list is taken from the first
 * other exchange that does, so the near expiries are not lost.
 */
export function optionRows(params: OptionParams[], symbol: string): OptionParams[] {
  const exchange = listingOf(symbol).optionExchange;
  const rows = params.filter((p) => p.exchange === exchange);
  if (!rows.length) return params;
  if (!INDEX_EXCHANGE[symbol.toUpperCase()]) return rows;
  const classes = new Set(rows.map((p) => p.tradingClass));
  const extra = params.filter((p) => p.exchange !== exchange && !classes.has(p.tradingClass) && classes.add(p.tradingClass));
  return [...rows, ...extra];
}

/**
 * Which expiries and strikes a chain covers: the first `expiries` listed ones plus the listed standard `monthlies`
 * (YYYY-MM-DD, the engine's dates of the symbol's market: GET /api/ingest/wants monthly_expiries), strikes within
 * ±`moneyness` of spot; with `expiry` (YYYY-MM-DD) that one expiry alone (an on-demand fetch of an expiry the user
 * picked, INTEGRATION.md §7).
 */
export interface ChainShape { expiries: number; moneyness: number; monthlies?: readonly string[]; expiry?: string }
/** On-demand refresh and closing (EOD) chains: first 8 expiries (plus the monthlies within a year: withMonthlies),
 * strikes within ±25% of spot. */
export const FULL_CHAIN: ChainShape = { expiries: 8, moneyness: 0.25 };

export const withMonthlies = (shape: ChainShape, monthlies: readonly string[] | undefined): ChainShape =>
  (monthlies?.length ? { ...shape, monthlies } : shape);

/** One expiry (YYYY-MM-DD) fetched on demand, strikes within ±`moneyness` (the engine's band for it). */
export const oneExpiry = (expiry: string, moneyness: number): ChainShape => ({ expiries: 1, moneyness, expiry });

/** `exchange`: set when the class came from another exchange than the listing's option exchange (optionRows). */
export interface ExpiryPick { expiry: string; tradingClass: string; multiplier: string; exchange?: string }

const ymd = (iso: string) => iso.replaceAll("-", "");

/** Of expiries sorted ascending (YYYYMMDD), those `shape` covers (ChainShape). */
export function chooseExpiries<T extends { expiry: string }>(sorted: T[], shape: ChainShape): T[] {
  if (shape.expiry !== undefined) return sorted.filter((e) => e.expiry === ymd(shape.expiry as string));
  const monthly = new Set((shape.monthlies ?? []).map(ymd));
  return sorted.filter((e, i) => i < shape.expiries || monthly.has(e.expiry));
}

/** Every expiry (YYYYMMDD) of the rows of `symbol`'s option exchange (optionRows) on or after `now`'s New York date, ascending. */
function openExpiries(params: OptionParams[], symbol: string, now: Date): Map<string, ExpiryPick> {
  const { optionClass: standard, optionExchange } = listingOf(symbol);
  const todayKey = nyYmd(now);
  const best = new Map<string, ExpiryPick>();
  for (const p of optionRows(params, symbol)) {
    for (const e of p.expirations) {
      if (!/^\d{8}$/.test(e) || e < todayKey) continue;
      const cur = best.get(e);
      if (!cur || (p.tradingClass === standard && cur.tradingClass !== standard)) best.set(e, { expiry: e, tradingClass: p.tradingClass, multiplier: p.multiplier, ...(p.exchange !== optionExchange ? { exchange: p.exchange } : {}) });
    }
  }
  return new Map([...best.entries()].sort(([a], [b]) => a.localeCompare(b)));
}

/**
 * The expiries of the engine's `symbol` that `shape` covers (chooseExpiries), on or after `now`'s New York date
 * (YYYYMMDD compare), from the rows of its option exchange (optionRows). When an expiry is listed under several
 * trading classes (SPX monthly AM vs SPXW PM; an adjusted Montréal Exchange class) the standard class of the listing wins.
 */
export function pickExpiries(params: OptionParams[], symbol: string, now: Date, shape: ChainShape): ExpiryPick[] {
  return chooseExpiries([...openExpiries(params, symbol, now).values()], shape);
}

/** Every unexpired expiry IBKR lists for `symbol` (YYYY-MM-DD), ascending: the engine offers them all (IngestChain.listed_expiries). */
export function listedExpiries(params: OptionParams[], symbol: string, now: Date): string[] {
  return [...openExpiries(params, symbol, now).keys()].map((e) => isoDate(e) as string);
}

export function inMoneyness(strike: number, spot: number, moneyness: number): boolean {
  return strike >= spot * (1 - moneyness) && strike <= spot * (1 + moneyness);
}

/** Option contracts (from contract details) within the strike band, sorted by expiry, strike, right. */
export function selectContracts(all: TwsContract[], spot: number, moneyness: number): TwsContract[] {
  const seen = new Set<string>();
  return all
    .filter((c) => c.secType === "OPT" && c.strike !== undefined && c.right !== undefined && c.lastTradeDateOrContractMonth !== undefined && inMoneyness(c.strike, spot, moneyness))
    .filter((c) => { const k = contractKey(c); if (seen.has(k)) return false; seen.add(k); return true; })
    .sort((a, b) => contractKey(a).localeCompare(contractKey(b)));
}

export function contractKey(c: TwsContract): string {
  return `${c.lastTradeDateOrContractMonth ?? ""}|${String(c.strike ?? 0).padStart(12, "0")}|${c.right ?? ""}`;
}

/** YYYYMMDD → YYYY-MM-DD (TWS sometimes appends a time; only the date part is used). */
export function isoDate(twsDate: string): string | null {
  const m = /^(\d{4})(\d{2})(\d{2})/.exec(twsDate.trim());
  return m ? `${m[1]}-${m[2]}-${m[3]}` : null;
}

/** `rthClose`: the regular-session close, sent with closing chains (the engine archives with it). */
/**
 * The chain's underlying: TWS's price, else the regular-session close (closing chains), else the engine's reference
 * price (marked `reference`, stamped with its own time). Null without any.
 */
export function assembleUnderlying(q: QuoteSnapshot, ts: string, rthClose: number | null = null, reference: ReferencePrice | null = null): IngestUnderlying | null {
  const live = bestPrice(q) ?? rthClose;
  const price = live ?? reference?.price ?? null;
  if (price === null) return null;
  const base = { price, ...quoteSides(q.bid, q.ask), open: q.open, high: q.high, low: q.low, prev_close: q.close, volume: q.volume, ts, rth_close: rthClose };
  return live === null && reference ? { ...base, ts: reference.ts, reference: true } : base;
}

/** TWS gave something usable for the contract: a quote side, a last price or a model IV. */
export function isQuoted(q: QuoteSnapshot): boolean {
  const { bid, ask } = quoteSides(q.bid, q.ask);
  return bid !== null || ask !== null || q.last !== null || (q.greeks?.iv ?? null) !== null;
}

/**
 * One contract row; null only for a malformed contract. A contract TWS sent nothing for is still posted
 * (every field null, never 0), so its strike and expiry appear in the chain as "no quote".
 */
export function assembleContract(c: TwsContract, q: QuoteSnapshot): IngestContract | null {
  const expiry = isoDate(c.lastTradeDateOrContractMonth ?? "");
  if (!expiry || c.strike === undefined || !(c.strike > 0) || (c.right !== "C" && c.right !== "P")) return null;
  const g = q.greeks;
  const oi = (c.right === "C" ? q.callOi : q.putOi) ?? q.oi;
  const { bid, ask } = quoteSides(q.bid, q.ask);
  return {
    expiry, strike: c.strike, right: c.right, bid, ask, last: q.last,
    last_ts: q.last !== null && q.lastTime !== null ? new Date(q.lastTime).toISOString() : null,
    volume: q.volume, oi,
    iv: g?.iv ?? null, delta: g?.delta ?? null, gamma: g?.gamma ?? null, theta: g?.theta ?? null, vega: g?.vega ?? null,
  };
}

/** Per expiry: contracts IBKR listed in the strike band, and how many of them TWS quoted. */
export interface ExpiryCoverage { expiry: string; contracts: number; quoted: number }

export function expiryCoverage(expiries: string[], quotes: { contract: TwsContract; quote: QuoteSnapshot }[]): ExpiryCoverage[] {
  const by = new Map(expiries.map((e) => [e, { expiry: isoDate(e) ?? e, contracts: 0, quoted: 0 }]));
  for (const { contract, quote } of quotes) {
    const row = by.get(contract.lastTradeDateOrContractMonth ?? "");
    if (!row) continue;
    row.contracts += 1;
    if (isQuoted(quote)) row.quoted += 1;
  }
  return [...by.values()];
}

export interface ChainMeta {
  symbol: string; fetchedAt: string; final: boolean; sessionDate: string | null; underlyingDelayed: boolean;
  /** When the saved contract list the chain was built from was fetched (IBKR's contract server unavailable); null: listed now. */
  listedAt?: string | null;
  /** Every unexpired expiry IBKR lists (YYYY-MM-DD); null: not known (a saved contract list). */
  listedExpiries?: string[] | null;
  /** The chain of this one expiry (YYYY-MM-DD), fetched on demand; null: a chain of the symbol. */
  expiry?: string | null;
}

export function assembleChain(meta: ChainMeta, underlying: IngestUnderlying, quotes: { contract: TwsContract; quote: QuoteSnapshot }[]): IngestChain {
  if (meta.final && !meta.sessionDate) throw new Error("a final chain needs its session date");
  const contracts = quotes.map((x) => assembleContract(x.contract, x.quote)).filter((c): c is IngestContract => c !== null);
  return {
    source: "ibkr", symbol: meta.symbol, fetched_at: meta.fetchedAt, final: meta.final,
    ...(meta.final && meta.sessionDate ? { session_date: meta.sessionDate } : {}),
    delayed: meta.underlyingDelayed || quotes.some((x) => x.quote.delayed),
    contracts_from_cache: (meta.listedAt ?? null) !== null, contracts_listed_at: meta.listedAt ?? null,
    listed_expiries: meta.listedExpiries ?? null,
    ...(meta.expiry ? { expiry: meta.expiry } : {}),
    underlying, contracts,
  };
}
