// The price chart's side panels (volume profile, gamma exposure by strike): drawn to the right of the price plot, on
// the price axis itself (same scale, same zoom), each in a fixed-width column. Pure geometry.

export type SidePanel = "profile" | "gex";

/** Left to right after the plot. */
const ORDER: SidePanel[] = ["profile", "gex"];
export const PANEL_WIDTH: Record<SidePanel, number> = { profile: 120, gex: 140 };
/** Between the plot and the first panel, and between panels (px). */
export const PANEL_GAP = 10;

export interface PanelBox { offset: number; width: number }
/** `reserve`: the room (px) the panels take right of the plot; `at`: each shown panel's left edge as an offset from
 * the plot's right edge, and its width. */
export interface SideLayout { reserve: number; at: Partial<Record<SidePanel, PanelBox>> }

export function sideLayout(shown: readonly SidePanel[]): SideLayout {
  const at: SideLayout["at"] = {};
  let reserve = 0;
  for (const k of ORDER) {
    if (!shown.includes(k)) continue;
    at[k] = { offset: reserve + PANEL_GAP, width: PANEL_WIDTH[k] };
    reserve += PANEL_GAP + PANEL_WIDTH[k];
  }
  return { reserve, at };
}

/** The part of a row from `a` to `b` (pixels, either order) inside the plot's height `y`..`y + height`; null when none
 * of it is (a row out of the price axis' range is not drawn, and never widens the axis). */
export function clipBand(a: number, b: number, plot: { y: number; height: number }): [number, number] | null {
  const top = Math.max(Math.min(a, b), plot.y);
  const bottom = Math.min(Math.max(a, b), plot.y + plot.height);
  return bottom > top ? [top, bottom] : null;
}

/** Tops (px) for labels `row` px tall wanting tops `want`, in input order: none overlapping, each as near its wanted
 * place as the others allow, all within `top`..`bottom` (where they fit). Labels keep their wanted order. */
export function spreadLabels(want: readonly number[], row: number, top: number, bottom: number): number[] {
  const order = want.map((_, i) => i).sort((a, b) => want[a] - want[b] || a - b);
  const at = order.map((i) => Math.min(Math.max(want[i], top), bottom - row));
  for (let k = 1; k < at.length; k++) at[k] = Math.max(at[k], at[k - 1] + row);           // push down past the one above
  if (at.length) at[at.length - 1] = Math.min(at[at.length - 1], bottom - row);
  for (let k = at.length - 2; k >= 0; k--) at[k] = Math.min(at[k], at[k + 1] - row);      // then up from the bottom
  for (let k = 0; k < at.length; k++) at[k] = Math.max(at[k], k ? at[k - 1] + row : top); // no room: from the top down
  const out = new Array<number>(want.length);
  order.forEach((i, k) => { out[i] = at[k]; });
  return out;
}
