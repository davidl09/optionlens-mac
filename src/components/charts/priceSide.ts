// The price chart's side panels and level lines (ECharts series). Each panel is a custom series on the price grid with
// its own hidden 0..1 x axis (so the bars' zoom never filters it) and an empty y dimension (so it never widens the
// price axis); it draws right of the plot (not clipped to it: lib/priceSide.ts places it), rows clipped to the plot's
// height, so it shares the price axis exactly: same scale, same zoom and rescaling. Hovering a row shows its tooltip.
// Level lines are mark lines on the price axis (hidden by ECharts when outside its range).
import { flipZoneText, type GammaLevel, levelText } from "../../lib/dealer";
import type { GexPanel } from "../../lib/gex";
import { gexMaxInView, gexSegments, gexStrikeTip } from "../../lib/gex";
import type { MoneyStyle } from "../../lib/format";
import { clipBand, type PanelBox, spreadLabels } from "../../lib/priceSide";
import { binSegments, binText, levelLabels, type ProfileOverlay } from "../../lib/volumeProfile";
import type { Palette } from "./EChart";

/** The hidden x axis the panels are placed on (index 2: after the candles' and the volume bars'). */
export const PANEL_X_AXIS = 2;

interface Plot { x: number; y: number; width: number; height: number }
interface RenderParams { coordSys: Plot }
interface RenderApi { value: (dim: number) => number; coord: (v: [number, number]) => [number, number] }
type Child = Record<string, unknown>;

const FRAME = -1;   // the data item of a panel's title (and centre line): drawn whatever the axis' range

/** A level on the price axis: the line only — its label is drawn in the label column right of the plot
 * (labelColumnSeries), so labels never cover the newest candles. */
function levelLine(y: number, name: string, color: string, type: "solid" | "dashed" | number[]) {
  return { yAxis: y, name, lineStyle: { color, type, width: type === "dashed" ? 1 : 1.5 }, label: { show: false } };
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
      data: [levelLine(o.poc, labels.poc, p.accent, "solid"), levelLine(o.vah, labels.vah, p.fg2, "dashed"), levelLine(o.val, labels.val, p.fg2, "dashed")],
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

export const LEVEL_COLORS = (p: Palette) => ({ call: p.series[0], put: p.series[1], flip: p.series[6] });

/** The newest close of the loaded bars (null without any). */
export function lastClose(bars: ({ close: number } | null | undefined)[]): number | null {
  for (let i = bars.length - 1; i >= 0; i--) { const b = bars[i]; if (b) return b.close; }
  return null;
}

/** The call wall, put wall and gamma flip across the plot, labelled at its right edge (below the line: the volume
 * profile's labels sit above theirs) with each wall's status and zone; the flips' transition zone (`band`) shaded
 * between its lowest and highest flip. */
export function gammaLevelsSeries(levels: GammaLevel[], band: [number, number] | null, p: Palette) {
  const color = LEVEL_COLORS(p);
  return {
    name: "Gamma levels", type: "line", data: [], silent: true,
    markLine: { silent: true, symbol: "none", animation: false, data: levels.map((l) => levelLine(l.price, levelText(l), color[l.kind], DASH_DOT)) },
    ...(band ? { markArea: { silent: true, animation: false, data: [[
      { yAxis: band[0], name: flipZoneText(band), itemStyle: { color: color.flip, opacity: 0.1 },
        label: { show: false } },   // stated in the note under the chart: a caption here would cover candles
      { yAxis: band[1] },
    ]] } } : {}),
  };
}


/** A labelled level for the label column. */
export interface ColumnLabel { price: number; text: string; color: string; edge?: boolean }

/** The level labels (POC / VAH / VAL, walls, flip) in their own column right of the plot (lib/priceSide "labels"):
 * each at its line's height, spread so none overlap; a level outside the visible price range (`edge`) as a tag at
 * the column's top or bottom ("▲ Call wall 730 · +1.0%"), so the price axis keeps fitting the candles. */
export function labelColumnSeries(labels: ColumnLabel[], box: PanelBox, spot: number | null, p: Palette) {
  const ROW = 14;
  return {
    name: "Level labels", type: "custom", xAxisIndex: PANEL_X_AXIS, yAxisIndex: 0, z: 4, clip: false, silent: true,
    encode: { x: 0, y: 1 }, data: [[0, null, FRAME]],
    renderItem: (params: RenderParams, api: RenderApi) => {
      const plot = params.coordSys;
      const x = plot.x + plot.width + box.offset;
      const top = plot.y + 6, bottom = plot.y + plot.height - 6;
      const yOf = (price: number) => api.coord([0, price])[1];
      const inside = labels.filter((l) => { const y = yOf(l.price); return y >= plot.y && y <= plot.y + plot.height; });
      const outside = labels.filter((l) => l.edge && !inside.includes(l));
      const tags = edgeTags(outside.map((l) => ({ kind: "call" as const, price: l.price, label: l.text, note: null })), yOf, plot.y, plot.y + plot.height, spot);
      const tagColor = (t: { text: string }) => outside.find((l) => t.text.includes(l.text))?.color ?? p.fg2;
      const nTop = tags.filter((t) => t.edge === "top").length, nBottom = tags.length - nTop;
      const ys = spreadLabels(inside.map((l) => yOf(l.price)), top + nTop * ROW, bottom - nBottom * ROW, ROW);
      const text = (y: number, s: string, fill: string): Child => ({ type: "text", x, y, style: {
        text: s, fill, fontSize: 10, fontWeight: 600, align: "left", verticalAlign: "middle",
        width: box.width, overflow: "truncate", backgroundColor: p.panel, padding: [1, 3], borderRadius: 2,
      } });
      return { type: "group", children: [
        ...inside.map((l, i) => text(ys[i], l.text, l.color)),
        ...tags.map((t) => text(t.edge === "top" ? top + t.slot * ROW : bottom - t.slot * ROW, t.text, tagColor(t))),
      ] };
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
