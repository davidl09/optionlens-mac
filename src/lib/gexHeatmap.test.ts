import { describe, expect, it } from "vitest";
import type { GexHeatmap, GexHeatmapColumn } from "../api/types";
import { heatmapView, priceNote, regimeText, sourceText, staleText } from "./gexHeatmap";

const col = (at: string, spot: number | null, over: Partial<GexHeatmapColumn> = {}): GexHeatmapColumn => ({
  at: `2026-12-29T${at}:00Z`, spot, source: spot === null ? null : "logged", chain_asof: spot === null ? null : "2026-12-28T15:00:00Z", oi_stale: false,
  total_net_gex: 1e9, total_naive: spot === null ? null : 1e9, total_flow: null, ...over });
const map = (columns: GexHeatmapColumn[], net: (number | null)[][]): GexHeatmap => ({
  symbol: "SPX", day: "2026-12-29", days: ["2026-12-29"], evaluated_at: "2026-12-29T15:00:00Z", expiries_filter: "near", sign_model: "naive", range: "2",
  reason: null, strikes: [100, 105, 110], columns, net_gex: net });

describe("gamma heatmap", () => {
  const h = map([col("14:35", 102.5, { source: "rebuilt" }), col("14:40", null), col("14:45", 120)], [[1, -2, null], [null, null, null], [3, 4, 5]]);
  it("puts times on x, strikes on y and the price between its strikes; gaps stay empty", () => {
    const v = heatmapView(h);
    expect(v.xLabels).toEqual(["09:35", "09:40", "09:45"]);
    expect(v.cells).toEqual([{ x: 0, y: 0, value: 1 }, { x: 0, y: 1, value: -2 }, { x: 2, y: 0, value: 3 }, { x: 2, y: 1, value: 4 }, { x: 2, y: 2, value: 5 }]);
    expect(v.price).toEqual([0.5, null, null]);               // 120 is above the strikes shown
    expect(v.maxAbs).toBe(4);
  });
  it("names each column's source and the empty times", () => {
    expect(sourceText(h)).toMatch(/^Logged live: 09:45\. Rebuilt afterwards: 09:35 \(approximate.*\)\. No data: 09:40\.$/);
  });
  it("makes no regime call when naive and flow disagree", () => {
    expect(regimeText(h)).toContain("no measured flow to check it against");
    const split = map([col("14:35", 101, { total_flow: 5e8 }), col("14:40", 101, { total_flow: -5e8 })], [[1, 1, 1], [1, 1, 1]]);
    expect(regimeText(split)).toContain("They disagree: no regime call (disagreed at 1 of 2 times).");
    expect(regimeText(map([col("14:35", 101, { total_flow: 5e8 })], [[1, 1, 1]]))).toMatch(/They agree\.$/);
  });
  it("warns about old open interest and says whose prices these are", () => {
    expect(staleText(h)).toBeNull();
    expect(staleText(map([col("14:35", 101, { oi_stale: true })], [[1, 1, 1]]))).toContain("every column uses the option chain fetched Dec 28");
    expect(priceNote("SPX")).toContain("ES and MES trade at a different level");
    expect(priceNote("SPY")).toBe("Strikes and the line are SPY prices.");
  });
});
