// The gamma heatmap (GET /gex/heatmap) as cells, the price line and its texts. Pure.
import type { GexHeatmap, GexHeatmapColumn } from "../api/types";
import { nyClock, shortDate } from "./dates";
import { fmt, type MoneyStyle } from "./format";
import { strikeIndexOf } from "./gex";
import type { HeatCell } from "./heatScale";

/** The colours end at this quantile of |net GEX|: gamma at the money before an expiry would wash out the rest. */
const COLOR_QUANTILE = 0.97;

const clock = (c: GexHeatmapColumn) => nyClock(c.at).time;

/** Times on x, strikes on y (low to high), the price as a line along the columns. */
export function heatmapView(h: GexHeatmap) {
  const cells: HeatCell[] = h.net_gex.flatMap((r, x) => r.flatMap((value, y) => (value === null ? [] : [{ x, y, value }])));
  const sizes = cells.map((c) => Math.abs(c.value as number)).sort((a, b) => a - b);
  const [lo, hi] = [h.strikes[0], h.strikes[h.strikes.length - 1]];
  return {
    xLabels: h.columns.map(clock),
    yLabels: h.strikes.map((k) => fmt(k, "num")),
    cells,
    price: h.columns.map((c) => (c.spot !== null && c.spot >= lo && c.spot <= hi ? strikeIndexOf(h.strikes, c.spot) : null)),
    maxAbs: sizes[Math.floor(COLOR_QUANTILE * (sizes.length - 1))] || undefined,
  };
}

/** The naive and the measured-flow totals point the same way (null: no measured flow then). */
export function modelsAgree(c: GexHeatmapColumn): boolean | null {
  return c.total_naive === null || c.total_flow === null ? null : c.total_naive * c.total_flow >= 0;
}

const side = (v: number) => (v >= 0 ? "long gamma" : "short gamma");

/** The newest time's total and whether the two regime models agree, in a sentence (null: nothing shown). */
export function regimeText(h: GexHeatmap, money?: MoneyStyle): string | null {
  const last = h.columns.filter((c) => c.source && c.total_naive !== null).at(-1);
  if (!last || last.total_naive === null) return null;
  const big = (v: number) => fmt(v, "bigmoney", money);
  const naive = `naive ${big(last.total_naive)} (${side(last.total_naive)})`;
  if (last.total_flow === null) return `Net GEX at ${clock(last)}: ${naive}; no measured flow to check it against.`;
  const both = h.columns.filter((c) => modelsAgree(c) !== null);
  const split = both.filter((c) => !modelsAgree(c)).length;
  const verdict = modelsAgree(last) ? "They agree" : "They disagree: no regime call";
  return `Net GEX at ${clock(last)}: ${naive}, measured flow ${big(last.total_flow)} (${side(last.total_flow)}). ${verdict}${split ? ` (disagreed at ${split} of ${both.length} times)` : ""}.`;
}

/** What the columns were made from: "Logged live 12:25–15:55 · rebuilt 09:35–12:20 …" (runs of one source). */
export function sourceText(h: GexHeatmap): string {
  const runs: { source: GexHeatmapColumn["source"]; from: string; to: string }[] = [];
  for (const c of h.columns) {
    const prev = runs.at(-1);
    if (prev && prev.source === c.source) prev.to = clock(c);
    else runs.push({ source: c.source, from: clock(c), to: clock(c) });
  }
  const of = (s: GexHeatmapColumn["source"]) => runs.filter((r) => r.source === s).map((r) => (r.from === r.to ? r.from : `${r.from}–${r.to}`)).join(", ");
  const [logged, rebuilt, empty] = [of("logged"), of("rebuilt"), of(null)];
  return [
    logged && `Logged live: ${logged}.`,
    rebuilt && `Rebuilt afterwards: ${rebuilt} (approximate: the day's option chain with implied volatility held still; near expiry the biggest strike and the total's sign can be wrong).`,
    empty && `No data: ${empty}.`,
  ].filter(Boolean).join(" ");
}

/** A warning when columns use open interest older than the latest published then (null: none). */
export function staleText(h: GexHeatmap): string | null {
  const stale = h.columns.filter((c) => c.oi_stale);
  const asof = stale.at(-1)?.chain_asof;
  if (!stale.length || !asof) return null;
  return `Old open interest: ${stale.length === h.columns.filter((c) => c.source).length ? "every column uses" : `${stale.length} columns use`} the option chain fetched ${shortDate(asof.slice(0, 10))}, before that day's update. Strikes can be off.`;
}

const LEVEL_NOTE: Record<string, string> = { SPX: "ES and MES", NDX: "NQ and MNQ", RUT: "RTY and M2K" };

/** Whose prices the axis and the line are. */
export function priceNote(symbol: string): string {
  const fut = LEVEL_NOTE[symbol];
  return `Strikes and the line are ${symbol} prices${fut ? `, not futures: ${fut} trade at a different level` : ""}.`;
}
