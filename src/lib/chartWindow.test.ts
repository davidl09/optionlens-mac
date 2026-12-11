import { describe, expect, it } from "vitest";
import { chartWindow, optionsHoursIndices, sameWindow, zoomIndices } from "./chartWindow";

const T = ["09:30", "09:31", "09:32", "09:33", "09:34"];

describe("the chart's window in view", () => {
  it("is none when every bar is in view", () => {
    expect(chartWindow(T, 0, 4)).toBeNull();
    expect(chartWindow(T, -1, 9)).toBeNull();
    expect(chartWindow([], 0, 0)).toBeNull();
  });

  it("names the first and last bar in view, leaving the range's own edges open", () => {
    expect(chartWindow(T, 2, 4)).toEqual({ start: "09:32", end: null });      // up to the newest bar: open-ended
    expect(chartWindow(T, 0, 2)).toEqual({ start: null, end: "09:32" });
    expect(chartWindow(T, 1.4, 2.6)).toEqual({ start: "09:31", end: "09:33" });
    expect(chartWindow(T, 3, 1)).toEqual({ start: "09:33", end: "09:33" });   // never inverted
  });

  it("maps the zoom's percentages to category indices", () => {
    expect(zoomIndices(5, 0, 100)).toEqual([0, 4]);
    expect(zoomIndices(5, 50, 100)).toEqual([2, 4]);
    expect(zoomIndices(1, 0, 100)).toEqual([0, 0]);
  });

  it("compares windows by value", () => {
    expect(sameWindow(null, null)).toBe(true);
    expect(sameWindow({ start: "a", end: null }, { start: "a", end: null })).toBe(true);
    expect(sameWindow({ start: "a", end: null }, null)).toBe(false);
    expect(sameWindow({ start: "a", end: null }, { start: "a", end: "b" })).toBe(false);
  });
});

describe("optionsHoursIndices", () => {
  // EST (UTC−5): 09:30 ET is 14:30Z
  const t = (d: string, hm: string) => new Date(`2026-12-${d}T${hm}:00-05:00`).toISOString();
  it("holds the latest day's 09:30–16:00 so far, past the after-hours bars", () => {
    const times = [t("10", "15:59"), t("10", "16:00"), t("11", "04:00"), t("11", "09:29"), t("11", "09:30"), t("11", "12:00"), t("11", "15:59"), t("11", "16:00"), t("11", "17:00")];
    expect(optionsHoursIndices(times)).toEqual([4, 6]);
  });
  it("grows with the session and is null before any regular bar", () => {
    expect(optionsHoursIndices([t("11", "08:00"), t("11", "09:30"), t("11", "09:31")])).toEqual([1, 2]);
    expect(optionsHoursIndices([t("11", "04:00"), t("11", "08:00")])).toBeNull();
  });
});
