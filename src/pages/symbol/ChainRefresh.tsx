// INTEGRATION.md §7 on a symbol page: the on-demand chain refresh from every connected chain source (one round per
// page, shared by the header chip and every options tab) and what a tab shows while the engine has no chain for the
// symbol. The wording is source-neutral; a source is named only when it is the one with a problem and no other source
// delivered a chain.
import { createContext, ReactNode, useCallback, useContext, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ApiError, api, invalidate, reloadAll } from "../../api/client";
import type { RefreshStatus } from "../../api/types";
import { AsyncErrorView, type ErrorView, Popover, SourceBadge } from "../../components/ui";
import { desktop } from "../../desktop";
import { summarize, type RefreshSummary } from "../../lib/refresh";
import { useBridgeStatus } from "../../state/desktop";

export const POLL_MS = 1500;

interface SymbolRefresh {
  sym: string; summary: RefreshSummary; retry: () => void;
  /** Fetches one listed expiry that has no stored chain (its own round); resolves true once a source delivered it. */
  fetchExpiry: (expiry: string) => Promise<boolean>;
  /** The rounds of single expiries started on this page, by expiry. */
  expiryRounds: Record<string, RefreshSummary>;
}
const Ctx = createContext<SymbolRefresh>({ sym: "", summary: { kind: "none" }, retry: () => undefined, fetchExpiry: async () => false, expiryRounds: {} });

export const useSymbolRefresh = (): SymbolRefresh => useContext(Ctx);

const delivered = (st: RefreshStatus) =>
  st.sources.filter((s) => s.state === "ok" || s.state === "no_options").map((s) => `${s.name}@${s.at}`);

/**
 * One refresh round, of the symbol's chain or (`expiry`) of one expiry: starts the engine's round — it fetches its own
 * sources (Questrade) — and then asks the bridge (main process) for IBKR with the round's strike band; the bridge
 * reports to the same round. The round is polled while a source is pending, and every query on the page reloads each
 * time a source delivered a chain (the first one is shown at once; a better second one replaces it). `onUpdate` gets
 * each reading and whether the bridge was asked and has not answered yet. Returns the stop function (leaving the page:
 * a refresh still queued behind other bridge work is no longer wanted).
 */
function runRound(sym: string, expiry: string | null, onUpdate: (st: RefreshStatus | null, bridgeAsked: boolean) => void): () => void {
  let alive = true;
  let timer: number | undefined;
  let bridgeAsked = false;
  let last: RefreshStatus | null = null;
  const seen = new Set<string>();
  const apply = (st: RefreshStatus) => {
    if (!alive) return;
    last = st;
    onUpdate(st, bridgeAsked);
    const fresh = delivered(st).filter((k) => !seen.has(k));
    fresh.forEach((k) => seen.add(k));
    if (fresh.length) { invalidate(`/api/symbol/${sym}`); reloadAll(); }
    window.clearTimeout(timer);
    if (st.pending) timer = window.setTimeout(poll, POLL_MS);
  };
  const poll = () => { void api.refreshStatus(sym, expiry).then(apply, () => { if (alive) timer = window.setTimeout(poll, POLL_MS * 2); }); };
  api.startRefresh(sym, expiry).then((st) => {
    // The bridge reports pending / its outcome to the round itself; read the round again once it answered.
    if (!desktop || !alive) { apply(st); return; }
    bridgeAsked = true;
    apply(st);
    const answered = () => { if (alive) { bridgeAsked = false; if (last) onUpdate(last, false); poll(); } };
    const one = expiry ? { expiry, moneyness: st.moneyness ?? 0.25 } : undefined;
    void desktop.refreshSymbol(sym, one).then(answered, answered);
  }, () => { if (alive) onUpdate(null, false); });
  return () => { alive = false; window.clearTimeout(timer); void desktop?.cancelRefresh(sym, expiry ?? undefined).catch(() => undefined); };
}

/**
 * Opening a symbol (or Retry) starts the symbol's round (runRound). A refresh IBKR could not run because the bridge was
 * not connected is asked again when it connects.
 */
function useRefreshRound(sym: string): { summary: RefreshSummary; status: RefreshStatus | null; retry: () => void } {
  const [round, setRound] = useState<{ status: RefreshStatus | null; bridgeAsked: boolean }>({ status: null, bridgeAsked: false });
  const [attempt, setAttempt] = useState(0);
  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  useEffect(() => {
    setRound({ status: null, bridgeAsked: false });
    return runRound(sym, null, (status, bridgeAsked) => setRound({ status, bridgeAsked }));
  }, [sym, attempt]);
  const { status, bridgeAsked } = round;

  const bridge = useBridgeStatus();
  // Connected, not paused, and IBKR's contract server reachable (a refresh that waited for it is asked again).
  const runnable = bridge !== null && bridge.tws === "connected" && bridge.paused === null && bridge.contractsAvailable;
  const wasRunnable = useRef(runnable);
  const ibkrWaiting = status?.sources.some((s) => s.name === "ibkr" && s.state === "unavailable") ?? false;
  useEffect(() => {
    const became = runnable && !wasRunnable.current;
    wasRunnable.current = runnable;
    if (became && ibkrWaiting) retry();
  }, [runnable, ibkrWaiting, retry]);

  return { summary: summarize(status, bridgeAsked), status, retry };
}

/** Rounds of single expiries (fetchExpiry): one per expiry at a time; all stopped when the symbol changes or the page goes. */
function useExpiryRounds(sym: string): Pick<SymbolRefresh, "fetchExpiry" | "expiryRounds"> {
  const [rounds, setRounds] = useState<Record<string, RefreshSummary>>({});
  const running = useRef(new Map<string, { stop: () => void; done: Promise<boolean> }>());
  useEffect(() => {
    const live = running.current;
    setRounds({});
    return () => { for (const r of live.values()) r.stop(); live.clear(); };
  }, [sym]);
  const fetchExpiry = useCallback((expiry: string): Promise<boolean> => {
    const cur = running.current.get(expiry);
    if (cur) return cur.done;
    let settle: (ok: boolean) => void = () => undefined;
    const done = new Promise<boolean>((resolve) => { settle = resolve; });
    const stop = runRound(sym, expiry, (st, bridgeAsked) => {
      const summary = st === null ? { kind: "failed" as const, text: "the engine did not start the refresh", details: [] } : summarize(st, bridgeAsked);
      setRounds((r) => ({ ...r, [expiry]: summary }));
      if (summary.kind === "pending" || summary.kind === "none") return;
      running.current.delete(expiry);
      settle(summary.kind === "ok");
    });
    running.current.set(expiry, { stop: () => { stop(); settle(false); }, done });
    return done;
  }, [sym]);
  return { fetchExpiry, expiryRounds: rounds };
}

export function SymbolRefreshProvider({ sym, children }: { sym: string; children: ReactNode }) {
  const { summary, retry } = useRefreshRound(sym);
  const { fetchExpiry, expiryRounds } = useExpiryRounds(sym);
  return (
    <Ctx.Provider value={{ sym, summary, retry, fetchExpiry, expiryRounds }}>
      <AsyncErrorView.Provider value={noChainView}>{children}</AsyncErrorView.Provider>
    </Ctx.Provider>
  );
}

export const fetchingText = (s: RefreshSummary) => (s.kind === "pending" && s.sources.length ? `Fetching chain (${s.sources.join(", ")})…` : "Fetching chain…");

export function RefreshChip() {
  const { summary: s } = useSymbolRefresh();
  switch (s.kind) {
    case "none":
    case "pending":
      return <span className="refresh-chip" role="status"><span className="spinner-dot" />{fetchingText(s)}</span>;
    case "ok":
      return <span className="refresh-chip pos" title="Chain refreshed just now; the best available chain is shown">✓ <SourceBadge source={s.source} delayed={s.delayed} /></span>;
    case "no-options": return <span className="refresh-chip" title="The chain sources list no options for this symbol">No listed options</span>;
    case "no-source":
      return <Link className="refresh-chip" to="/settings" title="Connect IB Gateway or Questrade in Settings → Data sources to fetch chains">No chain source connected</Link>;
    case "waiting":
      if (s.waitingFor === "market-hours") return <span className="refresh-chip" title={s.text}>IBKR: market hours only</span>;
      if (s.waitingFor === "contract-server") return <span className="refresh-chip" title={s.text}>IBKR: waiting for contract server</span>;
      return <span className="refresh-chip" title={s.text}>No chain source available</span>;
    case "failed": return <RefreshFailed text={s.text} details={s.details} />;
  }
}

/** The failed refresh says why (every source's reason) and offers a retry, instead of a bare warning. */
function RefreshFailed({ text, details }: { text: string; details: string[] }) {
  const { sym, retry } = useSymbolRefresh();
  const [open, setOpen] = useState(false);
  const close = useCallback(() => setOpen(false), []);
  return (
    <span className="pop-anchor">
      <button className="refresh-chip warn link-btn" aria-expanded={open} onClick={() => setOpen((o) => !o)} title={text}>Refresh failed ▾</button>
      <Popover open={open} onClose={close} align="right">
        <div className="refresh-pop" role="dialog" aria-label="Refresh failed">
          <p><b>Could not refresh {sym}’s option chain.</b></p>
          {details.map((d) => <p className="small" key={d}>{d}</p>)}
          <p className="muted small">Stored data is still shown.</p>
          <button className="btn btn-sm btn-primary" onClick={() => { setOpen(false); retry(); }}>Retry now</button>
        </div>
      </Popover>
    </span>
  );
}

/** The code the engine answers chain endpoints of a known symbol without a stored chain with ("no_options": it lists
 * none); null: another error. */
export function noChainCode(error: Error): "no_chain" | "no_options" | null {
  return error instanceof ApiError && (error.code === "no_chain" || error.code === "no_options") ? error.code : null;
}

const noChainView: ErrorView = (error, retry) => {
  if (error instanceof ApiError && error.code === "expiry_not_stored" && error.expiry) return <ExpiryFetchNotice expiry={error.expiry} />;
  const code = noChainCode(error);
  return code ? <NoChainNotice noOptions={code === "no_options"} onReload={retry} /> : null;
};

/**
 * In place of a view of one listed expiry without a stored chain (e.g. a link to it): fetches it (fetchExpiry; the page
 * reloads once a source delivered it) and says so, or why it could not.
 */
function ExpiryFetchNotice({ expiry }: { expiry: string }) {
  const { sym, fetchExpiry, expiryRounds } = useSymbolRefresh();
  useEffect(() => { void fetchExpiry(expiry); }, [fetchExpiry, expiry]);
  const s = expiryRounds[expiry] ?? { kind: "none" };
  if (s.kind === "none" || s.kind === "pending" || s.kind === "ok") {
    const via = s.kind === "pending" && s.sources.length ? ` (${s.sources.join(", ")})` : "";
    return <div className="info-box chain-notice" role="status"><span className="spinner-dot" /> Fetching {sym}’s {expiry} option chain{via}…</div>;
  }
  const why = s.kind === "no-options" ? "no listed options" : s.kind === "no-source" ? "no chain source connected" : s.text;
  return (
    <div className="info-box chain-notice">
      No option chain stored for {sym} {expiry} yet: {why}. <button className="btn btn-sm" onClick={() => void fetchExpiry(expiry)}>Try again</button>
    </div>
  );
}

/**
 * In place of an options view while the engine has no chain for the symbol: fetching, how to get it (no source
 * connected / every source failed), or that the symbol lists no options. `noOptions`: the engine knows it lists none.
 */
export function NoChainNotice({ noOptions = false, onReload }: { noOptions?: boolean; onReload?: () => void }) {
  const { sym, summary: s, retry } = useSymbolRefresh();
  if (s.kind === "none" || s.kind === "pending") {
    const via = s.kind === "pending" && s.sources.length ? ` (${s.sources.join(", ")})` : "";
    return (
      <div className="info-box chain-notice" role="status">
        <span className="spinner-dot" /> Fetching {sym}’s option chain{via}… <small>(usually 30–90 s)</small>
      </div>
    );
  }
  if (s.kind === "no-options" || noOptions) return <div className="info-box chain-notice">No listed options for {sym}.</div>;
  if (s.kind === "waiting" && s.waitingFor === "market-hours") {
    return <div className="info-box chain-notice">No option chain stored for {sym} yet. Option quotes update during market hours (no real-time options subscription).</div>;
  }
  if (s.kind === "waiting" && s.waitingFor === "contract-server") {
    return <div className="info-box chain-notice">No option chain stored for {sym} yet. IBKR’s contract server is unavailable; the chain is fetched automatically when it’s back.</div>;
  }
  if (s.kind === "no-source" || s.kind === "waiting") {
    return <div className="info-box chain-notice" title={s.kind === "waiting" ? s.text : undefined}>No option chain stored for {sym} yet. Connect IB Gateway or Questrade (<Link to="/settings">Settings → Data sources</Link>) to fetch it.</div>;
  }
  if (s.kind === "failed") {
    return (
      <div className="info-box chain-notice">
        Could not fetch {sym}’s option chain: {s.text}. <button className="btn btn-sm" onClick={retry}>Try again</button>
      </div>
    );
  }
  return (
    <div className="info-box chain-notice">
      No option chain stored for {sym} yet.{onReload && <> <button className="btn btn-sm" onClick={onReload}>Reload</button></>}
    </div>
  );
}
