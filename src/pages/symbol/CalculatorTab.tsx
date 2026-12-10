// Strategy payout calculator: legs editor, templates, eval-date & IV-shift sliders, payoff chart, metrics. Prices follow
// the pricing rule of lib/calcPricing.ts (your pinned price ?? live mid ?? stored mid) and re-price live, ≤ 2/s.
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../../api/client";
import type { CalcLeg, CalcRequest, CalcResult, Chain, ColumnDef, ExpiryInfo, Leg, ReportRow, StrategyTemplate } from "../../api/types";
import { ApiError } from "../../api/client";
import { useApi, useLatest } from "../../api/useApi";
import { Payoff } from "../../components/charts/Payoff";
import { DataTable } from "../../components/DataTable";
import { StatGrid } from "../../components/StatGrid";
import { AsOf, Async, Card, Empty, ErrorBox, Spinner } from "../../components/ui";
import { addDays, daysBetween, todayNY } from "../../lib/dates";
import { fmt, signClass } from "../../lib/format";
import { calcRequest, isPinned, keepPriceRange, type IvOrigin, type PricedLeg, priceLegs, type Range, type StoredQuote, structureKey, unpinned } from "../../lib/calcPricing";
import { nearest } from "../../lib/indicators";
import { isFlowing, liveStore, streamedWord, useLive, useLiveStatus, useThrottled } from "../../live";
import { earningsNote, EV_FORECAST, evLabel, evTitle, legIvNotes, volBasisText } from "../../lib/calcEvent";
import { useLegs } from "../../state/legs";
import { ExpiryFetchStatus, useExpiryPick, useSym } from "./shared";
import { moneyStyleOf } from "../../lib/markets";
import { MoneyText } from "../../components/Money";
import { useTabState } from "../../state/tabState";

/** The expiries with a stored chain (the expiry lists also hold listed ones not fetched yet). */
const storedOnly = (expiries: ExpiryInfo[]) => expiries.filter((e) => e.stored !== false);

/** Default base expiry for templates: the first stored one ≥ 21 DTE, else the last stored one. */
function defaultBase(expiries: ExpiryInfo[]): string | null {
  const stored = storedOnly(expiries);
  return (stored.find((e) => e.dte >= 21) ?? stored[stored.length - 1])?.expiry ?? null;
}

/**
 * Template legs on the listed strikes of the base chain. Mirrors the server's push-outward rule: legs with
 * different offsets land on distinct strikes in the direction of their offset (nearest strike to spot is the anchor).
 * Calendar legs keep distinct expiries (base shifts earlier if needed). Returns null when that is impossible.
 */
export function instantiateTemplate(t: StrategyTemplate, spot: number, expiries: ExpiryInfo[], base: string, strikes: number[]): Leg[] | null {
  const maxIdx = Math.max(0, ...t.legs.map((l) => l.expiry_index ?? 0));
  const baseIdx = Math.min(Math.max(0, expiries.findIndex((e) => e.expiry === base)), expiries.length - 1 - maxIdx);
  if (baseIdx < 0) return null;
  const grid = [...strikes].sort((x, y) => x - y);
  if (t.legs.some((l) => l.kind === "option") && !grid.length) return null;
  const anchor = Math.max(0, grid.indexOf(nearest(grid, spot) ?? 0));
  // strike index per (right, offset): walk outward from the anchor so each further offset takes a further strike
  const idxFor = new Map<string, number>();
  for (const right of ["C", "P"]) {
    const offs = [...new Set(t.legs.filter((l) => l.kind === "option" && (l.right ?? "C") === right).map((l) => l.strike_offset_pct ?? 0))];
    for (const dir of [1, -1]) {
      let prev = anchor;
      for (const off of offs.filter((o) => o * dir > 0).sort((x, y) => dir * (x - y))) {
        let i = grid.indexOf(nearest(grid, spot * (1 + off)) ?? 0);
        i = dir > 0 ? Math.max(i, prev + 1) : Math.min(i, prev - 1);
        if (i < 0 || i >= grid.length) return null;
        idxFor.set(`${right}${off}`, i);
        prev = i;
      }
    }
    idxFor.set(`${right}0`, anchor);
  }
  return t.legs.map((l): Leg => {
    if (l.kind === "stock") return { kind: "stock", qty: l.qty };
    const right = l.right ?? "C";
    return { kind: "option", right, qty: l.qty, expiry: expiries[baseIdx + (l.expiry_index ?? 0)].expiry, strike: grid[idxFor.get(`${right}${l.strike_offset_pct ?? 0}`) as number] };
  });
}

type Streamed = "live" | "delayed";

/** The tag text: your price / IV, the streamed word ("live" or "delayed": streamedWord), "stored", or "from price" (an
 *  IV solved from the price you typed). An IV carries its price's word: both come from the same quote. */
function originText(what: "price" | "iv", from: IvOrigin, word: Streamed): string {
  if (from === "user") return what === "iv" ? "your IV" : "your price";
  if (from === "price") return "from price";
  return from === "live" ? word : "stored";
}

function originTitle(what: "price" | "iv", from: IvOrigin, stock: boolean, word: Streamed, used?: CalcLeg | null): string {
  if (from === "user") return `Your ${what === "iv" ? "IV" : "price"}: pinned, live updates leave it alone (Reset to live to follow the market again)`;
  const feed = word === "delayed" ? " (the quote feed is delayed)" : "";
  if (what === "iv") {
    if (used?.iv_from === "source") return "The feed's IV: the contract has no price to solve one from";
    const price = from === "price" ? "your price" : from === "live" ? `the ${word} mid${feed}` : "the stored chain's mid";
    const at = used?.iv_spot != null ? ` at the underlying price ${fmt(used.iv_spot, "num2")} when it was quoted` : " at the underlying price when it was quoted";
    return `Solved from ${price}${at} (Black-Scholes)`;
  }
  if (stock) return from === "live" ? `The ${word} underlying price${feed}` : "The stored underlying price";
  return from === "live" ? `The contract's ${word} mid (bid/ask midpoint)${feed}` : "The contract's mid in the stored chain";
}

function LockIcon() {
  return (
    <svg className="lock-icon" width="10" height="11" viewBox="0 0 10 11" aria-hidden="true">
      <rect x="1" y="5" width="8" height="6" rx="1" fill="currentColor" />
      <path d="M3 5V3.5a2 2 0 0 1 4 0V5" fill="none" stroke="currentColor" strokeWidth="1.4" />
    </svg>
  );
}

/** Where a leg's price / IV comes from: your pinned value (lock), live / delayed, the stored chain, or (an IV) your
 *  price. An IV the leg's price gives none for says why. */
function OriginTag({ what, from, word, stock = false, used = null, noIv = null }: { what: "price" | "iv"; from: IvOrigin | null; word: Streamed; stock?: boolean; used?: CalcLeg | null; noIv?: string | null }) {
  if (noIv) return <span className="leg-origin no-iv" data-origin="none" title={`No IV: ${noIv}. Type an IV to value this leg.`}>no IV</span>;
  if (!from) return null;
  const cls = from === "live" ? word : from === "price" ? "user" : from;
  return (
    <span className={`leg-origin ${cls}`} data-origin={from} title={originTitle(what, from, stock, word, used)}>
      {from === "user" && <LockIcon />}{used?.iv_from === "source" && what === "iv" ? "feed IV" : originText(what, from, word)}
    </span>
  );
}

/** The IVs the engine valued the leg with when they differ from the entered one (the earnings IV crush). */
function UsedIv({ notes }: { notes: string[] }) {
  if (!notes.length) return null;
  return <div className="leg-iv-used muted small" title="The IV this leg is valued with on these dates (earnings IV crush)">{notes.join(" · ")}</div>;
}

function LegEditor({ leg, priced, used, noIv, listed, expiries, spot, flowing, word, ivNotes, onChange, onRemove }: {
  leg: Leg; priced: PricedLeg; used: CalcLeg | null; noIv: string | null; listed: number[] | null; expiries: ExpiryInfo[]; spot: number; flowing: boolean; word: Streamed;
  ivNotes: string[]; onChange: (l: Leg) => void; onRemove: () => void;
}) {
  const strikes = listed ?? (leg.strike !== undefined ? [leg.strike] : []);
  // the strike to keep when the expiry/type changes (the select then snaps to the nearest strike listed there)
  const wantStrike = useRef(leg.strike);
  if (leg.strike !== undefined) wantStrike.current = leg.strike;
  useEffect(() => {
    if (leg.kind !== "option" || !listed?.length || (leg.strike !== undefined && listed.includes(leg.strike))) return;
    onChange({ ...unpinned(leg), strike: nearest(listed, wantStrike.current ?? spot) ?? undefined });
  });
  const step = (d: number) => {
    let q = leg.qty + d * (leg.kind === "stock" ? 100 : 1);
    if (q === 0) q += d * (leg.kind === "stock" ? 100 : 1);
    onChange({ ...leg, qty: q });
  };
  // changing what the leg is drops its pins (a price typed for another contract means nothing here)
  const reset = (patch: Partial<Leg>) => onChange({ ...unpinned(leg), ...patch });
  // an expiry without a stored chain is fetched first, then the leg moves to it (its strikes load with it)
  const pickExpiry = useExpiryPick(expiries, (expiry) => reset({ expiry, strike: undefined }));
  const stock = leg.kind === "stock";
  return (
    <tr className={isPinned(leg) ? "leg-pinned" : undefined}>
      <td>
        <select value={leg.kind} aria-label="Leg type" onChange={(e) => reset(e.target.value === "stock" ? { kind: "stock", qty: 100, right: undefined, strike: undefined, expiry: undefined } : { kind: "option", qty: 1, right: "C", expiry: storedOnly(expiries)[0]?.expiry, strike: undefined })}>
          <option value="option">Option</option><option value="stock">Stock</option>
        </select>
      </td>
      <td>
        {leg.kind === "option" && (
          <select value={leg.right} aria-label="Call or put" onChange={(e) => reset({ right: e.target.value as "C" | "P" })}>
            <option value="C">Call</option><option value="P">Put</option>
          </select>
        )}
      </td>
      <td>
        {leg.kind === "option" && (
          <select value={leg.expiry} aria-label="Expiry" onChange={(e) => pickExpiry(e.target.value)}>
            {expiries.map((e) => <option key={e.expiry} value={e.expiry}>{e.expiry} ({e.dte}d){e.stored === false ? " · not fetched" : ""}</option>)}
          </select>
        )}
      </td>
      <td>
        {leg.kind === "option" && (
          <select value={leg.strike ?? ""} aria-label="Strike" onChange={(e) => reset({ strike: Number(e.target.value) })}>
            {strikes.map((k) => <option key={k} value={k}>{fmt(k, "num")}</option>)}
          </select>
        )}
      </td>
      <td>
        <div className="qty">
          <button className="btn btn-sm" onClick={() => step(-1)} aria-label="Decrease quantity">−</button>
          <span className={`qty-val ${signClass(leg.qty)}`}>{leg.qty > 0 ? `+${leg.qty}` : leg.qty}</span>
          <button className="btn btn-sm" onClick={() => step(1)} aria-label="Increase quantity">+</button>
        </div>
      </td>
      <td>
        <div className="leg-value">
          <input type="number" step="0.01" className={`w-num ${priced.priceFrom === "user" ? "pinned" : ""}`} aria-label="Entry price"
            placeholder={priced.price != null ? fmt(priced.price, "num2") : "mid"}
            value={leg.price ?? ""} onChange={(e) => onChange({ ...leg, price: e.target.value === "" ? null : Number(e.target.value) })} />
          <OriginTag what="price" from={priced.priceFrom} word={word} stock={stock} />
        </div>
      </td>
      <td>
        {leg.kind === "option" && (
          <div className="leg-value">
            <input type="number" step="0.1" className={`w-num ${priced.ivFrom === "user" ? "pinned" : ""}`} aria-label="IV in vol points"
              placeholder={used?.iv != null && !noIv ? fmt(used.iv, "vol") : "IV"}
              value={leg.iv != null ? +(leg.iv * 100).toFixed(2) : ""} onChange={(e) => onChange({ ...leg, iv: e.target.value === "" ? null : Number(e.target.value) / 100 })} />
            <OriginTag what="iv" from={priced.ivFrom} word={word} used={used} noIv={priced.ivFrom === "user" ? null : noIv} />
          </div>
        )}
        <UsedIv notes={ivNotes} />
      </td>
      <td>
        {isPinned(leg) && (
          <button className="btn btn-sm btn-ghost" onClick={() => onChange(unpinned(leg))}
            title={flowing ? "Drop your price / IV: follow the live mid and IV again" : "Drop your price / IV: use the stored mid and IV (live quotes are not flowing)"}>
            {flowing ? "Reset to live" : "Reset to mid"}
          </button>
        )}
      </td>
      <td><button className="btn btn-sm btn-ghost" onClick={onRemove} aria-label="Remove leg">✕</button></td>
    </tr>
  );
}

const PL_COLUMNS: ColumnDef[] = [
  { key: "price", label: "Price", fmt: "money" },
  { key: "change_pct", label: "Move", fmt: "pct_signed" },
  { key: "pnl_expiry", label: "P/L at expiry", fmt: "money" },
  { key: "pnl_eval", label: "P/L at date", fmt: "money" },
];
const plCell = (c: ColumnDef, r: ReportRow) => (c.key.startsWith("pnl") ? <span className={signClass(r[c.key])}><MoneyText value={r[c.key]} /></span> : undefined);

function VegaByExpiry({ rows }: { rows: CalcResult["vega_by_expiry"] }) {
  return (
    <span className="vega-by-expiry">
      {rows.map((b) => <span key={b.expiry} className="nowrap">{b.expiry} <span className={signClass(b.vega)}>{fmt(b.vega, "num2")}</span></span>)}
    </span>
  );
}

function Metrics({ r }: { r: CalcResult }) {
  const unlimited = <span className="muted">Unlimited</span>;
  const byExpiry = r.vega_by_expiry ?? [];
  return (
    <StatGrid cols={4} items={[
      { label: r.cost >= 0 ? "Net debit" : "Net credit", value: Math.abs(r.cost), fmt: "money" },
      { label: "Max profit", node: r.max_profit === null ? unlimited : <span className="pos"><MoneyText value={r.max_profit} /></span> },
      { label: "Max loss", node: r.max_loss === null ? unlimited : <span className="neg"><MoneyText value={r.max_loss} /></span> },
      { label: "Breakevens", node: r.breakevens.length ? <span>{r.breakevens.map((b) => fmt(b, "num2")).join(" · ")}</span> : <span className="muted">none</span> },
      { label: "Prob. of profit", value: r.pop, fmt: "pct" },
      { label: "EV (IV)", value: r.ev_iv, fmt: "money", signed: true },
      r.ev_hv === null && r.ev_hv_reason
        ? { label: EV_FORECAST, node: <span className="muted small">{r.ev_hv_reason}</span> }
        : { label: evLabel(r.ev_hv_basis), value: r.ev_hv, fmt: "money", signed: true, hint: "Needs 30 days of price history.",
            sub: volBasisText(r.ev_vol_basis) ?? undefined, title: evTitle(r.ev_hv_basis, r.ev_vol_basis) },
      { label: "Expiry used", value: r.expiry_used, fmt: "date" },
      { label: "Delta ($/1)", value: r.greeks.delta, fmt: "num2", signed: true },
      { label: "Gamma", value: r.greeks.gamma, fmt: "num2" },
      { label: "Theta ($/day)", value: r.greeks.theta, fmt: "num2", signed: true },
      { label: "Vega ($/vol pt)", value: r.greeks.vega, fmt: "num2", signed: true },
      ...(byExpiry.length > 1 ? [{ label: "Vega by expiry", node: <VegaByExpiry rows={byExpiry} /> }] : []),
    ]} />
  );
}

const RECALC_MS = 500;   // ≤ 2 calc requests per second
const chainKey = (expiry: string, right: string, strike: number) => `${expiry}|${right}|${strike}`;

/** The stored chain of every leg expiry (one cached GET each): strikes per expiry and each contract's OSI / mid / IV. */
function useLegChains(sym: string, legs: Leg[]) {
  const expiries = [...new Set(legs.filter((l) => l.kind === "option" && l.expiry).map((l) => l.expiry as string))].sort();
  const key = expiries.join(",");
  const st = useApi(expiries.length ? () => Promise.all(expiries.map((e) => api.chain(sym, e))) : null, [sym, key]);
  return useMemo(() => {
    const quotes = new Map<string, StoredQuote>();
    const strikes = new Map<string, number[]>();
    for (const c of st.data ?? []) {
      strikes.set(c.expiry, c.strikes);
      for (const r of [...c.calls, ...c.puts]) quotes.set(chainKey(r.expiry, r.right, r.strike), { osi: r.osi, mid: r.mid });
    }
    const stored = (l: Leg) => (l.kind === "option" && l.expiry && l.right && l.strike !== undefined ? quotes.get(chainKey(l.expiry, l.right, l.strike)) ?? null : null);
    return { stored, strikes, loading: st.loading };
  }, [st.data, st.loading]);
}

/** Re-renders (at most every `ms`) when the live values of the underlying or of these contracts change while flowing. */
function useLiveTicks(sym: string, osis: string[], flowing: boolean, ms: number): number {
  useLive({ symbols: [sym], contracts: osis });
  const [tick, setTick] = useState(0);
  const osisKey = osis.join(",");
  useEffect(() => {
    if (!flowing) return undefined;
    const bump = () => setTick((n) => n + 1);
    const offs = [liveStore.onKey("q", sym.toUpperCase(), bump), ...osis.map((o) => liveStore.onKey("o", o, bump))];
    return () => offs.forEach((off) => off());
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [flowing, sym, osisKey]);
  return useThrottled(tick, ms);
}

const latest = (a: string | null, b: string | null | undefined) => (b && (!a || b > a) ? b : a);

function CalculatorBody({ sym, chain, base, setBase }: { sym: string; chain: Chain; base: string; setBase: (e: string) => void }) {
  const { legs, setLegs, replaced, undoHandover, dismissHandover } = useLegs();
  const templates = useApi(api.strategyTemplates, []);
  const [templateId, setTemplateId] = useTabState("template", "");
  const [evalDays, setEvalDays] = useTabState("evalDays", 0);
  const [ivShift, setIvShift] = useTabState("ivShift", 0);
  const [crush, setCrush] = useTabState("crush", true);
  const today = todayNY();
  const storedSpot = chain.underlying.price;
  const pickBase = useExpiryPick(chain.expiries, setBase);

  const optionExpiries = legs.filter((l) => l.kind === "option" && l.expiry).map((l) => l.expiry as string).sort();
  const maxDays = optionExpiries.length ? Math.max(0, daysBetween(today, optionExpiries[0])) : 0;
  const days = Math.min(evalDays, maxDays);
  const evalDate = addDays(today, days);

  // The pricing rule (calcPricing.ts), applied to the current legs before every request: your pinned price / IV, else
  // the live mid / IV (while quotes flow), else the stored chain's; the spot likewise. Live ticks re-price ≤ 2/s.
  const legChains = useLegChains(sym, legs);
  const osis = useMemo(() => [...new Set(legs.map((l) => legChains.stored(l)?.osi).filter((o): o is string => !!o))], [legs, legChains]);
  const liveStatus = useLiveStatus();
  const flowing = isFlowing(liveStatus);
  const tick = useLiveTicks(sym, osis, flowing, RECALC_MS);
  const market = useMemo(() => {
    const q = flowing ? liveStore.get("q", sym.toUpperCase()) : null;
    const liveSpot = q?.price ?? q?.last ?? null;
    const priced = priceLegs(legs, { stored: legChains.stored, live: (o) => (flowing ? liveStore.get("o", o) : null), liveSpot, storedSpot });
    const liveTs = priced.reduce<string | null>((a, p) => latest(a, p.liveTs), liveSpot !== null ? q?.ts ?? null : null);
    const delayed = (liveSpot !== null && q?.delayed === true) || priced.some((p) => p.liveDelayed);
    return { priced, liveSpot, liveTs, delayed };
    // `tick` is the trigger for re-reading the live store
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [legs, legChains, flowing, sym, storedSpot, tick]);
  const spot = market.liveSpot ?? storedSpot;
  const word = streamedWord(market.delayed, liveStatus);   // streamed values are "live" or "delayed"

  // Stable chart: the x range (and table rows) is pinned per position / eval date / IV shift while the spot stays in it.
  const scaleKey = JSON.stringify([structureKey(legs), evalDate, ivShift, crush]);
  const [pin, setPin] = useState<{ key: string; range: Range } | null>(null);
  const priceRange = keepPriceRange(pin?.key === scaleKey ? pin.range : null, spot);
  // price only a complete position (every option leg has a strike) once its chains are known
  const ready = legs.length > 0 && !legChains.loading && legs.every((l) => l.kind === "stock" || l.strike !== undefined);
  const reqKey = ready ? JSON.stringify({ scaleKey, req: calcRequest(sym, market.priced, { spot, ivShift: ivShift / 100, evalDate, priceRange, earningsCrush: crush }) }) : null;
  const calc = useLatest(reqKey, (k) => api.calcStrategy((JSON.parse(k) as { req: CalcRequest }).req), RECALC_MS);
  const answered = useMemo(() => (calc.dataKey ? JSON.parse(calc.dataKey) as { scaleKey: string; req: CalcRequest } : null), [calc.dataKey]);
  useEffect(() => {
    const r = calc.data;
    if (!answered || !r || answered.req.price_range || !r.prices.length) return;
    setPin({ key: answered.scaleKey, range: [r.prices[0], r.prices[r.prices.length - 1]] });   // the engine's default range
  }, [answered, calc.data]);
  const [templateMsg, setTemplateMsg] = useState<string | null>(null);

  const applyTemplate = (id: string) => {
    setTemplateId(id);
    const t = templates.data?.find((x) => x.id === id);
    if (!t) return;
    const built = instantiateTemplate(t, spot, storedOnly(chain.expiries), base, chain.strikes);
    setTemplateMsg(built ? null : `${t.label} can't be built here: not enough listed strikes or expiries around ${fmt(spot, "money", moneyStyleOf(sym))}.`);
    if (built) setLegs(built);
  };
  const addLeg = (kind: "C" | "P" | "stock") => {
    const atm = nearest(chain.strikes, spot) ?? spot;
    setLegs([...legs, kind === "stock" ? { kind: "stock", qty: 100 } : { kind: "option", right: kind, qty: 1, expiry: base, strike: atm }]);
  };
  const result = calc.data && legs.length ? calc.data : null;
  const stale = answered?.scaleKey !== scaleKey;   // the shown answer is of another position / date / IV shift
  // a leg whose price gives no IV (the engine's "no_iv" answer): its reason, shown at that leg
  const noIv = calc.error instanceof ApiError && calc.error.code === "no_iv" && typeof calc.error.extra.leg === "number"
    ? { leg: calc.error.extra.leg, reason: String(calc.error.extra.reason ?? "") } : null;
  const anyPinned = legs.some(isPinned);
  const families = useMemo(() => {
    const m = new Map<string, StrategyTemplate[]>();
    for (const t of templates.data ?? []) m.set(t.family, [...(m.get(t.family) ?? []), t]);
    return [...m.entries()];
  }, [templates.data]);

  return (
    <div className="stack">
      {replaced && (
        <div className="leg-toast" role="status">
          Opened {legs.length} leg{legs.length === 1 ? "" : "s"} in the calculator · replaced {replaced.length} earlier leg{replaced.length === 1 ? "" : "s"}
          <button className="btn btn-sm btn-primary" onClick={undoHandover}>Undo</button>
          <button className="btn btn-sm btn-ghost" onClick={dismissHandover} aria-label="Dismiss">×</button>
        </div>
      )}
      <Card title="Legs" subtitle={<>
        Spot <MoneyText value={spot} /> <span className={`leg-origin ${market.liveSpot !== null ? word : "stored"}`} data-testid="spot-origin">{market.liveSpot !== null ? word : "stored"}</span>
        {" · "}{market.liveTs ? <AsOf ts={market.liveTs} label={`${word} as of`} /> : <AsOf ts={chain.asof} />}
      </>} actions={
        <div className="toolbar">
          <label className="field-inline">Base expiry
            <select value={base} onChange={(e) => pickBase(e.target.value)}>
              {chain.expiries.map((e) => <option key={e.expiry} value={e.expiry}>{e.expiry} ({e.dte}d){e.stored === false ? " · not fetched" : ""}</option>)}
            </select>
          </label>
          <label className="field-inline">Template
            <select value={templateId} onChange={(e) => applyTemplate(e.target.value)} aria-label="Strategy template">
              <option value="">Choose…</option>
              {families.map(([f, ts]) => <optgroup key={f} label={f}>{ts.map((t) => <option key={t.id} value={t.id} title={t.description}>{t.label}</option>)}</optgroup>)}
            </select>
          </label>
        </div>
      }>
        {templateMsg && <ErrorBox error={new Error(templateMsg)} />}
        {legs.length > 0 ? (
          <div className="dt-scroll">
            <table className="dt legs-table">
              <thead><tr><th>Type</th><th>Right</th><th>Expiry</th><th>Strike</th><th>Qty</th><th>Price</th><th>IV</th><th /><th /></tr></thead>
              <tbody>
                {legs.map((l, i) => (
                  <LegEditor key={i} leg={l} priced={market.priced[i]} used={result && !stale ? result.legs[i] ?? null : null}
                    noIv={noIv?.leg === i ? noIv.reason : null} listed={l.expiry ? legChains.strikes.get(l.expiry) ?? null : null}
                    expiries={chain.expiries} spot={spot} flowing={flowing} word={word}
                    ivNotes={result && !stale && result.legs[i] ? legIvNotes(result.legs[i], ivShift / 100, evalDate, result.expiry_used) : []}
                    onChange={(nl) => setLegs(legs.map((x, j) => (j === i ? nl : x)))} onRemove={() => setLegs(legs.filter((_, j) => j !== i))} />
                ))}
              </tbody>
            </table>
          </div>
        ) : <Empty>No legs yet — pick a template, add a leg, or click a bid/ask in the chain.</Empty>}
        <ExpiryFetchStatus expiries={chain.expiries} />
        <div className="toolbar top-gap">
          <button className="btn btn-sm" onClick={() => addLeg("C")}>+ Call</button>
          <button className="btn btn-sm" onClick={() => addLeg("P")}>+ Put</button>
          <button className="btn btn-sm" onClick={() => addLeg("stock")}>+ Stock</button>
          {anyPinned && <button className="btn btn-sm btn-ghost" onClick={() => setLegs(legs.map(unpinned))}>Reset all</button>}
          {legs.length > 0 && <button className="btn btn-sm btn-ghost" onClick={() => { setLegs([]); setTemplateId(""); }}>Clear all</button>}
          <span className="muted small">An empty price follows the live mid (the stored chain's while live quotes are off) and an empty IV is solved from that price; a typed one is yours (pinned) until reset. Options are per contract (×100), stock per share.</span>
        </div>
      </Card>
      {legs.length > 0 && (
        <>
          <Card>
            <div className="sliders">
              <label className="slider">
                <span>Evaluation date <b>{evalDate}</b> <small className="muted">(+{days}d of {maxDays})</small></span>
                <input type="range" min={0} max={maxDays} value={days} onChange={(e) => setEvalDays(Number(e.target.value))} aria-label="Evaluation date" />
              </label>
              <label className="slider">
                <span>IV shift <b className={signClass(ivShift)}>{ivShift > 0 ? "+" : ""}{ivShift} vol pts</b>{ivShift !== 0 && <button className="link-btn" onClick={() => setIvShift(0)}>reset</button>}</span>
                <input type="range" min={-50} max={50} value={ivShift} onChange={(e) => setIvShift(Number(e.target.value))} aria-label="IV shift" />
              </label>
            </div>
          </Card>
          {calc.error && <ErrorBox error={calc.error} />}
          {!result && !calc.error && <Spinner label="Pricing…" />}
          {result && (
            <div className={stale && calc.busy ? "refetching" : undefined}>
              <div className="grid-main-side">
                <Card title="Profit / loss">
                  {result.event && (
                    <div className="calc-event muted small" data-testid="earnings-note">
                      <span>{earningsNote(result.event, result.legs)}</span>
                      {(result.event.applied || result.event.implied_move_pct != null) && (
                        <label className="field-inline"><input type="checkbox" checked={crush} onChange={(e) => setCrush(e.target.checked)} aria-label="Model earnings IV crush" /> model IV crush</label>
                      )}
                    </div>
                  )}
                  <Payoff result={result} evalLabel={`At ${evalDate}`} scaleKey={answered?.scaleKey} />
                </Card>
                <Card title="Position metrics"><Metrics r={result} /></Card>
              </div>
              <Card title="P/L by underlying price" className="top-gap">
                <DataTable stateKey="pl" minimal rowLink={false} columns={PL_COLUMNS} rows={result.table as unknown as ReportRow[]} renderCell={plCell} />
              </Card>
            </div>
          )}
        </>
      )}
    </div>
  );
}

export default function CalculatorTab() {
  const sym = useSym();
  const [base, setBase] = useTabState<string | null>("base", null);
  // first load the default chain to learn the expiries, then the chain of the base expiry (strikes for templates)
  const first = useApi(() => api.chain(sym, null), [sym]);
  const baseExp = base ?? (first.data ? defaultBase(first.data.expiries) ?? first.data.expiry : null);
  const chain = useApi(baseExp ? () => api.chain(sym, baseExp) : null, [sym, baseExp]);
  return (
    <Async state={baseExp ? chain : first}>{(c) => <CalculatorBody sym={sym} chain={c} base={baseExp ?? c.expiry} setBase={setBase} />}</Async>
  );
}
