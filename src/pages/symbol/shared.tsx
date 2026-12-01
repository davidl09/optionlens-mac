// Pieces shared by several symbol tabs.
import { useEffect, useRef } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import type { ColumnDef, ExpiryInfo, IvHvZ, Leg, ReportRow, TradeIdea } from "../../api/types";
import { MoneyText } from "../../components/Money";
import { describeLeg } from "../../state/legs";
import { todayNY } from "../../lib/dates";
import { fmt, MONTHS } from "../../lib/format";
import { ivhvZClass, ivhvZHint } from "../../lib/ivhv";
import { NullValue } from "../../components/ui";
import { fetchingText, useSymbolRefresh } from "./ChainRefresh";

export function useSym(): string {
  const { sym = "" } = useParams();
  return sym.toUpperCase();
}

/** A single query-string value with a setter that keeps the other params (replace history). */
export function useQueryValue(key: string, fallback: string | null = null): [string | null, (v: string | null) => void] {
  const [sp, setSp] = useSearchParams();
  const value = sp.get(key) ?? fallback;
  const set = (v: string | null) => {
    const next = new URLSearchParams(sp);
    if (v === null || v === "") next.delete(key); else next.set(key, v);
    setSp(next, { replace: true });
  };
  return [value, set];
}

export function shortDate(iso: string): string {
  const [y, m, d] = iso.split("-");
  return `${MONTHS[Number(m) - 1]} ${Number(d)}${y !== String(new Date().getFullYear()) ? ` ’${y.slice(2)}` : ""}`;
}

/** "Nov 20" for an IV30 as-of date that is not today (NY), else null (today's value needs no date). */
export function ivAsOf(asof: string | null): string | null {
  return asof && asof !== todayNY() ? shortDate(asof) : null;
}

/** Expiries shown as pills; the rest of the listed ones are in the "More expiries" select. */
export const PILL_COUNT = 10;

const expiryTitle = (e: ExpiryInfo) =>
  `${e.expiry} · ${e.dte} DTE${e.is_monthly ? " · monthly" : ""}${e.stored === false ? " · not fetched yet: pick it to fetch its chain" : ` · ATM IV ${fmt(e.atm_iv, "vol")}`}`;

/** A select option for an expiry: "Jan 15 ’27 · 45d", "· not fetched" when no chain of it is stored. */
export const expiryOptionLabel = (e: ExpiryInfo) => `${shortDate(e.expiry)} · ${e.dte}d${e.stored === false ? " · not fetched" : ""}`;

/**
 * Picking an expiry: a stored one is applied at once; one without a stored chain is fetched first (its own refresh
 * round, ExpiryFetchStatus shows it) and applied once a source delivered it.
 */
export function useExpiryPick(expiries: ExpiryInfo[], onChange: (expiry: string) => void): (expiry: string) => void {
  const { fetchExpiry } = useSymbolRefresh();
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  return (expiry: string) => {
    if (expiries.find((e) => e.expiry === expiry)?.stored !== false) { onChange(expiry); return; }
    void fetchExpiry(expiry).then((ok) => { if (ok && alive.current) onChange(expiry); });
  };
}

/** The single-expiry fetches of `expiries` in progress or failed: "Jan 15 ’27: Fetching chain (Questrade)…". */
export function ExpiryFetchStatus({ expiries }: { expiries: ExpiryInfo[] }) {
  const { expiryRounds, fetchExpiry } = useSymbolRefresh();
  const shown = expiries.filter((e) => e.stored === false && expiryRounds[e.expiry] && expiryRounds[e.expiry].kind !== "ok");
  if (!shown.length) return null;
  return (
    <div className="expiry-fetches">
      {shown.map((e) => {
        const s = expiryRounds[e.expiry];
        const label = shortDate(e.expiry);
        if (s.kind === "pending" || s.kind === "none") return <span key={e.expiry} className="refresh-chip" role="status"><span className="spinner-dot" />{label}: {fetchingText(s)}</span>;
        if (s.kind === "ok") return null;
        const text = s.kind === "no-options" ? "no listed options" : s.kind === "no-source" ? "no chain source connected" : s.text;
        return (
          <span key={e.expiry} className="refresh-chip warn" title={text}>
            {label}: could not fetch the chain ({text}) <button className="btn btn-sm" onClick={() => void fetchExpiry(e.expiry)}>Try again</button>
          </span>
        );
      })}
    </div>
  );
}

export function ExpiryPills({ expiries, value, onChange, allowAll = false }: {
  expiries: ExpiryInfo[]; value: string | null; onChange: (expiry: string) => void; allowAll?: boolean;
}) {
  const pick = useExpiryPick(expiries, onChange);
  const { expiryRounds } = useSymbolRefresh();
  const pills = expiries.slice(0, PILL_COUNT);
  const more = expiries.slice(PILL_COUNT);
  const fetching = (e: ExpiryInfo) => e.stored === false && expiryRounds[e.expiry]?.kind === "pending";
  return (
    <>
      <div className="pills" role="tablist" aria-label="Expiry">
        {allowAll && <button role="tab" aria-selected={value === "all"} className={`pill ${value === "all" ? "active" : ""}`} onClick={() => onChange("all")}>All</button>}
        {pills.map((e) => (
          <button key={e.expiry} role="tab" aria-selected={value === e.expiry} title={expiryTitle(e)}
            className={`pill ${value === e.expiry ? "active" : ""} ${e.is_monthly ? "monthly" : ""} ${e.stored === false ? "unstored" : ""}`} onClick={() => pick(e.expiry)}>
            {fetching(e) ? <span className="spinner-dot" /> : null}{shortDate(e.expiry)}<span className="pill-sub">{e.dte}d</span>
          </button>
        ))}
        {more.length > 0 && (
          <select className={`pill more-expiries ${more.some((e) => e.expiry === value) ? "active" : ""}`} aria-label="More expiries"
            value={more.some((e) => e.expiry === value) ? value ?? "" : ""} onChange={(ev) => { if (ev.target.value) pick(ev.target.value); }}>
            <option value="">More expiries ({more.length})…</option>
            {more.map((e) => <option key={e.expiry} value={e.expiry} title={expiryTitle(e)}>{expiryOptionLabel(e)}{e.is_monthly ? " · monthly" : ""}</option>)}
          </select>
        )}
      </div>
      <ExpiryFetchStatus expiries={expiries} />
    </>
  );
}

export const IDEA_COLUMNS: ColumnDef[] = [
  { key: "label", label: "Strategy", fmt: "text" },
  { key: "family", label: "Family", fmt: "badge", default_hidden: true },
  { key: "legs", label: "Legs", fmt: "text" },
  { key: "expiry", label: "Expiry", fmt: "date" },
  { key: "cost", label: "Cost / credit", fmt: "money", description: "Net debit (+) or credit (−) per position" },
  { key: "max_profit", label: "Max profit", fmt: "money", description: "Empty = unlimited" },
  { key: "max_loss", label: "Max loss", fmt: "money", description: "Empty = unlimited" },
  { key: "pop", label: "PoP", fmt: "pct", description: "Probability of profit at expiry (lognormal, IV)" },
  { key: "ev_hv", label: "EV (HV)", fmt: "money", description: "Expected value using 30-day historical volatility, plus the implied earnings move when earnings fall before expiry (EV (HV + earnings))" },
  { key: "edge", label: "Edge", fmt: "pct_signed", description: "EV(HV) ÷ max loss" },
  { key: "note", label: "Note", fmt: "text" },
];

export const ideasAsRows = (ideas: TradeIdea[]) => ideas as unknown as ReportRow[];

/** "Added +1 C 350 2026-12-18 @ $4.20 · 2 legs in calculator · Open calculator →" after a click added a leg. A leg
 *  without a price follows the live mid in the calculator. */
/** What a chain / surface click did to the calculator: added a leg, or removed a contract's legs. */
export interface LegChange { leg: Leg; removed?: boolean }

export function LegToast({ sym, change, count, onDismiss }: { sym: string; change: LegChange; count: number; onDismiss: () => void }) {
  const { leg, removed } = change;
  return (
    <div className="leg-toast" role="status">
      {removed
        ? <>Removed <b>{describeLeg(leg)}</b></>
        : <>Added <b>{describeLeg(leg)}</b> {leg.price == null ? "at the live mid" : <>@ <MoneyText value={leg.price} /></>}</>} · {count} leg{count === 1 ? "" : "s"} in calculator
      <Link className="btn btn-sm btn-primary" to={`/s/${sym}/calculator`}>Open calculator →</Link>
      <button className="btn btn-sm btn-ghost" onClick={onDismiss} aria-label="Dismiss">×</button>
    </div>
  );
}

/** The IV/HV z-score as a stat value: coloured when rich / cheap, the reason as the hint when there is none. */
export function IvHvZValue({ z }: { z: IvHvZ }) {
  if (z.z === null) return <NullValue hint={ivhvZHint(z)} />;
  return <span className={ivhvZClass(z.z)} data-testid="ivhv-z">{fmt(z.z, "zscore")}</span>;
}
