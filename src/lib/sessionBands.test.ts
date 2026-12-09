import { describe, expect, it } from "vitest";
import type { BarSession } from "../api/types";
import type { Slot } from "./chartGaps";
import { offHours, SESSION_LABEL, sessionBands, sessionsShown } from "./sessionBands";

const bars = (kinds: (BarSession | null | undefined)[]) => kinds.map((session) => ({ session }));
const slotsOf = (n: number): Slot[] => Array.from({ length: n }, (_, bar) => ({ bar }));

describe("session bands (the engine's per-bar session)", () => {
  it("one band per run of bars in a session outside regular hours, labelled", () => {
    const b = bars(["overnight", "overnight", "pre", "pre", "regular", "regular", "post", "post", "post"]);
    expect(sessionBands(slotsOf(b.length), b)).toEqual([
      { from: 0, to: 1, session: "overnight", label: "Overnight session" },
      { from: 2, to: 3, session: "pre", label: "Pre-market" },
      { from: 6, to: 8, session: "post", label: "After-hours" },
    ]);
  });

  it("across trade dates (5D): each day's runs; regular-only bars give none", () => {
    const b = bars(["post", "pre", "regular", "post"]);   // one day's after-hours, then the next day's pre-market
    expect(sessionBands(slotsOf(4), b).map((x) => [x.from, x.to, x.session])).toEqual([[0, 0, "post"], [1, 1, "pre"], [3, 3, "post"]]);
    expect(sessionBands(slotsOf(3), bars(["regular", "regular", "regular"]))).toEqual([]);
  });

  it("a marked gap's slots end a run (gaps are shaded on their own); untagged bars are not shaded", () => {
    const b = bars(["pre", "pre", "pre", undefined, null]);
    const slots: Slot[] = [{ bar: 0 }, { bar: 1 }, { gap: 0, ts: "x" }, { bar: 2 }, { bar: 3 }, { bar: 4 }];
    expect(sessionBands(slots, b).map((x) => [x.from, x.to])).toEqual([[0, 1], [3, 3]]);
  });

  it("names the sessions shown in trade-date order", () => {
    expect(sessionsShown(bars(["post", "regular", "pre", "overnight"]))).toEqual(["overnight", "pre", "post"]);
    expect(sessionsShown(bars(["regular", undefined]))).toEqual([]);
    expect(offHours("regular")).toBeNull();
    expect(SESSION_LABEL[offHours("post")!]).toBe("After-hours");
  });
});
