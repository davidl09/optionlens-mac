// The IV/HV richness z-score (engine: analytics.vol.iv_hv_zscore): colour and tooltip.
import type { IvHvZ } from "../api/types";
import { fmt, isMissing } from "./format";

/** Beyond ±1σ premium counts as rich (warn colour) or cheap (accent colour). */
export const IVHV_Z_BAND = 1;

/** CSS class of an IV/HV z-score: "warn-text" when rich (> +1σ), "accent-text" when cheap (< −1σ), else "". */
export function ivhvZClass(z: unknown): string {
  if (isMissing(z) || typeof z !== "number") return "";
  return z > IVHV_Z_BAND ? "warn-text" : z < -IVHV_Z_BAND ? "accent-text" : "";
}

/** The z-score's basis for a tooltip: mean and std of IV/HV, window and number of days; the reason when it has no z. */
export function ivhvZTitle(z: IvHvZ): string {
  const basis = `IV30 / HV20 vs its last ${z.window} sessions (${z.n} days with both)`;
  if (z.z === null) return `${basis}: ${z.reason ?? "not available"}.`;
  return `${basis}: mean ${fmt(z.mean, "ratio")}, std ${fmt(z.std, "num2")}. Above +${IVHV_Z_BAND}σ premium is rich, below −${IVHV_Z_BAND}σ cheap.`;
}

/** The NullValue hint when there is no z (capitalised reason). */
export function ivhvZHint(z: IvHvZ): string {
  const r = z.reason ?? "not available";
  return `${r.charAt(0).toUpperCase()}${r.slice(1)}.`;
}
