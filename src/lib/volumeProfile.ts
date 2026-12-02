// Volume profile beside the price chart (GET /volume-profile): the bins' bar lengths and the texts of a bin's hover
// line and of the levels. Pure.
import type { VolumeProfile, VolumeProfileBin } from "../api/types";
import { fmt } from "./format";

/** What the chart draws: bins (ascending price) with their share of the largest bin, the value area flag, and the
 * POC / value area levels. */
export interface ProfileOverlay {
  bins: (VolumeProfileBin & { scale: number; inValueArea: boolean })[];
  total: number;
  poc: number;
  vah: number;
  val: number;
}

/** null without volume (nothing to draw). */
export function profileOverlay(p: VolumeProfile): ProfileOverlay | null {
  const { poc, value_area_high: vah, value_area_low: val } = p;
  if (!p.bins.length || p.total_volume <= 0 || poc === null || vah === null || val === null) return null;
  const max = Math.max(...p.bins.map((b) => b.volume));
  return {
    bins: p.bins.map((b) => ({ ...b, scale: max > 0 ? b.volume / max : 0, inValueArea: b.low >= val - 1e-9 && b.high <= vah + 1e-9 })),
    total: p.total_volume, poc, vah, val,
  };
}

/** Horizontal extent (px) of a bin's up and down segments in a panel from `left`, `width` wide (the longest bin fills
 * it): up volume next to the price plot, down volume beyond it. */
export function binSegments(b: ProfileOverlay["bins"][number], left: number, width: number): { up: [number, number]; down: [number, number] } {
  const len = width * b.scale;
  const upLen = b.volume > 0 ? len * (b.up_volume / b.volume) : 0;
  return { up: [left, left + upLen], down: [left + upLen, left + len] };
}

/** Hover line of a bin: "412.00–412.50 · Vol 1,234,567 (3.40%) · 60.0% in up bars". */
export function binText(o: ProfileOverlay, b: VolumeProfileBin): string {
  const up = b.volume > 0 ? b.up_volume / b.volume : null;
  return `${fmt(b.low, "num2")}–${fmt(b.high, "num2")} · Vol ${fmt(b.volume, "int")} (${fmt(b.volume / o.total, "pct")})${up === null ? "" : ` · ${fmt(up, "pct")} in up bars`}`;
}

/** Labels of the level lines. */
export function levelLabels(o: ProfileOverlay): { poc: string; vah: string; val: string } {
  return { poc: `POC ${fmt(o.poc, "num2")}`, vah: `VAH ${fmt(o.vah, "num2")}`, val: `VAL ${fmt(o.val, "num2")}` };
}
