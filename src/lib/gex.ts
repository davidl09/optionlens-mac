// Gamma exposure page helpers (engine: analytics.gex): filter choices, the regime sentence, the spot's place on the
// strike axis.
import type { Gex, GexExpiries, GexRange, GexSignModel, GexStrike, GexWalls } from "../api/types";
import { fmt, type MoneyStyle } from "./format";

/** What GET /gex is asked for: an expiry set (or one listed expiry), the strike range, the walls rule and who is
 * assumed long / short each contract (the URL query keys of the Gamma exposure tab, `sign_model` included). */
export interface GexSettings { expiries: string; range: GexRange; walls: GexWalls; sign_model: GexSignModel }

/** The Gamma exposure tab's settings when its URL query names none. */
export const GEX_DEFAULTS: GexSettings = { expiries: "all", range: "15", walls: "sides", sign_model: "naive" };

export const GEX_EXPIRY_SETS: { value: GexExpiries; label: string; title: string }[] = [
  { value: "all", label: "All", title: "Every stored expiry" },
  { value: "near", label: "0–1 DTE", title: "Expiring today or the next business day" },
  { value: "week", label: "This week", title: "Expiring by this Friday" },
  { value: "30d", label: "≤ 30 DTE", title: "Expiring within 30 days" },
];

export const GEX_WALLS: { value: GexWalls; label: string; title: string }[] = [
  { value: "sides", label: "Support / resistance", title: "Call wall: the largest call gamma at or above spot. Put wall: the largest put gamma at or below spot." },
  { value: "largest", label: "Largest", title: "The largest call and put gamma strikes anywhere in the chain (can be on either side of spot)" },
];

export const GEX_SIGN_MODELS: { value: GexSignModel; label: string; title: string }[] = [
  { value: "naive", label: "Naive", title: "Customers are net long puts and short calls: dealers long every call, short every put" },
  { value: "otm_customer", label: "OTM buyers", title: "Customers buy out-of-the-money options on both sides: dealers short every OTM call and put, long the in-the-money ones" },
  { value: "covered_call", label: "Covered calls", title: "Customers write calls above the money and buy puts: dealers long calls at or above spot, short puts; calls below spot unattributed" },
  { value: "flow", label: "Measured flow", title: "Measured, not assumed: dealers take the other side of each contract's customer buys and sells of the last two weeks (sorted from successive chain snapshots by where trades printed in the bid/ask), where that flow is clearly one-sided; other contracts use the naive side" },
];

/** How much of the flow model is measured: "Measured flow: 41.2% of the open interest (351 contracts, last 14 days); the rest uses the naive side." */
export function flowCoverageText(c: Gex["flow_coverage"]): string | null {
  if (!c) return null;
  if (!c.contracts || c.oi_share === null) return `Measured flow: no contract has enough one-sided customer flow yet (last ${c.window_days} days); every contract uses the naive side. It builds up as chains are fetched during the session.`;
  return `Measured flow: ${fmt(c.oi_share, "pct")} of the open interest (${c.contracts} ${c.contracts === 1 ? "contract" : "contracts"}, last ${c.window_days} days); the rest uses the naive side.`;
}

export const GEX_RANGES: { value: GexRange; label: string; title: string }[] = [
  { value: "15", label: "±15%", title: "Strikes within 15% of spot" },
  { value: "25", label: "±25%", title: "Strikes within 25% of spot" },
  { value: "all", label: "All", title: "Every stored strike" },
];

/** The settings in a Gamma exposure tab query string ("?expiries=week&range=25"), the defaults for the rest. */
export function gexSettings(search: string): GexSettings {
  const q = new URLSearchParams(search);
  const pick = <T extends string>(opts: { value: T }[], key: keyof GexSettings): T => {
    const v = q.get(key);
    return (opts.find((o) => o.value === v)?.value ?? GEX_DEFAULTS[key]) as T;
  };
  return {
    expiries: q.get("expiries") || GEX_DEFAULTS.expiries,
    range: pick(GEX_RANGES, "range"),
    walls: pick(GEX_WALLS, "walls"),
    sign_model: pick(GEX_SIGN_MODELS, "sign_model"),
  };
}

const optionLabel = <T extends string>(opts: { value: T; label: string }[], v: string) => opts.find((o) => o.value === v)?.label ?? v;

/** The settings in words, e.g. ["All expiries", "strikes ±15%", "walls support / resistance", "sign model naive"]
 * (one listed expiry: its date). `selected`: the expiries the engine used. */
export function gexFilterParts(s: GexSettings, selected: string[]): string[] {
  const set = GEX_EXPIRY_SETS.some((o) => o.value === s.expiries);
  const expiries = !set && selected.length === 1 ? selected[0] : optionLabel(GEX_EXPIRY_SETS, s.expiries);
  return [`${expiries} expiries`, `strikes ${optionLabel(GEX_RANGES, s.range)}`, `walls ${optionLabel(GEX_WALLS, s.walls).toLowerCase()}`,
    `sign model ${optionLabel(GEX_SIGN_MODELS, s.sign_model).toLowerCase()}`];
}

export const GEX_CONVENTION = "Estimate: assumes customers are net long puts and short calls, so dealers are long call gamma (bars right) and short put gamma (bars left). GEX = gamma × OI × 100 × spot² × 1%.";

/** The chart's convention note for a sign model (naive: GEX_CONVENTION). */
export function gexConvention(model: GexSignModel): string {
  if (model === "naive") return GEX_CONVENTION;
  const m = GEX_SIGN_MODELS.find((o) => o.value === model)!;
  return `Estimate with the "${m.label}" sign model: ${m.title.charAt(0).toLowerCase()}${m.title.slice(1)}. Call and put GEX are signed by that model (right: dealers long gamma, left: short). GEX = gamma × OI × 100 × spot² × 1%.`;
}

export const GEX_LIMITS = "Open interest updates once a day, so today's intraday (0DTE) flow is not in it. Only the stored expiries and strikes are included (Questrade sweeps store the first 8 expiries, strikes within ±25%).";

/** One plain sentence on what the dealers' gamma position means for moves; null without data. */
export function gexRegimeText(g: Pick<Gex, "regime" | "spot_above_flip">): string | null {
  if (g.spot_above_flip !== null) {
    return g.spot_above_flip
      ? "Spot is above the gamma flip: dealers are likely long gamma, which tends to dampen moves."
      : "Spot is below the gamma flip: dealers are likely short gamma, which tends to amplify moves.";
  }
  if (g.regime === "long_gamma") return "Net GEX is positive: dealers are likely long gamma, which tends to dampen moves.";
  if (g.regime === "short_gamma") return "Net GEX is negative: dealers are likely short gamma, which tends to amplify moves.";
  return null;
}

/** The spot's position on an ascending strike axis as a fractional index (linear between strikes, clamped). */
export function strikeIndexOf(strikes: number[], spot: number): number {
  if (!strikes.length) return 0;
  if (spot <= strikes[0]) return 0;
  const last = strikes.length - 1;
  if (spot >= strikes[last]) return last;
  const i = strikes.findIndex((k, j) => k <= spot && spot <= strikes[j + 1]);
  return i + (spot - strikes[i]) / (strikes[i + 1] - strikes[i]);
}

/** Tooltip of one strike's bars: strike, call / put / net GEX and the open interest. */
export function gexStrikeTip(s: GexStrike, money?: MoneyStyle): string {
  const big = (v: number) => fmt(v, "bigmoney", money);
  const line = (label: string, v: string) => `${label}<b style="float:right;margin-left:16px">${v}</b>`;
  return `<div class="gex-tip" style="min-width:170px"><div style="opacity:.7;margin-bottom:2px">Strike ${fmt(s.strike, "money", money)}</div>${[
    line("Call GEX", big(s.call_gex)), line("Put GEX", big(s.put_gex)), line("Net", big(s.net_gex)),
    line("Call OI / put OI", `${fmt(s.call_oi, "int")} / ${fmt(s.put_oi, "int")}`),
  ].join("<br/>")}</div>`;
}

/** What the price chart's GEX panel draws: the strikes (ascending) and the smallest strike spacing (a row's height).
 * null without strikes. */
export interface GexPanel { strikes: GexStrike[]; step: number }

export function gexPanel(g: Pick<Gex, "strikes">): GexPanel | null {
  const strikes = [...g.strikes].sort((a, b) => a.strike - b.strike);
  if (!strikes.length) return null;
  const gaps = strikes.slice(1).map((s, i) => s.strike - strikes[i].strike).filter((d) => d > 0);
  return { strikes, step: gaps.length ? Math.min(...gaps) : 1 };
}

/** The largest call or put GEX of the strikes whose row is in the price range `lo`..`hi` (the longest bar: the panel
 * scales to the strikes in view, as the price axis does to the bars in view); 0 when none is. */
export function gexMaxInView(g: GexPanel, lo: number, hi: number): number {
  const half = g.step / 2;
  return g.strikes.reduce((m, s) => (s.strike + half >= lo && s.strike - half <= hi ? Math.max(m, Math.abs(s.call_gex), Math.abs(s.put_gex)) : m), 0);
}

/** Horizontal extent (px) of a strike's bars about the panel's centre line `center`, each side `half` wide at the
 * largest GEX: call GEX to the right, put GEX to the left (as on the Gamma exposure tab). */
export function gexSegments(s: GexStrike, center: number, half: number, max: number): { call: [number, number]; put: [number, number] } {
  const len = (v: number) => (max > 0 ? (half * Math.abs(v)) / max : 0);
  return { call: [center, center + len(s.call_gex)], put: [center - len(s.put_gex), center] };
}
