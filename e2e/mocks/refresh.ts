// The engine's on-demand refresh rounds (INTEGRATION.md §7), stateful like the engine: POST /api/symbol/{sym}/refresh
// starts a round (with Questrade when a test sets `questradeRefresh`), the fake bridge reports to
// /api/ingest/refresh-result, GET reads the round.
import type { RefreshSource, RefreshStatus } from "../../src/api/types";

const AT = "2026-11-19T15:45:00-05:00";
const rounds = new Map<string, RefreshStatus>();
/** What Questrade's part of a new round is (null: Questrade not connected). */
let questrade: Partial<RefreshSource> | null = null;

/** Expiries a round of one expiry has delivered (their chains are then served: symbol.ts listedExpiries). */
export const fetchedExpiries = new Set<string>();

export function resetRefresh(q: Partial<RefreshSource> | null = null): void {
  rounds.clear();
  fetchedExpiries.clear();
  questrade = q;
}

const BRIDGE_STATES: Record<string, RefreshSource["state"]> = {
  pending: "pending", refreshed: "ok", fresh: "ok", "no-options": "no_options", unavailable: "unavailable", failed: "failed",
};

function finish(r: RefreshStatus): RefreshStatus {
  r.pending = r.sources.some((s) => s.state === "pending");
  const ok = r.sources.find((s) => s.state === "ok");
  r.served = ok ? { source: ok.name === "questrade" ? "questrade" : "ibkr", fetched_at: AT, delayed: false } : null;
  return r;
}

const attempt = (name: string, o: Partial<RefreshSource>): RefreshSource =>
  ({ name, state: "ok", at: AT, message: null, waiting_for: null, reason: null, ...o });

const key = (sym: string, expiry: string | null) => (expiry ? `${sym}:${expiry}` : sym);

/** A round of one expiry: Questrade is pending until the round is read once more, then delivers that expiry. */
export function start(sym: string, expiry: string | null = null): RefreshStatus {
  const delivers = expiry !== null && questrade !== null && (questrade.state ?? "ok") === "ok";
  const qt = questrade && (delivers ? attempt("questrade", { ...questrade, state: "pending" }) : attempt("questrade", questrade));
  const r: RefreshStatus = { symbol: sym, expiry, moneyness: expiry ? 0.4 : null, started_at: AT, pending: false, sources: qt ? [qt] : [], served: null };
  rounds.set(key(sym, expiry), r);
  return finish(r);
}

export function status(sym: string, expiry: string | null = null): RefreshStatus {
  const r = rounds.get(key(sym, expiry));
  if (!r) return { symbol: sym, expiry, moneyness: null, started_at: null, pending: false, sources: [], served: null };
  const qt = r.sources.find((s) => s.name === "questrade");
  if (expiry && qt?.state === "pending") { qt.state = "ok"; fetchedExpiries.add(expiry); }
  return finish(r);
}

export function report(body: { symbol: string; status: string; message?: string | null; waiting_for?: RefreshSource["waiting_for"]; expiry?: string }): RefreshStatus {
  const sym = body.symbol.toUpperCase();
  const r = rounds.get(key(sym, body.expiry ?? null)) ?? start(sym, body.expiry ?? null);
  const a = attempt("ibkr", { state: BRIDGE_STATES[body.status], message: body.message ?? null, waiting_for: body.waiting_for ?? null });
  r.sources = [...r.sources.filter((s) => s.name !== "ibkr"), a].sort((x, y) => x.name.localeCompare(y.name));
  return finish(r);
}
