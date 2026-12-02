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
