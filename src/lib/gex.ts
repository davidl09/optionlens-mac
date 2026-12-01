// Gamma exposure page helpers (engine: analytics.gex): filter choices, the regime sentence, the spot's place on the
// strike axis.
import type { Gex, GexExpiries, GexRange, GexWalls } from "../api/types";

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
