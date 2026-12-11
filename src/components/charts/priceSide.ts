// The price chart's side panels and level lines (ECharts series). Each panel is a custom series on the price grid with
// its own hidden 0..1 x axis (so the bars' zoom never filters it) and an empty y dimension (so it never widens the
// price axis); it draws right of the plot (not clipped to it: lib/priceSide.ts places it), rows clipped to the plot's
// height, so it shares the price axis exactly: same scale, same zoom and rescaling. Hovering a row shows its tooltip.
// Level lines are mark lines on the price axis (hidden by ECharts when outside its range).
import { flipZoneText, type GammaLevel, levelText } from "../../lib/dealer";
import type { GexPanel } from "../../lib/gex";
import { gexMaxInView, gexSegments, gexStrikeTip } from "../../lib/gex";
import type { MoneyStyle } from "../../lib/format";
import { clipBand, type PanelBox } from "../../lib/priceSide";
import { binSegments, binText, levelLabels, type ProfileOverlay } from "../../lib/volumeProfile";
import type { Palette } from "./EChart";

/** The hidden x axis the panels are placed on (index 2: after the candles' and the volume bars'). */
export const PANEL_X_AXIS = 2;

interface Plot { x: number; y: number; width: number; height: number }
interface RenderParams { coordSys: Plot }
interface RenderApi { value: (dim: number) => number; coord: (v: [number, number]) => [number, number] }
type Child = Record<string, unknown>;

const FRAME = -1;   // the data item of a panel's title (and centre line): drawn whatever the axis' range

/** A level on the price axis, labelled inside the plot at its right edge, or its left edge (`left`: the gamma levels,
 * so their labels never cover the newest candles). */
function levelLine(y: number, name: string, color: string, type: "solid" | "dashed" | number[], p: Palette, below = false, left = false) {
  const side = left ? "Start" : "End";
  return {
    yAxis: y, name, lineStyle: { color, type, width: type === "dashed" ? 1 : 1.5 },
    label: { formatter: "{b}", position: `inside${side}${below ? "Bottom" : "Top"}`, color, fontSize: 10, fontWeight: 600, backgroundColor: p.panel, padding: [1, 3], borderRadius: 2 },
  };
}

/** A panel's custom series: `row(i, …)` draws item i (null: nothing in view), `frame` its title and guides. */
function panelSeries(name: string, count: number, box: PanelBox, title: string, p: Palette, tip: (i: number) => string,
  row: (i: number, left: number, plot: Plot, api: RenderApi) => Child[] | null, guides: (left: number, plot: Plot) => Child[] = () => []) {
  return {
    name, type: "custom", xAxisIndex: PANEL_X_AXIS, yAxisIndex: 0, z: 3, clip: false,
    encode: { x: 0, y: 1 }, data: [...Array.from({ length: count }, (_, i) => [0, null, i]), [0, null, FRAME]],
    tooltip: { trigger: "item", formatter: (it: { dataIndex: number }) => (it.dataIndex < count ? tip(it.dataIndex) : "") },
    renderItem: (params: RenderParams, api: RenderApi) => {
      const plot = params.coordSys;
      const left = plot.x + plot.width + box.offset;
      const i = api.value(2);
      if (i === FRAME) {
        return { type: "group", silent: true, children: [
          { type: "text", x: left + box.width / 2, y: plot.y - 3, style: { text: title, fill: p.muted, fontSize: 10, align: "center", verticalAlign: "bottom" } },
          ...guides(left, plot),
        ] };
      }
      const children = row(i, left, plot, api);
      return children ? { type: "group", children } : null;
    },
  };
}

const hit = (left: number, width: number, [y0, y1]: [number, number]): Child =>
  ({ type: "rect", shape: { x: left, y: y0, width, height: y1 - y0 }, style: { fill: "rgba(0,0,0,0)" } });

const bar = ([x0, x1]: [number, number], [y0, y1]: [number, number], fill: string, opacity: number): Child =>
  ({ type: "rect", silent: true, shape: { x: x0, y: y0, width: x1 - x0, height: y1 - y0 }, style: { fill, opacity } });

/** The volume profile: two-tone bars (up / down volume) filling the panel from the left, the value area stronger, with
 * its POC and value area levels across the plot. */
export function profilePanelSeries(o: ProfileOverlay, box: PanelBox, p: Palette) {
  const labels = levelLabels(o);
  return {
    ...panelSeries("Volume profile", o.bins.length, box, "Volume at price", p,
      (i) => `<div class="vp-tip"><b>Volume at price</b><br/>${binText(o, o.bins[i])}</div>`,
      (i, left, plot, api) => {
        const b = o.bins[i];
        const row = clipBand(api.coord([0, b.high])[1], api.coord([0, b.low])[1], plot);
        if (!row) return null;
        const h = row[1] - row[0];
        const fillRow: [number, number] = h > 3 ? [row[0], row[1] - 1] : row;   // a hairline between bins
        const seg = binSegments(b, left, box.width);
        const opacity = b.inValueArea ? 0.75 : 0.35;
        return [hit(left, box.width, row), bar(seg.up, fillRow, p.up, opacity), bar(seg.down, fillRow, p.down, opacity)];
      }),
    markLine: {
      silent: true, symbol: "none", animation: false,
      data: [levelLine(o.poc, labels.poc, p.accent, "solid", p), levelLine(o.vah, labels.vah, p.fg2, "dashed", p), levelLine(o.val, labels.val, p.fg2, "dashed", p)],
    },
  };
}

/** Gamma exposure by strike: call GEX right of the panel's centre line, put GEX left of it (the Gamma exposure tab's
 * colours), one row per strike; the longest bar is the largest GEX in view. */
export function gexPanelSeries(g: GexPanel, box: PanelBox, p: Palette, money: MoneyStyle) {
  const center = (left: number) => left + box.width / 2;
  return panelSeries("Gamma exposure", g.strikes.length, box, "← Puts · GEX · Calls →", p,
    (i) => gexStrikeTip(g.strikes[i], money),
    (i, left, plot, api) => {
      const s = g.strikes[i];
      const y = api.coord([0, s.strike])[1];
      const rowPx = Math.abs(api.coord([0, s.strike + g.step / 2])[1] - y);   // half a row
      const row = clipBand(y - rowPx, y + rowPx, plot);
      if (!row) return null;
      const t = Math.min(10, Math.max(1, rowPx * 1.4)) / 2;                     // bar half-thickness: 70% of the row
      const barRow = clipBand(y - t, y + t, plot);
      const priceAt = (py: number) => {   // the axis is linear: two known points give any pixel's price
        const y0 = api.coord([0, 0])[1], y1 = api.coord([0, 1])[1];
        return (py - y0) / (y1 - y0);
      };
      const max = gexMaxInView(g, priceAt(plot.y + plot.height), priceAt(plot.y));
      const seg = gexSegments(s, center(left), box.width / 2 - 2, max);
      return [hit(left, box.width, row), ...(barRow ? [bar(seg.call, barRow, p.series[0], 0.85), bar(seg.put, barRow, p.series[1], 0.85)] : [])];
    },
    (left, plot) => [{ type: "line", shape: { x1: center(left), y1: plot.y, x2: center(left), y2: plot.y + plot.height }, style: { stroke: p.axis, lineWidth: 1 } }]);
}

const DASH_DOT = [8, 3, 2, 3];

const LEVEL_COLORS = (p: Palette) => ({ call: p.series[0], put: p.series[1], flip: p.series[6] });

/** The newest close of the loaded bars (null without any). */
export function lastClose(bars: ({ close: number } | null | undefined)[]): number | null {
  for (let i = bars.length - 1; i >= 0; i--) { const b = bars[i]; if (b) return b.close; }
  return null;
}

/** The call wall, put wall and gamma flip across the plot, labelled at its left edge (below the line), away from the
 * newest candles with each wall's status and zone; the flips' transition zone (`band`) shaded
 * between its lowest and highest flip. */
export function gammaLevelsSeries(levels: GammaLevel[], band: [number, number] | null, p: Palette) {
  const color = LEVEL_COLORS(p);
  return {
    name: "Gamma levels", type: "line", data: [], silent: true, z: 5,   // labels above the candles
    markLine: { silent: true, symbol: "none", animation: false, data: levels.map((l) => levelLine(l.price, levelText(l), color[l.kind], DASH_DOT, p, true, true)) },
    ...(band ? { markArea: { silent: true, animation: false, data: [[
      { yAxis: band[0], name: flipZoneText(band), itemStyle: { color: color.flip, opacity: 0.1 },
        label: { show: false } },   // captioned by gammaEdgeTagsSeries (drawn above the candles)
      { yAxis: band[1] },
    ]] } } : {}),
  };
}


/** A level outside the visible price range as a tag pinned to the plot's top or bottom edge ("▲ Call wall 730 · +1.0%"),
 * so the levels stay readable without the price axis widening to reach them (their lines are hidden there). Tags on the
 * same edge stack; drawn at the plot's left, away from the newest candles. */
export function gammaEdgeTagsSeries(levels: GammaLevel[], spot: number | null, p: Palette, band: [number, number] | null = null) {
  const color = LEVEL_COLORS(p);
  const ROW = 15;
  return {
    name: "Gamma levels (off-screen)", type: "custom", xAxisIndex: PANEL_X_AXIS, yAxisIndex: 0, z: 4, clip: false, silent: true,
    encode: { x: 0, y: 1 }, data: [[0, null, FRAME]],
    renderItem: (params: RenderParams, api: RenderApi) => {
      const plot = params.coordSys;
      const placed = edgeTags(levels, (price) => api.coord([0, price])[1], plot.y, plot.y + plot.height, spot);
      const children = placed.map((t) => {
        const y = t.edge === "top" ? plot.y + 3 + t.slot * ROW : plot.y + plot.height - 3 - t.slot * ROW;
        return { type: "text", x: plot.x + 4, y, style: {
          text: t.text, fill: color[t.kind], fontSize: 10, fontWeight: 600, align: "left",
          verticalAlign: t.edge === "top" ? "top" : "bottom", backgroundColor: p.panel, padding: [1, 3], borderRadius: 2,
        } };
      });
      if (band) {   // the flip zone's caption: at the left, just inside the zone's lower edge (when that is in view)
        const y = Math.min(api.coord([0, band[0]])[1], plot.y + plot.height) - 3;
        if (y > plot.y + 14) children.push({ type: "text", x: plot.x + 4, y, style: {
          text: flipZoneText(band) ?? "", fill: color.flip, fontSize: 10, fontWeight: 600, align: "left", verticalAlign: "bottom",
          backgroundColor: p.panel, padding: [1, 3], borderRadius: 2,
        } });
      }
      return { type: "group", children };
    },
  };
}

/** Which levels sit above (top edge) or below (bottom edge) the visible range, with their text and stacking slot (the
 * nearest one closest to the edge). `yOf` maps a price to a pixel; pixels grow downwards. */
export function edgeTags(levels: GammaLevel[], yOf: (price: number) => number, top: number, bottom: number, spot: number | null) {
  const pct = (price: number) => (spot ? ` · ${price >= spot ? "+" : ""}${((price / spot - 1) * 100).toFixed(1)}%` : "");
  const above = levels.filter((l) => yOf(l.price) < top).sort((a, b) => a.price - b.price);
  const below = levels.filter((l) => yOf(l.price) > bottom).sort((a, b) => b.price - a.price);
  return [
    ...above.map((l, slot) => ({ kind: l.kind, edge: "top" as const, slot, text: `▲ ${l.label}${pct(l.price)}` })),
    ...below.map((l, slot) => ({ kind: l.kind, edge: "bottom" as const, slot, text: `▼ ${l.label}${pct(l.price)}` })),
  ];
}
