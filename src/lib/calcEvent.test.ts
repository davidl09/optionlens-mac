import { describe, expect, it } from "vitest";
import type { CalcEvent, CalcLeg } from "../api/types";
import { EV_FORECAST, EV_FORECAST_EARNINGS, earningsNote, evLabel, evTitle, ivAfterEarnings, legIvNotes, volBasisText } from "./calcEvent";

const EVENT: CalcEvent = {
  earnings_date: "2026-12-02", reaction_date: "2026-12-03", implied_move_pct: 0.1278, base_iv: 0.4231, method: "post_event_pair",
  expiries_used: ["2026-12-04", "2026-12-24"], applied: true, reason: null,
};
const G = { delta: 0, gamma: 0, theta: 0, vega: 0 };
const leg = (o: Partial<CalcLeg>): CalcLeg => ({ kind: "option", right: "C", strike: 200, qty: 1, price: 1, iv: 0.62, mid: 1, iv_eval: 0.62, iv_expiry: 0.62, iv_base: null, base_floored: false, greeks: G, ...o });
const FRONT = leg({ expiry: "2026-12-04", qty: -1, iv: 0.917, iv_eval: 0.917, iv_expiry: null, iv_base: 0.4231 });
const BACK = leg({ expiry: "2026-12-24", iv_expiry: 0.418, iv_base: 0.418 });

describe("earnings note", () => {
  it("names the event, the implied move and the back month's IV after earnings", () => {
    expect(earningsNote(EVENT, [FRONT, BACK])).toBe("Earnings 2026-12-02 (implied move ±12.8%): IV crush modelled — back-month IV after earnings 42%");
    expect(ivAfterEarnings(EVENT, [BACK, FRONT])).toBe(0.418);
    expect(ivAfterEarnings(EVENT, [])).toBe(0.4231);                    // no crushed leg: the chain's ex-event IV
  });

  it("says when the crush is off or could not be estimated", () => {
    expect(earningsNote({ ...EVENT, applied: false, reason: "switched off (earnings_crush=false)" }, [])).toBe(
      "Earnings 2026-12-02 (implied move ±12.8%): IV crush off — every leg keeps its IV through the report");
    const none: CalcEvent = { ...EVENT, implied_move_pct: null, base_iv: null, method: null, expiries_used: null, applied: false, reason: "the term structure prices no earnings premium" };
    expect(earningsNote(none, [])).toBe("Earnings 2026-12-02: IV crush not modelled — the term structure prices no earnings premium");
    expect(earningsNote({ ...none, earnings_date: null }, [])).toContain("Earnings 2026-12-03:");
  });
});

describe("IVs used per leg", () => {
  it("lists the dates whose IV differs from the entered one (+ shift)", () => {
    expect(legIvNotes(BACK, 0, "2026-11-25", "2026-12-04")).toEqual(["at 2026-12-04: 41.8%"]);
    expect(legIvNotes(FRONT, 0, "2026-11-25", "2026-12-04")).toEqual([]);
    expect(legIvNotes({ ...BACK, iv_eval: 0.67, iv_expiry: 0.468 }, 0.05, "2026-11-25", "2026-12-04")).toEqual(["at 2026-12-04: 46.8%"]);
    expect(legIvNotes({ ...BACK, iv_eval: 0.7 }, 0, "2026-12-01", "2026-12-04")).toEqual(["at 2026-12-01: 70.0%", "at 2026-12-04: 41.8%"]);
    expect(legIvNotes({ ...BACK, iv_eval: 0.418 }, 0, "2026-12-04", "2026-12-04")).toEqual(["at 2026-12-04: 41.8%"]);   // one date, once
    expect(legIvNotes({ ...BACK, base_floored: true }, 0, "2026-11-25", "2026-12-04")).toEqual(["at 2026-12-04: 41.8%", "ex-earnings IV floored"]);
    expect(legIvNotes(leg({ kind: "stock", iv: null }), 0, "x", null)).toEqual([]);
  });
});

describe("EV (forecast) label and basis", () => {
  it("says forecast + earnings when the engine added the implied earnings move", () => {
    expect(evLabel("har_blend+earnings")).toBe("EV (forecast + earnings)");
    expect(EV_FORECAST_EARNINGS).toBe("EV (forecast + earnings)");
    expect(evLabel("har_blend")).toBe(EV_FORECAST);
    expect(evLabel("hv30+earnings")).toBe(EV_FORECAST_EARNINGS);
    expect(evLabel(null)).toBe("EV (forecast)");
    expect(evLabel(undefined)).toBe("EV (forecast)");
  });

  const B = { method: "har_blend" as const, earnings: false, forecast_vol: 0.2112, horizon: 36, iv: 0.1801, hv30: 0.3312 };
  it("writes the forecast against the implied and last 30 days' vol", () => {
    expect(volBasisText(B)).toBe("forecast vol 21% (implied 18%, last 30 days 33%)");
    expect(volBasisText({ ...B, earnings: true })).toBe("forecast vol 21% (implied 18%, last 30 days 33%) + earnings move");
    expect(volBasisText({ ...B, iv: null })).toBe("forecast vol 21% (last 30 days 33%)");
    expect(volBasisText({ ...B, method: "hv30", forecast_vol: 0.3312, iv: null })).toBe("forecast vol 33% (last 30 days 33%) · last 30 days' realized vol (no forecast fitted yet)");
    expect(volBasisText({ ...B, method: "reversion" })).toContain("· recent realized vol reverting to its 1-year norm");
    expect(volBasisText({ ...B, forecast_vol: null })).toBeNull();
    expect(volBasisText(null)).toBeNull();
  });

  it("titles the EV cell with the basis and horizon", () => {
    expect(evTitle("har_blend", B)).toBe("EV (forecast): expected P/L at expiry if the stock moves with the forecast volatility (no drift) — forecast vol 21% (implied 18%, last 30 days 33%) over 36 days");
    expect(evTitle("har_blend+earnings", { ...B, earnings: true })).toMatch(/^EV \(forecast \+ earnings\): .* \+ earnings move over 36 days, plus the market-implied earnings move/);
    expect(evTitle(null, null)).toBe("EV (forecast): expected P/L at expiry if the stock moves with the forecast volatility (no drift)");
  });
});
