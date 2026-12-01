// GET /api/ingest/wants (INTEGRATION.md §6, version 2): strict parsing (a malformed section is an error, an absent
// optional section is "nothing wanted") and planning (what to enqueue now, given freshness and the
// attempt ledger so a symbol IBKR has no data for is not re-requested on every poll).
// Work that depends on the trading session (underlying stats, chain universe, closing chains) comes as one plan per
// market, each on its market's calendar; a single object (version 1) is read as one plan.
import { withMonthlies, type ChainShape } from "./chain";
import { MARKET_CODES, type MarketCode } from "./markets";
import { nyDate } from "./ny";
import type { TwsContract } from "./tws";

export interface Wants {
  /** IV30 / HV30 daily history to fetch per symbol, from `from` (YYYY-MM-DD). */
  ivHistory: { symbol: string; from: string }[];
  hvHistory: { symbol: string; from: string }[];
  /** How many symbols the engine keeps IV/HV history for (wanted or already current); null = not said. */
  historySymbols: number | null;
  /** One plan per market (none: nothing wanted). */
  underlyingStats: StatsWant[];
  chainUniverse: UniverseWant[];
  eodChains: EodWant[];
  optionBars: { symbol: string; sessions: string[]; shape: ChainShape }[];
  indexSymbols: string[];
  /** Index daily history (SPX, NDX, ..., VIX family) the engine is missing, from `from` (YYYY-MM-DD). */
  indexBars: { symbol: string; from: string }[];
  /** Daily adjusted + raw closes for the dividends of these stocks / ETFs, from `from` (absent = none). */
  dividendHistory: { symbol: string; from: string }[];
  onDemandMaxAgeS: number;
  /** Standard monthly expiry dates (YYYY-MM-DD) within a year per market: what a chain with monthlies adds (absent = none). */
  monthlyExpiries: Partial<Record<MarketCode, string[]>>;
}

/**
 * `asOfSession` (YYYY-MM-DD): an after-hours fill — outside the market's hours its session (the last completed one)
 * lacks this data, and these symbols' frozen values are stored as that session's (INTEGRATION.md §6); null =
 * the live session. `sessionDate`: the session the stats belong to (null: an engine that does not say).
 */
export interface StatsWant { symbols: string[]; maxAgeS: number; asOfSession: string | null; sessionDate: string | null }
export interface UniverseWant { symbols: string[]; maxAgeS: number; shape: ChainShape; asOfSession: string | null }
export interface EodWant { sessionDate: string; symbols: string[]; notBefore: number; deadline: number }

export class WantsError extends Error {
  constructor(message: string) { super(`invalid wants: ${message}`); this.name = "WantsError"; }
}

type Obj = Record<string, unknown>;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const SYMBOL_RE = /^[A-Z0-9.^_-]{1,15}$/;

function obj(v: unknown, path: string): Obj {
  if (typeof v !== "object" || v === null || Array.isArray(v)) throw new WantsError(`${path} must be an object`);
  return v as Obj;
}
function arr(v: unknown, path: string): unknown[] {
  if (!Array.isArray(v)) throw new WantsError(`${path} must be an array`);
  return v;
}
function symbols(v: unknown, path: string): string[] {
  return arr(v, path).map((s, i) => {
    if (typeof s !== "string" || !SYMBOL_RE.test(s.toUpperCase())) throw new WantsError(`${path}[${i}] is not a symbol`);
    return s.toUpperCase();
  });
}
function date(v: unknown, path: string): string {
  if (typeof v !== "string" || !DATE_RE.test(v)) throw new WantsError(`${path} must be YYYY-MM-DD`);
  return v;
}
function num(v: unknown, path: string, min: number, max: number): number {
  if (typeof v !== "number" || !Number.isFinite(v) || v < min || v > max) throw new WantsError(`${path} must be a number in [${min}, ${max}]`);
  return v;
}
function bool(v: unknown, path: string): boolean {
  if (typeof v !== "boolean") throw new WantsError(`${path} must be true or false`);
  return v;
}
function time(v: unknown, path: string): number {
  const t = typeof v === "string" ? Date.parse(v) : NaN;
  if (!Number.isFinite(t)) throw new WantsError(`${path} must be an ISO date-time`);
  return t;
}
const present = (v: unknown) => v !== undefined && v !== null;
function shape(o: Obj, path: string): ChainShape {
  return { expiries: Math.round(num(o.expiries, `${path}.expiries`, 1, 60)), moneyness: num(o.moneyness, `${path}.moneyness`, 0.01, 1) };
}

/** [{symbol, from}] (absent = []). */
function symbolsFrom(v: unknown, path: string): { symbol: string; from: string }[] {
  return present(v) ? arr(v, path).map((x, i) => {
    const o = obj(x, `${path}[${i}]`);
    return { symbol: symbols([o.symbol], `${path}[${i}].symbol`)[0], from: date(o.from, `${path}[${i}].from`) };
  }) : [];
}

/** The per-market plans of a section: a list (absent = none), or one object (version 1: a single plan). */
function plans<T>(v: unknown, path: string, one: (o: Obj, path: string) => T): T[] {
  if (!present(v)) return [];
  return Array.isArray(v) ? v.map((x, i) => one(obj(x, `${path}[${i}]`), `${path}[${i}]`)) : [one(obj(v, path), path)];
}

export function parseWants(raw: unknown): Wants {
  const w = obj(raw, "wants");
  const ivHistory = symbolsFrom(w.iv_history, "iv_history");
  const monthly = present(w.monthly_expiries) ? obj(w.monthly_expiries, "monthly_expiries") : {};
  const monthlyExpiries: Partial<Record<MarketCode, string[]>> = {};
  for (const m of MARKET_CODES) {
    if (present(monthly[m])) monthlyExpiries[m] = arr(monthly[m], `monthly_expiries.${m}`).map((d, i) => date(d, `monthly_expiries.${m}[${i}]`));
  }
  // a plan of a market with `monthlies`: its first expiries plus that market's monthly dates
  const planShape = (o: Obj, p: string): ChainShape => {
    const base = shape(o, p);
    if (!present(o.monthlies) || !bool(o.monthlies, `${p}.monthlies`)) return base;
    const market = MARKET_CODES.find((m) => m === o.market);
    return withMonthlies(base, market ? monthlyExpiries[market] : undefined);
  };
  const optionBars = present(w.option_bars) ? arr(w.option_bars, "option_bars").map((x, i) => {
    const o = obj(x, `option_bars[${i}]`);
    return {
      symbol: symbols([o.symbol], `option_bars[${i}].symbol`)[0],
      sessions: arr(o.sessions, `option_bars[${i}].sessions`).map((d, j) => date(d, `option_bars[${i}].sessions[${j}]`)),
      shape: shape(o, `option_bars[${i}]`),
    };
  }) : [];
  return {
    ivHistory,
    hvHistory: symbolsFrom(w.hv_history, "hv_history"),
    historySymbols: present(w.history_symbols) ? Math.round(num(w.history_symbols, "history_symbols", 0, 1e6)) : null,
    underlyingStats: plans(w.underlying_stats, "underlying_stats", (us, p) => ({
      symbols: symbols(us.symbols, `${p}.symbols`), maxAgeS: num(us.max_age_s, `${p}.max_age_s`, 1, 86_400 * 7),
      asOfSession: present(us.as_of_session) ? date(us.as_of_session, `${p}.as_of_session`) : null,
      sessionDate: present(us.session_date) ? date(us.session_date, `${p}.session_date`) : null,
    })),
    chainUniverse: plans(w.chain_universe, "chain_universe", (cu, p) => ({
      symbols: symbols(cu.symbols, `${p}.symbols`), maxAgeS: num(cu.max_age_s, `${p}.max_age_s`, 1, 86_400 * 7), shape: planShape(cu, p),
      asOfSession: present(cu.as_of_session) ? date(cu.as_of_session, `${p}.as_of_session`) : null,
    })),
    eodChains: plans(w.eod_chains, "eod_chains", (eod, p) => ({
      sessionDate: date(eod.session_date, `${p}.session_date`), symbols: symbols(eod.symbols, `${p}.symbols`),
      notBefore: time(eod.not_before, `${p}.not_before`), deadline: time(eod.deadline, `${p}.deadline`),
    })),
    optionBars,
    indexSymbols: present(w.index_symbols) ? symbols(w.index_symbols, "index_symbols") : [],
    indexBars: symbolsFrom(w.index_bars, "index_bars"),
    dividendHistory: symbolsFrom(w.dividend_history, "dividend_history"),
    onDemandMaxAgeS: present(w.chains_on_demand_max_age_s) ? num(w.chains_on_demand_max_age_s, "chains_on_demand_max_age_s", 0, 86_400) : 120,
    monthlyExpiries,
  };
}

// ---------------- planning ----------------

/** How long an attempted historical item (success or failure) is not re-requested. */
export const HIST_RETRY_MS = 20 * 3600_000;
/** How long a failed closing chain waits before another attempt within the window. */
export const EOD_RETRY_MS = 30 * 60_000;

export interface PlanContext {
  now: number;
  /** Epoch ms of the last successful push of this kind for a symbol, if any. */
  lastChainPush(symbol: string): number | undefined;
  lastStatsPush(symbol: string): number | undefined;
  /** True when the ledger has an attempt for `key` within `ms`. */
  attemptedWithin(key: string, ms: number): boolean;
}

export interface Plan {
  /** Closing chains due now, per market in its closing window (none: no market is in it). */
  eod: { sessionDate: string; symbols: string[] }[];
  /** Per market. `asOfSession`: an after-hours fill of that session (see StatsWant), else null. */
  universe: { symbols: string[]; shape: ChainShape; asOfSession: string | null }[];
  /** Per market. `sessionDate`: the session the stats are pushed for (null: the engine did not say). */
  stats: { symbols: string[]; asOfSession: string | null; sessionDate: string | null }[];
  indexQuotes: string[];
  indexBars: { symbol: string; from: string }[];
  optionBars: { symbol: string; sessions: string[]; shape: ChainShape }[];
  volHistory: { symbol: string; from: string; kind: "iv30" | "hv30" }[];
  dividendHistory: { symbol: string; from: string }[];
}

export const ledgerKey = {
  eod: (day: string, s: string) => `eod:${day}:${s}`,
  vol: (kind: "iv30" | "hv30", s: string) => `${kind}:${s}`,
  indexBars: (s: string) => `bars:${s}`,
  dividends: (s: string) => `divs:${s}`,
  optionBars: (s: string, sessions: string[]) => `obars:${s}:${[...sessions].sort().join(",")}`,
  /** One contract of an option-bars plan. */
  optionBar: (c: TwsContract, sessions: string[]) => `obar:${c.conId ?? `${c.symbol}${c.lastTradeDateOrContractMonth}${c.right}${c.strike}`}:${[...sessions].sort().join(",")}`,
};

const stale = (last: number | undefined, now: number, maxAgeS: number) => last === undefined || now - last >= maxAgeS * 1000;

export function planWants(w: Wants, c: PlanContext): Plan {
  const eodActive = w.eodChains.filter((e) => c.now >= e.notBefore && c.now <= e.deadline);
  const eodSet = new Set(eodActive.flatMap((e) => e.symbols));
  return {
    eod: eodActive.map((e) => ({
      sessionDate: e.sessionDate,
      symbols: e.symbols.filter((s) => !c.attemptedWithin(ledgerKey.eod(e.sessionDate, s), EOD_RETRY_MS)),
    })),
    universe: w.chainUniverse.map((cu) => ({
      symbols: cu.symbols.filter((s) => !eodSet.has(s) && stale(c.lastChainPush(s), c.now, cu.maxAgeS)),
      shape: cu.shape, asOfSession: cu.asOfSession,
    })),
    stats: w.underlyingStats.map((us) => ({
      symbols: us.symbols.filter((s) => stale(c.lastStatsPush(s), c.now, us.maxAgeS)),
      asOfSession: us.asOfSession, sessionDate: us.sessionDate,
    })),
    indexQuotes: w.indexSymbols,
    indexBars: w.indexBars.filter((x) => !c.attemptedWithin(ledgerKey.indexBars(x.symbol), HIST_RETRY_MS)),
    optionBars: w.optionBars.filter((o) => o.sessions.length > 0 && !c.attemptedWithin(ledgerKey.optionBars(o.symbol, o.sessions), HIST_RETRY_MS)),
    volHistory: ([["iv30", w.ivHistory], ["hv30", w.hvHistory]] as const).flatMap(([kind, list]) => list
      .filter((x) => !c.attemptedWithin(ledgerKey.vol(kind, x.symbol), HIST_RETRY_MS))
      .map((x) => ({ symbol: x.symbol, from: x.from, kind }))),
    dividendHistory: w.dividendHistory.filter((x) => !c.attemptedWithin(ledgerKey.dividends(x.symbol), HIST_RETRY_MS)),
  };
}

/** IBKR duration string covering `from` → `now`'s New York date (≤ 365 days in D, else whole years, max 10 Y). */
export function durationFor(from: string, now: Date): string {
  const days = Math.round((Date.parse(`${nyDate(now)}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / 86_400_000) + 1;
  if (days <= 1) return "2 D";
  if (days <= 365) return `${days} D`;
  return `${Math.min(10, Math.ceil(days / 365))} Y`;
}

/** GET /api/ingest/live-wants (INTEGRATION.md §9): the symbols on screen to snapshot while the bridge is the live fallback. */
/** `positions`: the engine wants the IBKR positions feed ("Show my positions" for IBKR; absent = an older engine: no).
 * `optionsOpen`: per market, whether its listed options trade now (the engine's session definition; a market it does
 * not name: no). */
export interface LiveWants { symbols: string[]; intervalMs: number; positions: boolean; optionsOpen: Partial<Record<MarketCode, boolean>> }

export function parseLiveWants(raw: unknown): LiveWants {
  const w = obj(raw, "live-wants");
  const open = w.options_open === undefined ? {} : obj(w.options_open, "live-wants.options_open");
  const optionsOpen: Partial<Record<MarketCode, boolean>> = {};
  for (const m of MARKET_CODES) if (open[m] !== undefined) optionsOpen[m] = bool(open[m], `live-wants.options_open.${m}`);
  return { symbols: symbols(w.symbols ?? [], "live-wants.symbols").slice(0, 50), intervalMs: num(w.interval_s, "live-wants.interval_s", 1, 3600) * 1000,
    positions: w.positions === true, optionsOpen };
}
