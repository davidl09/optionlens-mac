import { describe, expect, it } from "vitest";
import type { IvHvZ } from "../api/types";
import { fmt } from "./format";
import { ivhvZClass, ivhvZHint, ivhvZTitle } from "./ivhv";

const Z: IvHvZ = { ratio: 1.4, z: 1.8, mean: 1.1, std: 0.1667, n: 199, window: 252, min_obs: 60, reason: null };

describe("IV/HV z-score", () => {
  it("formats signed sigmas with one decimal", () => {
    expect(fmt(1.83, "zscore")).toBe("+1.8σ");
    expect(fmt(-0.96, "zscore")).toBe("-1.0σ");
    expect(fmt(0.02, "zscore")).toBe("0.0σ");
    expect(fmt(-0.02, "zscore")).toBe("0.0σ");
    expect(fmt(null, "zscore")).toBe("—");
  });
  it("colours rich premium warn and cheap premium accent beyond ±1σ", () => {
    expect(ivhvZClass(1.8)).toBe("warn-text");
    expect(ivhvZClass(-1.2)).toBe("accent-text");
    expect(ivhvZClass(0.9)).toBe("");
    expect(ivhvZClass(null)).toBe("");
  });
  it("explains the basis, or why there is no z", () => {
    expect(ivhvZTitle(Z)).toBe("IV30 / HV20 vs its last 252 sessions (199 days with both): mean 1.10×, std 0.17. Above +1σ premium is rich, below −1σ cheap.");
    const none = { ...Z, z: null, mean: null, std: null, n: 23, reason: "needs 60 days of IV history, has 23" };
    expect(ivhvZTitle(none)).toContain("needs 60 days of IV history, has 23");
    expect(ivhvZHint(none)).toBe("Needs 60 days of IV history, has 23.");
  });
});
