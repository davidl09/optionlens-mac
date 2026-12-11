import { describe, expect, it } from "vitest";
import { flowCoverageText, GEX_DEFAULTS, gexFilterParts, gexMaxInView, gexPanel, gexRegimeText, gexSegments, gexSettings, gexStrikeTip, strikeIndexOf } from "./gex";

const FLOW = { net_vanna: 0, net_charm: 0, call_oi_low: 1, call_oi_high: 1, put_oi_low: 1, put_oi_high: 1 };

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
    expect(gexSettings("?expiries=week&range=25&walls=largest&sign_model=otm_customer")).toEqual({ expiries: "week", range: "25", walls: "largest", sign_model: "otm_customer" });
    expect(gexSettings("?expiries=2026-12-18")).toEqual({ ...GEX_DEFAULTS, expiries: "2026-12-18" });
    expect(gexSettings("?range=99&walls=nope&sign_model=x")).toEqual(GEX_DEFAULTS);
  });

  it("words the settings: the expiry set (or the one expiry), strikes, walls and sign model", () => {
    expect(gexFilterParts(GEX_DEFAULTS, ["2026-12-18", "2027-01-15"])).toEqual(["All expiries", "strikes ±15%", "walls support / resistance", "sign model naive"]);
    expect(gexFilterParts({ ...GEX_DEFAULTS, expiries: "2026-12-18", range: "all", walls: "largest", sign_model: "covered_call" }, ["2026-12-18"]))
      .toEqual(["2026-12-18 expiries", "strikes All", "walls largest", "sign model covered calls"]);
  });
  it("lists a strike's GEX and open interest in its tooltip", () => {
    const tip = gexStrikeTip({ strike: 245, call_gex: 1.2e6, put_gex: -3.4e5, net_gex: 8.6e5, call_oi: 1234, put_oi: 567, ...FLOW });
    expect(tip).toContain("Strike $245.00");
    expect(tip.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim()).toBe("Strike $245.00 Call GEX 1.2M Put GEX -340.0K Net 860.0K Call OI / put OI 1,234 / 567");
  });

  const strike = (k: number, call: number, put: number) => ({ strike: k, call_gex: call, put_gex: put, net_gex: call + put, call_oi: 1, put_oi: 1, ...FLOW });

  it("sizes the chart's GEX panel rows by the closest strikes and its bars by the largest GEX in view", () => {
    const p = gexPanel({ strikes: [strike(110, 5, -1), strike(100, 2, -8), strike(102.5, 1, 0)] })!;
    expect(p.strikes.map((s) => s.strike)).toEqual([100, 102.5, 110]);
    expect(p.step).toBe(2.5);
    expect(gexMaxInView(p, 0, 1000)).toBe(8);
    expect(gexMaxInView(p, 102, 111)).toBe(5);       // 100's row (98.75–101.25) is out of view
    expect(gexMaxInView(p, 101, 103)).toBe(8);       // ...and in it again: rows count from their half-step edge
    expect(gexMaxInView(p, 104, 108)).toBe(0);
    expect(gexPanel({ strikes: [strike(100, 1, -1)] })!.step).toBe(1);
    expect(gexPanel({ strikes: [] })).toBeNull();
  });

  it("draws call GEX right of the centre line and put GEX left of it", () => {
    expect(gexSegments(strike(100, 4, -8), 500, 60, 8)).toEqual({ call: [500, 530], put: [440, 500] });
    expect(gexSegments(strike(100, 0, 0), 500, 60, 0)).toEqual({ call: [500, 500], put: [500, 500] });
  });
});

describe("flowCoverageText", () => {
  it("says how much open interest the flow model measured, or that none is yet", () => {
    expect(flowCoverageText(null)).toBeNull();
    expect(flowCoverageText({ oi_share: 0.412, contracts: 351, window_days: 14 })).toBe("Measured flow: 41.2% of the open interest (351 contracts, last 14 days); the rest uses the naive side.");
    expect(flowCoverageText({ oi_share: 0, contracts: 0, window_days: 14 })).toMatch(/^Measured flow: no contract has enough one-sided customer flow yet/);
  });
});
