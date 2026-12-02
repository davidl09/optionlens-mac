import { describe, expect, it } from "vitest";
import type { Leg } from "../api/types";
import { calculatorLink, contractKey, handOverLegs, heldQty, openInCalculator, withoutContract } from "./legs";

const opt = (right: "C" | "P", strike: number, qty: number, expiry = "2026-12-18"): Leg => ({ kind: "option", right, strike, expiry, qty });

describe("heldQty", () => {
  it("nets the legs per contract; stock and contracts netting to zero are left out", () => {
    const held = heldQty([opt("C", 230, 1), opt("C", 230, 1), opt("P", 220, -1), opt("C", 240, 1), opt("C", 240, -1),
      { kind: "stock", qty: 100 }, opt("C", 230, -1, "2027-01-15")]);
    expect(held.get(contractKey("2026-12-18", 230, "C"))).toBe(2);
    expect(held.get(contractKey("2026-12-18", 220, "P"))).toBe(-1);
    expect(held.get(contractKey("2027-01-15", 230, "C"))).toBe(-1);
    expect(held.has(contractKey("2026-12-18", 240, "C"))).toBe(false);
    expect(held.size).toBe(3);
  });
});

describe("withoutContract", () => {
  it("removes every leg of that contract and keeps the rest (other contracts, stock)", () => {
    const legs: Leg[] = [opt("C", 230, -1), opt("C", 230, -1), opt("P", 230, 1), { kind: "stock", qty: 100 }, opt("C", 230, 1, "2027-01-15")];
    expect(withoutContract(legs, contractKey("2026-12-18", 230, "C"))).toEqual([legs[2], legs[3], legs[4]]);
  });
});

describe("handing legs over (Open in calculator)", () => {
  const idea = [opt("P", 220, -1), opt("P", 215, 1), { kind: "stock", qty: -100 } as Leg];

  it("replaces the legs and keeps the previous ones for Undo; nothing to undo when there were none", () => {
    const before = [opt("C", 230, 1)];
    expect(handOverLegs({ legs: before, replaced: null }, idea)).toEqual({ legs: idea, replaced: before });
    expect(handOverLegs({ legs: [], replaced: null }, idea)).toEqual({ legs: idea, replaced: null });
  });

  it("links a row with structured legs to its symbol's calculator; rows without legs are not links", () => {
    expect(openInCalculator("BRK.B", idea)).toEqual({ to: "/s/BRK.B/calculator", state: { legs: idea }, title: "Open in calculator" });
    expect(openInCalculator("AAPL", [])).toBeNull();
    expect(openInCalculator("AAPL", undefined)).toBeNull();
    expect(openInCalculator(null, idea)).toBeNull();
    expect(calculatorLink("A B", idea).to).toBe("/s/A%20B/calculator");
  });
});
