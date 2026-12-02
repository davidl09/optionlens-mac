// Per-ticker view state: one memory per symbol, values per tab control, a tab's query string restored when the tab is
// opened without one.
import { describe, expect, it } from "vitest";
import { controlKey, initialValue, rememberedSearch, rememberSearch, searchToRestore, ViewMemory } from "./tabState";

describe("ViewMemory", () => {
  it("keeps each tab's controls apart", () => {
    const m = new ViewMemory();
    m.set(controlKey("chain", "side"), "puts");
    m.set(controlKey("ideas", "family"), "vertical");
    expect(m.get(controlKey("chain", "side"))).toBe("puts");
    expect(m.has(controlKey("ideas", "side"))).toBe(false);
    expect(m.get(controlKey("ideas", "family"))).toBe("vertical");
  });

  it("a control starts at its remembered value, else at its default (a value or a lazy initialiser)", () => {
    const m = new ViewMemory();
    const key = controlKey("chart", "smas");
    expect(initialValue(m, key, [50, 200])).toEqual([50, 200]);
    m.set(key, [20]);
    expect(initialValue(m, key, [50, 200])).toEqual([20]);
    m.set(controlKey("chain", "greeks"), false);                       // a remembered false is a value, not "unset"
    expect(initialValue(m, controlKey("chain", "greeks"), true)).toBe(false);
    expect(initialValue(m, controlKey("ideas", "table.edge"), () => ({ sort: null }))).toEqual({ sort: null });
    expect(initialValue(null, key, "local")).toBe("local");            // outside a symbol: plain local state
    expect(initialValue(m, null, "unnamed")).toBe("unnamed");
  });
});

describe("a tab's query string", () => {
  it("is restored when the tab opens without one, and only then", () => {
    const m = new ViewMemory();
    expect(searchToRestore(m, "gex", "")).toBeNull();                  // nothing remembered: the defaults
    rememberSearch(m, "gex", "?expiries=near&range=5&walls=all");
    expect(searchToRestore(m, "gex", "")).toBe("?expiries=near&range=5&walls=all");
    expect(searchToRestore(m, "gex", "?")).toBe("?expiries=near&range=5&walls=all");
    expect(searchToRestore(m, "gex", "?range=10")).toBeNull();         // a link with its own query wins
    expect(searchToRestore(m, "chart", "")).toBeNull();                // per tab
  });

  it("forgets a query the user cleared (controls back at their defaults)", () => {
    const m = new ViewMemory();
    rememberSearch(m, "chart", "?range=5d&interval=5m");
    rememberSearch(m, "chart", "");
    expect(searchToRestore(m, "chart", "")).toBeNull();
  });

  it("is read by other tabs of the symbol (the chart reads the Gamma exposure tab's settings)", () => {
    const m = new ViewMemory();
    expect(rememberedSearch(m, "gex")).toBe("");
    expect(rememberedSearch(null, "gex")).toBe("");
    rememberSearch(m, "gex", "?range=25");
    expect(rememberedSearch(m, "gex")).toBe("?range=25");
  });
});
