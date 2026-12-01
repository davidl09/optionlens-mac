// Volume profile overlay on the price chart (GET /volume-profile): the bins' bar lengths, the bin at a price and the
// texts of its hover line and levels. Pure.
import type { VolumeProfile, VolumeProfileBin } from "../api/types";
import { fmt } from "./format";

/** The longest bin's bar as a share of the price plot's width (the bars are anchored to its right edge). */
export const PROFILE_WIDTH = 0.25;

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

/** The bin holding `price` (a price on an edge: the bin above it; the top edge: the last bin); null outside. */
export function binAt(o: ProfileOverlay, price: number): ProfileOverlay["bins"][number] | null {
  const bins = o.bins;
  if (!bins.length || price < bins[0].low || price > bins[bins.length - 1].high) return null;
  return bins.find((b) => price < b.high) ?? bins[bins.length - 1];
}

/** Horizontal extent (px) of a bin's up and down segments, from the plot's right edge `right` leftwards over at most
 * `width` × PROFILE_WIDTH: up volume next to the edge, down volume beyond it. */
export function binSegments(b: ProfileOverlay["bins"][number], right: number, width: number): { up: [number, number]; down: [number, number] } {
  const len = width * PROFILE_WIDTH * b.scale;
  const upLen = b.volume > 0 ? len * (b.up_volume / b.volume) : 0;
  return { up: [right - upLen, right], down: [right - len, right - upLen] };
}

/** Whether a point at `x` (0..1 across the plot) is over the profile's area. */
export const inProfileArea = (x: number) => x >= 1 - PROFILE_WIDTH && x <= 1;

/** Hover line of a bin: "412.00–412.50 · Vol 1,234,567 (3.40%) · 60.0% in up bars". */
export function binText(o: ProfileOverlay, b: VolumeProfileBin): string {
  const up = b.volume > 0 ? b.up_volume / b.volume : null;
  return `${fmt(b.low, "num2")}–${fmt(b.high, "num2")} · Vol ${fmt(b.volume, "int")} (${fmt(b.volume / o.total, "pct")})${up === null ? "" : ` · ${fmt(up, "pct")} in up bars`}`;
}

/** Labels of the level lines. */
export function levelLabels(o: ProfileOverlay): { poc: string; vah: string; val: string } {
  return { poc: `POC ${fmt(o.poc, "num2")}`, vah: `VAH ${fmt(o.vah, "num2")}`, val: `VAL ${fmt(o.val, "num2")}` };
}
