import { describe, expect, it } from "vitest";
import type { MacroEvent, SignalStat } from "../api/types";
import {
  bandOnStrikes, bandRangeText, charmToCloseText, collectingText, distanceText, eventTimeText, flipBand, flipsText, flipZoneText, flowText,
  cashoutBasisText, gammaLevels, holdRateText, scorecardRow, sortScorecard, impliedMoveText, ivScenarioRows, levelTag, levelText, macroEventText, modelShiftText, nextMacroEvents, oiAgeText,
  strengthText, untilText, WALL_STATUS, wallNote, zoneShort,
} from "./dealer";

describe("hedge flows", () => {
  it("words a flow as dealers buying or selling", () => {
    expect(flowText(2.1e7)).toBe("+$21.0M buy");
    expect(flowText(-5.24e6)).toBe("−$5.2M sell");
    expect(flowText(0)).toBe("$0");
    expect(flowText(null)).toBe("—");
  });

  it("says when the charm horizon ends: the time today, the weekday on another day", () => {
    // 2026-12-09 is a Wednesday; 21:00Z = 16:00 ET
    expect(untilText("2026-12-09T21:00:00Z", "2026-12-09T15:30:00Z")).toBe("16:00");
    expect(untilText("2026-12-14T21:00:00Z", "2026-12-11T22:00:00Z")).toBe("Mon 16:00");
    expect(charmToCloseText({ flow: 2.1e7, until: "2026-12-09T21:00:00Z", hours: 5.5, path: [] }, "2026-12-09T15:30:00Z"))
      .toBe("Charm flow to close: +$21.0M buy (until 16:00)");
  });

  it("pairs the IV scenarios by size, drop and rise", () => {
    const v = [-10, -5, -1, 1, 5, 10].map((p) => ({ iv_change_pts: p, flow: -p * 1e6 }));
    expect(ivScenarioRows(v)).toEqual([
      { pts: 1, drop: 1e6, rise: -1e6 }, { pts: 5, drop: 5e6, rise: -5e6 }, { pts: 10, drop: 1e7, rise: -1e7 },
    ]);
    expect(ivScenarioRows([{ iv_change_pts: -1, flow: 3 }])).toEqual([{ pts: 1, drop: 3, rise: null }]);
  });
});

describe("walls", () => {
  it("gives every status a label and a tone", () => {
    expect(Object.fromEntries(Object.entries(WALL_STATUS).map(([k, v]) => [k, v.tone])))
      .toEqual({ approaching: "warn", testing: "info", held: "pos", broken: "neg", away: "neutral" });
  });

  it("words the zone compactly, the status first unless away", () => {
    expect(zoneShort("put", { beyond_regime: "short_gamma" })).toBe("support · below: short gamma (faster moves)");
    expect(zoneShort("call", { beyond_regime: "long_gamma" })).toBe("resistance · above: long gamma (damped moves)");
    expect(zoneShort("call", { beyond_regime: null })).toBe("resistance");
    expect(wallNote("put", { status: "testing", beyond_regime: "short_gamma" })).toBe("testing · support · below: short gamma (faster moves)");
    expect(wallNote("call", { status: "away", beyond_regime: null })).toBe("resistance");
  });

  it("states distance, strength and hold rate (collecting while phase 2 has none)", () => {
    expect(distanceText({ distance: 18.58, distance_pct: 0.0803 })).toBe("+$18.58 (+8.03%)");
    expect(distanceText({ distance: -16.42, distance_pct: -0.071 })).toBe("−$16.42 (-7.10%)");
    expect(strengthText({ strength: 0.12, strength_bucket: "moderate" })).toBe("12.0% of total GEX · moderate");
    expect(strengthText({ strength: null, strength_bucket: null })).toBe("—");
    expect(holdRateText(null)).toBe("collecting");
    expect(holdRateText({ rate: 0.71, n: 48, min_n: 20, strength_bucket: "moderate", scope: "symbol" })).toBe("71.0% held (n = 48, moderate walls)");
    expect(holdRateText({ rate: 0.71, n: 48, min_n: 20, strength_bucket: "moderate", scope: "pooled" })).toBe("71.0% held (n = 48, moderate walls, all symbols)");
    expect(holdRateText({ rate: null, n: 7, min_n: 20, strength_bucket: "strong", scope: "pooled" })).toBe("collecting: 7 of 20 tests (strong walls, all symbols)");
  });

  it("words a level's range over the OI band", () => {
    expect(bandRangeText([215, 220])).toBe("215 – 220");
    expect(bandRangeText([250, 250])).toBe("unchanged");
    expect(bandRangeText([224.9, 227.3], "num2")).toBe("224.90 – 227.30");
    expect(bandRangeText(null)).toBeNull();
  });
});

describe("open interest age and the sign model", () => {
  it("names the close the OI is from and its age", () => {
    expect(oiAgeText("2026-12-08T21:00:00Z", 18.4, "2026-12-09T15:24:00Z")).toBe("OI: yesterday's close, 18 h old");
    expect(oiAgeText("2026-12-04T21:00:00Z", 66, "2026-12-07T15:00:00Z")).toBe("OI: Fri's close, 66 h old");
    expect(oiAgeText("2026-11-20T21:00:00Z", 400, "2026-12-07T15:00:00Z")).toBe("OI: Nov 20 close, 400 h old");
  });

  it("states the shift against naive, nothing for naive", () => {
    expect(modelShiftText("otm_customer", { flip: -2.8, call_wall: 5, put_wall: 0 })).toBe("vs naive: flip −2.80 · call wall +5 · put wall 0");
    expect(modelShiftText("covered_call", { flip: null, call_wall: 0, put_wall: 0 })).toBe("vs naive: flip n/a · call wall 0 · put wall 0");
    expect(modelShiftText("naive", { flip: 0, call_wall: 0, put_wall: 0 })).toBeNull();
  });
});

describe("flip band", () => {
  it("lists the flips and shades the transition zone only when it has width", () => {
    expect(flipsText({ near: 727.7, week: 730.5, all: 734.7, selected: 734.7 })).toBe("727.70 / 730.50 / 734.70");
    expect(flipsText({ near: null, week: 730.5, all: null, selected: null })).toBe("— / 730.50 / —");
    expect(flipBand([727.7, 734.7])).toEqual([727.7, 734.7]);
    expect(flipBand([734.7, 727.7])).toEqual([727.7, 734.7]);
    expect(flipBand([730, 730])).toBeNull();
    expect(flipBand(null)).toBeNull();
    expect(flipZoneText([727.7, 734.7])).toBe("Flip zone 727.70 – 734.70");
  });

  it("places the band on the strike axis as fractional indexes, clamped, none when outside", () => {
    const ks = [720, 725, 730, 735, 740];
    expect(bandOnStrikes(ks, [727.5, 736])).toEqual([1.5, 3.2]);
    expect(bandOnStrikes(ks, [710, 722.5])).toEqual([0, 0.5]);
    expect(bandOnStrikes(ks, [741, 745])).toBeNull();
    expect(bandOnStrikes(ks, null)).toBeNull();
    expect(bandOnStrikes([], [1, 2])).toBeNull();
  });
});

describe("chart levels", () => {
  const wall = (strike: number) => ({ strike, gex: 1 });
  const detail = (status: "testing" | "away", beyond: "long_gamma" | "short_gamma") =>
    ({ strike: 0, gex: 0, distance: 0, distance_pct: 0, strength: null, strength_bucket: null, status, beyond_regime: beyond, zone: "", hold_rate: null });

  it("labels the walls with status and zone and the flip, leaving out the ones without a value", () => {
    const levels = gammaLevels({ call_wall: wall(745), put_wall: wall(732.5), flip: 738.2,
      walls_detail: { call: detail("away", "long_gamma"), put: detail("testing", "short_gamma"), strike_step: 1, bars: 0 } });
    expect(levels).toEqual([
      { kind: "call", price: 745, label: "Call wall 745", note: "resistance · above: long gamma (damped moves)", status: null },
      { kind: "put", price: 732.5, label: "Put wall 732.5", note: "testing · support · below: short gamma (faster moves)", status: "testing" },
      { kind: "flip", price: 738.2, label: "Flip 738.20", note: null },
    ]);
    expect(levels.map(levelTag)).toEqual(["Call wall 745", "Put wall 732.5 · testing", "Flip 738.20"]);   // the chart's label column
    expect(levels.map(levelText)).toEqual([
      "Call wall 745 · resistance · above: long gamma (damped moves)", "Put wall 732.5 · testing · support · below: short gamma (faster moves)", "Flip 738.20",
    ]);
    expect(gammaLevels({ call_wall: null, put_wall: wall(735), flip: null, walls_detail: { call: null, put: null, strike_step: 1, bars: 0 } }))
      .toEqual([{ kind: "put", price: 735, label: "Put wall 735", note: null, status: null }]);
  });
});

describe("events", () => {
  const ev = (kind: "fomc" | "cpi", at: string, confirmed = true): MacroEvent => ({ kind, name: kind, date: at.slice(0, 10), at, source: "", confirmed });

  it("words an event's time and implied move", () => {
    expect(eventTimeText("2026-12-16T19:00:00Z")).toBe("Wed Dec 16, 14:00 ET");
    expect(impliedMoveText({ implied_move: 0.0123 })).toBe("±1.23%");
    expect(impliedMoveText({ implied_move: null })).toBeNull();
  });

  it("picks the next FOMC and CPI ahead, earliest first, unconfirmed marked", () => {
    const events = [ev("fomc", "2026-10-28T18:00:00Z"), ev("fomc", "2026-12-16T19:00:00Z"), ev("fomc", "2027-01-27T19:00:00Z"),
      ev("cpi", "2026-12-10T13:30:00Z", false), ev("cpi", "2027-01-13T13:30:00Z", false)];
    const next = nextMacroEvents(events, "2026-12-09T15:00:00Z");
    expect(next.map(macroEventText)).toEqual(["CPI Dec 10 08:30 (unconfirmed)", "FOMC Dec 16 14:00"]);
    expect(nextMacroEvents(events, "2027-02-01T00:00:00Z")).toEqual([]);
  });

  it("says what a phase-2 statistic is doing while it has no data", () => {
    expect(collectingText({ reason: "collecting" })).toBe("Collecting data");
    expect(collectingText({ reason: "collecting", since: "2026-12-09" })).toBe("Collecting since Dec 9");
    expect(collectingText({ reason: "collecting", since: "2026-12-09T14:30:00Z" })).toBe("Collecting since Dec 9");
  });
});

describe("scorecard and cash-out basis texts", () => {
  const stat = (o: Partial<SignalStat>): SignalStat => ({ signal: "wall_hold", metric: "hold_rate", symbol: null, strength_bucket: "strong", resolution: "5m",
    value: 0.8, baseline: 0.4, n: 30, ci: [0.62, 0.91], verdict: "useful", note: "", hit_rate: 0.8, avg_move: null, horizon_minutes: 0, ...o });
  it("formats rates as % and volatility ratios as ×, pooled as All symbols", () => {
    expect(scorecardRow(stat({}))).toMatchObject({ signal: "Walls hold", symbol: "All symbols", value: "80.0%", baseline: "40.0%", ci: "62.0% – 91.0%", verdict: "useful" });
    expect(scorecardRow(stat({ signal: "flip_regime", metric: "vol_ratio", symbol: "SPY", value: 2.03, baseline: 1, ci: [1.4, 2.6] }))).toMatchObject({ value: "2.03×", baseline: "1.00×", ci: "1.40× – 2.60×", symbol: "SPY" });
    expect(scorecardRow(stat({ signal: "vol_forecast", metric: "qlike_reduction", symbol: "AAPL", value: 0.45, baseline: 0, ci: [0.3, 0.58] }))).toMatchObject({ signal: "Volatility forecast vs HV30", value: "45.0%", baseline: "0.00%", ci: "30.0% – 58.0%" });
  });
  it("sorts useful first, pooled before a symbol", () => {
    const rows = sortScorecard([stat({ verdict: "no edge" }), stat({ verdict: "useful", symbol: "SPY" }), stat({ verdict: "useful" })]);
    expect(rows.map((r) => [r.verdict, r.symbol])).toEqual([["useful", null], ["useful", "SPY"], ["no edge", null]]);
  });
  it("says what the cash-out profit is measured from", () => {
    expect(cashoutBasisText({ kind: "prev_close", date: "2026-12-08", at: null })).toBe("Profit since the Dec 8 close");
    expect(cashoutBasisText({ kind: null, date: null, at: null })).toBe("Profit since the previous close (not stored: no profit)");
    expect(cashoutBasisText({ kind: "session_snapshot", date: "2026-12-09", at: "2026-12-09T14:35:00Z" })).toMatch(/^Profit since this session's first logged chain \(/);
  });
});
