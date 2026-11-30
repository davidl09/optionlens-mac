import { describe, expect, it } from "vitest";
import { gexRegimeText, strikeIndexOf } from "./gex";

describe("gamma exposure helpers", () => {
  it("places spot between strikes", () => {
    expect(strikeIndexOf([100, 105, 110], 107.5)).toBeCloseTo(1.5);
    expect(strikeIndexOf([100, 105, 110], 105)).toBeCloseTo(1);
    expect(strikeIndexOf([100, 105, 110], 90)).toBe(0);
    expect(strikeIndexOf([100, 105, 110], 120)).toBe(2);
    expect(strikeIndexOf([], 100)).toBe(0);
  });
  it("says what the dealers' gamma means, by the flip when there is one", () => {
    expect(gexRegimeText({ regime: "short_gamma", spot_above_flip: true })).toMatch(/^Spot is above the gamma flip: .*dampen/);
    expect(gexRegimeText({ regime: "long_gamma", spot_above_flip: false })).toMatch(/below the gamma flip: .*amplify/);
    expect(gexRegimeText({ regime: "long_gamma", spot_above_flip: null })).toMatch(/^Net GEX is positive/);
    expect(gexRegimeText({ regime: "short_gamma", spot_above_flip: null })).toMatch(/^Net GEX is negative/);
    expect(gexRegimeText({ regime: null, spot_above_flip: null })).toBeNull();
  });
});
