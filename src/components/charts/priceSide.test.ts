import { describe, expect, it } from "vitest";
import type { GammaLevel } from "../../lib/dealer";
import { edgeTags, lastClose } from "./priceSide";

// a price axis from 718 (bottom, y=300) to 724 (top, y=0): 50 px per dollar
const yOf = (price: number) => (724 - price) * 50;
const L = (kind: GammaLevel["kind"], price: number, label: string): GammaLevel => ({ kind, price, label, note: null });

describe("edgeTags", () => {
  it("pins levels outside the visible range to the nearer edge with their distance from spot; in-range levels get none", () => {
    const levels = [L("call", 730, "Call wall 730"), L("put", 715, "Put wall 715"), L("flip", 736.44, "Flip 736.44"), L("put", 720, "Put wall 720")];
    const tags = edgeTags(levels, yOf, 0, 300, 722.62);
    expect(tags).toEqual([
      { kind: "call", edge: "top", slot: 0, text: "▲ Call wall 730 · +1.0%" },     // the nearest sits at the edge
      { kind: "flip", edge: "top", slot: 1, text: "▲ Flip 736.44 · +1.9%" },
      { kind: "put", edge: "bottom", slot: 0, text: "▼ Put wall 715 · -1.1%" },
    ]);
  });
  it("leaves the distance out without a price", () => {
    expect(edgeTags([L("call", 730, "Call wall 730")], yOf, 0, 300, null)[0].text).toBe("▲ Call wall 730");
  });
});

describe("lastClose", () => {
  it("is the newest bar's close, skipping gaps", () => {
    expect(lastClose([{ close: 1 }, { close: 2 }, null])).toBe(2);
    expect(lastClose([])).toBeNull();
  });
});
