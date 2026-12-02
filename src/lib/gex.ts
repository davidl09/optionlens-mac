// Gamma exposure page helpers (engine: analytics.gex): filter choices, the regime sentence, the spot's place on the
// strike axis.
import type { Gex, GexExpiries, GexRange, GexStrike, GexWalls } from "../api/types";
import { fmt, type MoneyStyle } from "./format";

/** What GET /gex is asked for: an expiry set (or one listed expiry), the strike range and the walls rule. */
export interface GexSettings { expiries: string; range: GexRange; walls: GexWalls }

/** The Gamma exposure tab's settings when its URL query names none. */
export const GEX_DEFAULTS: GexSettings = { expiries: "all", range: "15", walls: "sides" };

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

export const GEX_RANGES: { value: GexRange; label: string; title: string }[] = [
  { value: "15", label: "±15%", title: "Strikes within 15% of spot" },
  { value: "25", label: "±25%", title: "Strikes within 25% of spot" },
  { value: "all", label: "All", title: "Every stored strike" },
];

/** The settings in a Gamma exposure tab query string ("?expiries=week&range=25"), the defaults for the rest. */
export function gexSettings(search: string): GexSettings {
  const q = new URLSearchParams(search);
  const range = q.get("range");
  const walls = q.get("walls");
  return {
    expiries: q.get("expiries") || GEX_DEFAULTS.expiries,
    range: GEX_RANGES.some((r) => r.value === range) ? (range as GexRange) : GEX_DEFAULTS.range,
    walls: GEX_WALLS.some((w) => w.value === walls) ? (walls as GexWalls) : GEX_DEFAULTS.walls,
  };
}

export const GEX_CONVENTION = "Estimate: assumes customers are net long puts and short calls, so dealers are long call gamma (bars right) and short put gamma (bars left). GEX = gamma × OI × 100 × spot² × 1%.";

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

export interface GammaLevel { kind: "call" | "put" | "flip"; price: number; label: string }

/** The call wall, put wall and gamma flip as price levels ("Call wall 250", "Put wall 215", "Flip 226.10"); a level the
 * engine has no value for is left out. */
export function gammaLevels(g: Pick<Gex, "call_wall" | "put_wall" | "flip">): GammaLevel[] {
  return [
    ...(g.call_wall ? [{ kind: "call" as const, price: g.call_wall.strike, label: `Call wall ${fmt(g.call_wall.strike, "num")}` }] : []),
    ...(g.put_wall ? [{ kind: "put" as const, price: g.put_wall.strike, label: `Put wall ${fmt(g.put_wall.strike, "num")}` }] : []),
    ...(g.flip !== null ? [{ kind: "flip" as const, price: g.flip, label: `Flip ${fmt(g.flip, "num2")}` }] : []),
  ];
}
