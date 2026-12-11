import { describe, expect, it } from "vitest";
import { clipBand, PANEL_GAP, PANEL_WIDTH, sideLayout, spreadLabels } from "./priceSide";

describe("price chart side panels", () => {
  it("takes no room without panels", () => {
    expect(sideLayout([])).toEqual({ reserve: 0, at: {} });
  });

  it("places each shown panel right of the plot, the volume profile first", () => {
    const g = PANEL_GAP, wp = PANEL_WIDTH.profile, wg = PANEL_WIDTH.gex;
    expect(sideLayout(["profile"])).toEqual({ reserve: g + wp, at: { profile: { offset: g, width: wp } } });
    expect(sideLayout(["gex"])).toEqual({ reserve: g + wg, at: { gex: { offset: g, width: wg } } });
    expect(sideLayout(["gex", "profile"])).toEqual({
      reserve: 2 * g + wp + wg,
      at: { profile: { offset: g, width: wp }, gex: { offset: 2 * g + wp, width: wg } },
    });
  });

  it("clips a row to the plot's height and hides one outside it", () => {
    const plot = { y: 30, height: 200 };
    expect(clipBand(50, 60, plot)).toEqual([50, 60]);
    expect(clipBand(60, 50, plot)).toEqual([50, 60]);       // either order (prices grow upwards)
    expect(clipBand(20, 40, plot)).toEqual([30, 40]);       // straddles the top
    expect(clipBand(220, 260, plot)).toEqual([220, 230]);   // straddles the bottom
    expect(clipBand(0, 30, plot)).toBeNull();               // above the plot
    expect(clipBand(231, 300, plot)).toBeNull();            // below it
  });
});

describe("spreadLabels", () => {
  it("keeps labels at their lines when far apart, pushes close ones apart and keeps them inside", () => {
    expect(spreadLabels([50, 200], 0, 300, 14)).toEqual([50, 200]);
    expect(spreadLabels([100, 105, 108], 0, 300, 14)).toEqual([100, 114, 128]);
    expect(spreadLabels([295, 298], 0, 300, 14)).toEqual([286, 300]);          // pushed back up from the bottom
    expect(spreadLabels([120, 100], 0, 300, 14)).toEqual([120, 100]);          // order of the input is kept
    expect(spreadLabels([-20], 0, 300, 14)).toEqual([0]);
  });
});
