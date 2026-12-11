// Candlestick + volume (two stacked grids sharing one category axis), SMA overlays, event markers. One category per
// bar, so nights and weekends take no room on intraday charts; marked gaps (empty categories, shaded and labelled)
// show holes that should not be collapsed; sessions outside regular hours are lightly shaded. Optionally, in panels right of the price plot on its price axis (shared
// scale and zoom): the volume profile (volume at price) with its POC and value area lines, and the gamma exposure by
// strike; and the gamma levels (call / put walls, flip) across the plot.
import { useCallback, useEffect, useMemo, useRef } from "react";
import type { Bar } from "../../api/types";
import { chartWindow, type ChartWindow, zoomIndices } from "../../lib/chartWindow";
import { fmt } from "../../lib/format";
import { flipZoneText, type GammaLevel, levelTag, levelText } from "../../lib/dealer";
import type { GexPanel } from "../../lib/gex";
import { sideLayout, type SidePanel } from "../../lib/priceSide";
import { levelLabels, type ProfileOverlay } from "../../lib/volumeProfile";
import { useMoney } from "../Money";
import { EChart, type Palette, usePalette } from "./EChart";
import { axisStyle, legendStyle, tooltipStyle } from "./common";
import { type ColumnLabel, gammaLevelsSeries, gexPanelSeries, labelColumnSeries, lastClose, LEVEL_COLORS, profilePanelSeries } from "./priceSide";

export interface ChartMarker { date: string; kind: "E" | "D"; label: string }

export const SMA_LENGTHS = [20, 50, 200] as const;
export type SmaLength = (typeof SMA_LENGTHS)[number];
const SMA_KEY = { 20: "sma20", 50: "sma50", 200: "sma200" } as const;

export interface CandleBar { open: number; high: number; low: number; close: number; volume: number | null }

/** What the chart draws: per category an axis label, a tooltip title and OHLCV (null: an empty slot of a marked gap);
 * SMA lines; markers by category index; gaps. */
export interface CandleSeries {
  labels: string[];
  /** Each category's time (a bar's start; a date for daily bars): what a window of the chart is told in. */
  times: string[];
  titles: string[];
  bars: (CandleBar | null)[];
  smas: { label: string; length: SmaLength; values: (number | null)[] }[];
  markers: { index: number; kind: "E" | "D"; label: string }[];
  /** More price lines over the candles (e.g. the session VWAP), dashed. */
  lines?: { label: string; values: (number | null)[] }[];
  /** Categories `from`..`to` (inclusive) are a hole without bars: shaded, with `label` on the chart. */
  gaps?: { from: number; to: number; label: string }[];
  /** Categories `from`..`to` (inclusive) are bars of a session outside regular hours: lightly shaded, with `label`
   * on the chart when the band is wide enough to hold it. */
  sessions?: { from: number; to: number; label: string }[];
}

/** A session band shows its label when at least this wide on screen (px; narrower ones: the bars' tooltips name it). */
const SESSION_LABEL_PX = 90;

interface Plot { x: number; y: number; width: number; height: number }
interface ShadeApi { value: (dim: number) => number; coord: (v: [number, number]) => [number, number]; size: (v: [number, number]) => number[] }
interface Shade { from: number; to: number; label: string; opacity: number; vertical: boolean }

/** The shaded categories (marked gaps, sessions outside regular hours): one custom series drawing each band as one
 * rect over whole categories, full plot height behind the candles, with its label (a gap's vertical, a session's
 * along the top when wide enough). Its y dimension is empty, so it never widens the price axis. */
function shadeSeries(shades: Shade[], p: Palette) {
  return {
    name: "Shade", type: "custom", silent: true, z: 0, clip: true, tooltip: { show: false },
    encode: { x: [0, 2], y: 1 }, data: shades.map((b, i) => [b.from, null, b.to, i]),
    renderItem: (params: { coordSys: Plot }, api: ShadeApi) => {
      const b = shades[api.value(3)];
      const w = api.size([1, 0])[0];
      const x0 = api.coord([b.from, 0])[0] - w / 2;
      const width = (b.to - b.from + 1) * w;
      const { y, height } = params.coordSys;
      const text = { fill: p.fg2, fontSize: 10, text: b.label };
      const label = b.vertical
        ? { type: "text", x: x0 + width / 2, y: y + height / 2, rotation: Math.PI / 2, style: { ...text, align: "center", verticalAlign: "middle" } }
        : width >= SESSION_LABEL_PX ? { type: "text", x: x0 + width / 2, y: y + 5, style: { ...text, align: "center", verticalAlign: "top" } } : null;
      return { type: "group", children: [{ type: "rect", shape: { x: x0, y, width, height }, style: { fill: p.muted, opacity: b.opacity } }, ...(label ? [label] : [])] };
    },
  };
}

/** The engine's full-history SMA of each bar (null before enough history). */
export function smaSeries(bars: Bar[], n: SmaLength): (number | null)[] {
  return bars.map((b) => b[SMA_KEY[n]] ?? null);
}

/** SMA lengths with at least one value in these bars (only those get a line and a legend entry). */
export function smasWithData(bars: Bar[], smas: readonly SmaLength[]): SmaLength[] {
  return smas.filter((n) => bars.some((b) => b[SMA_KEY[n]] != null));
}

/** Daily bars as a chart series: date labels, the engine's SMAs, markers on the first bar on/after their date. */
export function dailySeries(bars: Bar[], smas: readonly SmaLength[], markers: ChartMarker[]): CandleSeries {
  const dates = bars.map((b) => b.date);
  const index = new Map(dates.map((d, i) => [d, i]));
  return {
    labels: dates, titles: dates, times: dates, bars,
    smas: smasWithData(bars, smas).map((n) => ({ label: `SMA ${n}`, length: n, values: smaSeries(bars, n) })),
    markers: markers.flatMap((m) => {
      const i = index.get(m.date) ?? dates.findIndex((d) => d >= m.date);
      return i < 0 ? [] : [{ index: i, kind: m.kind, label: m.label }];
    }),
  };
}

/** How long the zoom rests before the window in view is reported (dragging the slider reports once, at its end). */
const WINDOW_SETTLE_MS = 200;

interface CandlesProps {
  series: CandleSeries;
  height?: number;
  /** The series updates in place (live candle): the user's zoom is kept across updates. */
  live?: boolean;
  /** The volume profile panel (null: none). */
  profile?: ProfileOverlay | null;
  /** The gamma exposure by strike panel (null: none). */
  gex?: GexPanel | null;
  /** Gamma levels drawn across the plot. */
  levels?: GammaLevel[];
  /** The gamma flips' transition zone shaded across the plot (null: none). */
  flipBand?: [number, number] | null;
  /** The window in view (null: the whole range), once the zoom settles. */
  onWindow?: (w: ChartWindow | null) => void;
}

/** What is drawn with the candles beside the bars (the page passes it through unchanged). */
export type PriceOverlays = Pick<CandlesProps, "profile" | "gex" | "levels" | "flipBand" | "onWindow">;

export function CandlesVolume({ series, height = 460, live = false, profile = null, gex = null, levels = [], flipBand = null, onWindow }: CandlesProps) {
  const p = usePalette();
  const money = useMoney();
  const settle = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(settle.current), []);
  const windowRef = useRef(onWindow);
  windowRef.current = onWindow;
  const times = series.times;
  const onZoom = useCallback(({ start, end }: { start: number; end: number }) => {
    clearTimeout(settle.current);
    settle.current = setTimeout(() => windowRef.current?.(chartWindow(times, ...zoomIndices(times.length, start, end))), WINDOW_SETTLE_MS);
  }, [times]);
  const option = useMemo(() => {
    const { labels, titles, bars, smas } = series;
    const lines = series.lines ?? [];
    const legend = [...smas.map((s) => s.label), ...lines.map((l) => l.label)];
    const smaColor = (n: SmaLength) => [p.series[3], p.series[4], p.series[6]][SMA_LENGTHS.indexOf(n)];
    const gaps = series.gaps ?? [];
    const shades: Shade[] = [
      ...gaps.map((g) => ({ ...g, opacity: 0.16, vertical: true })),
      ...(series.sessions ?? []).map((b) => ({ ...b, opacity: 0.08, vertical: false })),
    ];
    const markPoints = series.markers.flatMap((m) => {
      const b = bars[m.index];
      if (!b) return [];
      return {
        coord: [labels[m.index], m.kind === "E" ? b.high : b.low], value: m.kind, name: m.label,
        symbol: "pin", symbolSize: 26, symbolOffset: [0, m.kind === "E" ? -6 : 6], symbolRotate: m.kind === "E" ? 0 : 180,
        itemStyle: { color: m.kind === "E" ? p.series[6] : p.series[2] },
        label: { color: "#fff", fontSize: 10, fontWeight: 600, formatter: m.kind, offset: [0, m.kind === "E" ? 0 : 3] },
      };
    });
    // the level labels (volume profile POC / VAH / VAL, gamma walls and flip) in their own column beside the candles
    const levelColor = LEVEL_COLORS(p);
    const columnLabels: ColumnLabel[] = [
      ...(profile ? (() => { const t = levelLabels(profile); return [
        { price: profile.poc, text: t.poc, color: p.accent }, { price: profile.vah, text: t.vah, color: p.fg2 }, { price: profile.val, text: t.val, color: p.fg2 },
      ]; })() : []),
      ...levels.map((l) => ({ price: l.price, text: levelTag(l), color: levelColor[l.kind], edge: true })),
    ];
    const side = sideLayout([...(columnLabels.length ? ["labels" as SidePanel] : []), ...(profile ? ["profile" as SidePanel] : []), ...(gex ? ["gex" as SidePanel] : [])]);
    const right = 16 + side.reserve;
    return {
      animation: false,
      legend: legend.length ? { ...legendStyle(p), data: legend } : undefined,
      tooltip: {
        trigger: "axis", ...tooltipStyle(p), axisPointer: { type: "cross", lineStyle: { color: p.muted } },
        formatter: (items: { dataIndex: number }[]) => {
          const i = items[0]?.dataIndex ?? -1;
          const b = bars[i];
          if (!b) return titles[i] ?? "";
          const prev = bars[i - 1];
          const chg = prev ? b.close / prev.close - 1 : null;
          return `<b>${titles[i]}</b><br/>O ${fmt(b.open, "num2")} H ${fmt(b.high, "num2")}<br/>L ${fmt(b.low, "num2")} C ${fmt(b.close, "num2")}<br/>Chg ${fmt(chg, "pct_signed")} · Vol ${fmt(b.volume, "int")}`;
        },
      },
      axisPointer: { link: [{ xAxisIndex: [0, 1] }] },
      grid: [
        { left: 8, right, top: 30, height: "62%", containLabel: true },
        { left: 8, right, top: "76%", bottom: 34, containLabel: true },
      ],
      xAxis: [
        { type: "category", data: labels, ...axisStyle(p), axisLabel: { show: false }, splitLine: { show: false }, boundaryGap: true },
        { type: "category", data: labels, gridIndex: 1, ...axisStyle(p), splitLine: { show: false }, boundaryGap: true },
        // the side panels' (priceSide.PANEL_X_AXIS): placed by pixels, outside the bars' zoom
        // (also carries the gamma levels' edge tags, which must not follow the bars' zoom either)
        ...(side.reserve || levels.length ? [{ type: "value", gridIndex: 0, min: 0, max: 1, show: false, axisPointer: { show: false } }] : []),
      ],
      yAxis: [
        { type: "value", scale: true, ...axisStyle(p, "money") },
        { type: "value", gridIndex: 1, ...axisStyle(p, "int"), splitNumber: 2 },
      ],
      dataZoom: [
        // weakFilter: a shaded band partly in view stays (its first and last category are its x dimensions)
        { type: "inside", xAxisIndex: [0, 1], filterMode: "weakFilter" },
        { type: "slider", xAxisIndex: [0, 1], filterMode: "weakFilter", height: 16, bottom: 6, borderColor: p.axis, textStyle: { color: p.muted } },
      ],
      series: [
        {
          name: "Price", type: "candlestick", data: bars.map((b) => (b ? [b.open, b.close, b.low, b.high] : "-")),
          itemStyle: { color: p.up, color0: p.down, borderColor: p.up, borderColor0: p.down },
          markPoint: { data: markPoints, tooltip: { ...tooltipStyle(p), formatter: (it: { name: string }) => it.name } },
        },
        ...smas.map((s) => ({
          name: s.label, type: "line", data: s.values, showSymbol: false, connectNulls: false,
          lineStyle: { width: 1.5, color: smaColor(s.length) }, itemStyle: { color: smaColor(s.length) },
        })),
        ...lines.map((l) => ({
          name: l.label, type: "line", data: l.values, showSymbol: false, connectNulls: false,
          lineStyle: { width: 1.5, type: "dashed", color: p.series[1] }, itemStyle: { color: p.series[1] },
        })),
        {
          name: "Volume", type: "bar", xAxisIndex: 1, yAxisIndex: 1,
          data: bars.map((b, i) => {
            const prev = bars[i - 1];
            return b ? { value: b.volume, itemStyle: { color: prev && b.close < prev.close ? p.down : p.up, opacity: 0.6 } } : "-";
          }),
        },
        ...(shades.length ? [shadeSeries(shades, p)] : []),
        ...(levels.length || flipBand ? [gammaLevelsSeries(levels, flipBand, p)] : []),
        ...(columnLabels.length && side.at.labels ? [labelColumnSeries(columnLabels, side.at.labels, lastClose(bars), p)] : []),
        ...(profile && side.at.profile ? [profilePanelSeries(profile, side.at.profile, p)] : []),
        ...(gex && side.at.gex ? [gexPanelSeries(gex, side.at.gex, p, money)] : []),
      ],
    };
  }, [p, money, series, profile, gex, levels, flipBand]);
  const shown = series.bars.flatMap((b, i) => (b ? [i] : []));
  const n = shown.length;
  const li = shown[n - 1];
  const last = li === undefined ? null : series.bars[li];
  return (
    <>
      <EChart option={option} height={height} keepZoom={live} ariaLabel="Price candlestick chart with volume" onZoom={onWindow ? onZoom : undefined} />
      {last && (
        <p className="sr-only chart-summary" data-bars={n} data-gaps={series.gaps?.length ?? 0} data-sessions={(series.sessions ?? []).map((b) => b.label).join(",")}>
          {n} bars; last bar {series.titles[li]}: open {fmt(last.open, "num2")}, high {fmt(last.high, "num2")}, low {fmt(last.low, "num2")},
          close {fmt(last.close, "num2")}, volume {fmt(last.volume, "int")}
        </p>
      )}
      {profile && (
        <p className="sr-only profile-summary" data-bins={profile.bins.length}>
          Volume profile: {Object.values(levelLabels(profile)).join(", ")}
        </p>
      )}
      {gex && <p className="sr-only gex-summary" data-strikes={gex.strikes.length}>Gamma exposure by strike: {gex.strikes.length} strikes</p>}
      {levels.length > 0 && <p className="sr-only gamma-summary">Gamma levels: {levels.map(levelText).join(", ")}{flipBand ? `; ${flipZoneText(flipBand)}` : ""}</p>}
    </>
  );
}
