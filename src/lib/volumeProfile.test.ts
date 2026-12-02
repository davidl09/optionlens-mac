import { describe, expect, it } from "vitest";
import type { VolumeProfile } from "../api/types";
import { binSegments, binText, levelLabels, profileOverlay } from "./volumeProfile";

const bin = (low: number, volume: number, up: number) => ({ low, high: low + 0.5, volume, up_volume: up, down_volume: volume - up });
const PROFILE: VolumeProfile = {
  symbol: "AAPL", range: "1d", extended: false, interval: "1m", approximate: false, bars: 390, start: null, end: null,
  sources: ["questrade"], missing: [], problem: null,
  bins: [bin(100, 100, 50), bin(100.5, 400, 300), bin(101, 200, 0), bin(101.5, 300, 300)],
  total_volume: 1000, bin_size: 0.5, poc: 100.75, value_area_high: 102, value_area_low: 100.5, value_area_volume: 900,
  value_area_share: 0.7,
};

describe("volume profile overlay", () => {
  it("scales the bins to the largest and flags the value area", () => {
    const o = profileOverlay(PROFILE)!;
    expect(o.bins.map((b) => b.scale)).toEqual([0.25, 1, 0.5, 0.75]);
    expect(o.bins.map((b) => b.inValueArea)).toEqual([false, true, true, true]);
    expect([o.poc, o.val, o.vah, o.total]).toEqual([100.75, 100.5, 102, 1000]);
  });

  it("has nothing to draw without volume", () => {
    expect(profileOverlay({ ...PROFILE, bins: [], total_volume: 0, poc: null, value_area_high: null, value_area_low: null })).toBeNull();
  });

  it("fills its panel from the left: up volume next to the price plot, down volume beyond", () => {
    const o = profileOverlay(PROFILE)!;
    const left = 1000, width = 200;   // the longest bin (bins[1]) fills the panel
    expect(binSegments(o.bins[1], left, width)).toEqual({ up: [1000, 1150], down: [1150, 1200] });
    expect(binSegments(o.bins[2], left, width)).toEqual({ up: [1000, 1000], down: [1000, 1100] });
    expect(binSegments(o.bins[3], left, width)).toEqual({ up: [1000, 1150], down: [1150, 1150] });
  });

  it("formats the hover line and the level labels", () => {
    const o = profileOverlay(PROFILE)!;
    expect(binText(o, o.bins[1])).toBe("100.50–101.00 · Vol 400 (40.0%) · 75.0% in up bars");
    expect(binText(o, { ...o.bins[0], volume: 0, up_volume: 0, down_volume: 0 })).toBe("100.00–100.50 · Vol 0 (0.00%)");
    expect(levelLabels(o)).toEqual({ poc: "POC 100.75", vah: "VAH 102.00", val: "VAL 100.50" });
  });
});
