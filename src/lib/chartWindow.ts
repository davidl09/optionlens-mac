// The part of the price chart in view (its zoom / pan window) as a time window, for what is computed over the bars
// in view (the volume profile: GET /volume-profile?start=&end=). Pure.
import { nyParts } from "./chartRange";

/** Bars starting from `start` to `end` (inclusive; a time or a date as the chart's categories have them). An open side
 * (null) is the range's own edge, so a window reaching the newest bar keeps taking new bars as they arrive. */
export interface ChartWindow { start: string | null; end: string | null }

/** The window of categories `from`..`to` (indices, rounded to the nearest) of `times`; null when it is all of them. */
export function chartWindow(times: readonly string[], from: number, to: number): ChartWindow | null {
  const last = times.length - 1;
  if (last < 0) return null;
  const a = Math.min(last, Math.max(0, Math.round(from)));
  const b = Math.min(last, Math.max(a, Math.round(to)));
  const w = { start: a > 0 ? times[a] : null, end: b < last ? times[b] : null };
  return w.start === null && w.end === null ? null : w;
}

/** The category indices a zoom of `startPct`..`endPct` (0–100, as ECharts' dataZoom keeps it) shows of `count`. */
export function zoomIndices(count: number, startPct: number, endPct: number): [number, number] {
  const span = Math.max(0, count - 1);
  return [(startPct / 100) * span, (endPct / 100) * span];
}

export const sameWindow = (a: ChartWindow | null, b: ChartWindow | null) =>
  a === b || (a !== null && b !== null && a.start === b.start && a.end === b.end);

/** US options trading hours, New York minutes of the day: 09:30–16:00. */
export const OPTIONS_OPEN_MIN = 9 * 60 + 30;
export const OPTIONS_CLOSE_MIN = 16 * 60;

/** The category indices (first, last) of the newest trade date's options hours (09:30–16:00 ET) in `times`, so far:
 * the window grows with each new bar until the close. null when no category falls in those hours. */
export function optionsHoursIndices(times: readonly string[]): [number, number] | null {
  const at = times.map((ts) => {
    const p = nyParts(Date.parse(ts));
    const min = p.hour * 60 + p.minute;
    return { day: `${p.month}-${p.day}`, open: min >= OPTIONS_OPEN_MIN && min < OPTIONS_CLOSE_MIN };
  });
  let to = at.length - 1;
  while (to >= 0 && !at[to].open) to--;
  if (to < 0) return null;
  let from = to;
  while (from > 0 && at[from - 1].open && at[from - 1].day === at[to].day) from--;
  return [from, to];
}
