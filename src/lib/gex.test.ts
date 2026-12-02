import { describe, expect, it } from "vitest";
import { GEX_DEFAULTS, gexRegimeText, gexSettings, gexStrikeTip, strikeIndexOf } from "./gex";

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
  it("reads the Gamma exposure tab's settings from its query string, the defaults for the rest", () => {
    expect(gexSettings("")).toEqual(GEX_DEFAULTS);
    expect(gexSettings("?expiries=week&range=25&walls=largest")).toEqual({ expiries: "week", range: "25", walls: "largest" });
    expect(gexSettings("?expiries=2026-12-18")).toEqual({ ...GEX_DEFAULTS, expiries: "2026-12-18" });
    expect(gexSettings("?range=99&walls=nope")).toEqual(GEX_DEFAULTS);
  });
  it("lists a strike's GEX and open interest in its tooltip", () => {
    const tip = gexStrikeTip({ strike: 245, call_gex: 1.2e6, put_gex: -3.4e5, net_gex: 8.6e5, call_oi: 1234, put_oi: 567 });
    expect(tip).toContain("Strike $245.00");
    expect(tip.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim()).toBe("Strike $245.00 Call GEX 1.2M Put GEX -340.0K Net 860.0K Call OI / put OI 1,234 / 567");
  });
});
