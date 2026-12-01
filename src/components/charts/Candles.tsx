// Candlestick + volume (two stacked grids sharing one category axis), SMA overlays, event markers. One category per
// bar, so nights and weekends take no room on intraday charts; marked gaps (empty categories, shaded and labelled)
// show holes that should not be collapsed. Optionally a volume profile (volume at price) anchored to the price plot's
// right edge on the price axis itself, under the candles, with its POC and value area lines.
import { useCallback, useMemo, useRef } from "react";
import type * as echarts from "echarts/core";
import type { Bar } from "../../api/types";
import { fmt } from "../../lib/format";
import { binAt, binSegments, binText, inProfileArea, levelLabels, type ProfileOverlay } from "../../lib/volumeProfile";
import { EChart, type Palette, usePalette } from "./EChart";
import { axisStyle, legendStyle, tooltipStyle } from "./common";

export interface ChartMarker { date: string; kind: "E" | "D"; label: string }

export const SMA_LENGTHS = [20, 50, 200] as const;
export type SmaLength = (typeof SMA_LENGTHS)[number];
const SMA_KEY = { 20: "sma20", 50: "sma50", 200: "sma200" } as const;

export interface CandleBar { open: number; high: number; low: number; close: number; volume: number | null }

/** What the chart draws: per category an axis label, a tooltip title and OHLCV (null: an empty slot of a marked gap);
 * SMA lines; markers by category index; gaps. */
export interface CandleSeries {
  labels: string[];
  titles: string[];
  bars: (CandleBar | null)[];
  smas: { label: string; length: SmaLength; values: (number | null)[] }[];
  markers: { index: number; kind: "E" | "D"; label: string }[];
  /** More price lines over the candles (e.g. the session VWAP), dashed. */
  lines?: { label: string; values: (number | null)[] }[];
  /** Categories `from`..`to` (inclusive) are a hole without bars: shaded, with `label` on the chart. */
  gaps?: { from: number; to: number; label: string }[];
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
    labels: dates, titles: dates, bars,
    smas: smasWithData(bars, smas).map((n) => ({ label: `SMA ${n}`, length: n, values: smaSeries(bars, n) })),
    markers: markers.flatMap((m) => {
      const i = index.get(m.date) ?? dates.findIndex((d) => d >= m.date);
      return i < 0 ? [] : [{ index: i, kind: m.kind, label: m.label }];
    }),
  };
}

type ProfileBin = ProfileOverlay["bins"][number];
interface RenderParams { coordSys: { x: number; y: number; width: number; height: number } }
interface RenderApi { value: (dim: number) => number; coord: (v: [number, number]) => [number, number] }

/** The profile on the price grid: a custom series on its own hidden 0..1 x axis (so the bars' zoom never filters it)
 * whose y dimension is empty (so it never widens the price axis), drawn from the grid's right edge under the candles
 * and clipped to the grid; levels as mark lines (hidden when outside the axis). */
function profileSeries(o: ProfileOverlay, p: Palette) {
  const labels = levelLabels(o);
  const level = (y: number, name: string, color: string, type: "solid" | "dashed") => ({
    yAxis: y, name, lineStyle: { color, type, width: type === "solid" ? 1.5 : 1 },
    label: { formatter: "{b}", position: "insideEndTop", color, fontSize: 10, fontWeight: 600, backgroundColor: p.panel, padding: [1, 3], borderRadius: 2 },
  });
  return {
    name: "Volume profile", type: "custom", xAxisIndex: 2, yAxisIndex: 0, z: 1, clip: true, silent: true,
    encode: { x: 0, y: 1 }, data: o.bins.map((_, i) => [0, null, i]),
    renderItem: (params: RenderParams, api: RenderApi) => {
      const b: ProfileBin = o.bins[api.value(2)];
      const cs = params.coordSys;
      const top = api.coord([0, b.high])[1];
      const bottom = api.coord([0, b.low])[1];
      const h = Math.max(1, bottom - top - (bottom - top > 3 ? 1 : 0));
      const seg = binSegments(b, cs.x + cs.width, cs.width);
      const opacity = b.inValueArea ? 0.45 : 0.22;
      const rect = ([x0, x1]: [number, number], fill: string) => ({ type: "rect", shape: { x: x0, y: top, width: x1 - x0, height: h }, style: { fill, opacity } });
      return { type: "group", children: [rect(seg.up, p.up), rect(seg.down, p.down)] };
    },
    markLine: {
      silent: true, symbol: "none", animation: false,
      data: [level(o.poc, labels.poc, p.accent, "solid"), level(o.vah, labels.vah, p.fg2, "dashed"), level(o.val, labels.val, p.fg2, "dashed")],
    },
  };
}

/** `live`: the series updates in place (live candle): the user's zoom is kept across updates. `profile`: the volume
 * profile drawn over the price plot (null: none). */
export function CandlesVolume({ series, height = 460, live = false, profile = null }: { series: CandleSeries; height?: number; live?: boolean; profile?: ProfileOverlay | null }) {
  const p = usePalette();
  // the profile bin under the pointer (over the profile's area only), read by the tooltip
  const hovered = useRef<ProfileBin | null>(null);
  const onPointer = useCallback((c: echarts.ECharts, at: { x: number; y: number } | null) => {
    hovered.current = null;
    if (!profile || !at || !c.containPixel({ gridIndex: 0 }, [at.x, at.y])) return;
    if (!inProfileArea(Number(c.convertFromPixel({ xAxisIndex: 2 }, at.x)))) return;
    hovered.current = binAt(profile, Number(c.convertFromPixel({ yAxisIndex: 0 }, at.y)));
  }, [profile]);
  const option = useMemo(() => {
    const { labels, titles, bars, smas } = series;
    const lines = series.lines ?? [];
    const legend = [...smas.map((s) => s.label), ...lines.map((l) => l.label)];
    const smaColor = (n: SmaLength) => [p.series[3], p.series[4], p.series[6]][SMA_LENGTHS.indexOf(n)];
    const gaps = series.gaps ?? [];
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
    return {
      animation: false,
      legend: legend.length ? { ...legendStyle(p), data: legend } : undefined,
      tooltip: {
        trigger: "axis", ...tooltipStyle(p), axisPointer: { type: "cross", lineStyle: { color: p.muted } },
        formatter: (items: { dataIndex: number }[]) => {
          const i = items[0]?.dataIndex ?? -1;
          const b = bars[i];
          const at = profile && hovered.current ? `<div class="vp-tip"><b>Volume at price</b><br/>${binText(profile, hovered.current)}</div>` : "";
          if (!b) return `${titles[i] ?? ""}${at}`;
          const prev = bars[i - 1];
          const chg = prev ? b.close / prev.close - 1 : null;
          return `<b>${titles[i]}</b><br/>O ${fmt(b.open, "num2")} H ${fmt(b.high, "num2")}<br/>L ${fmt(b.low, "num2")} C ${fmt(b.close, "num2")}<br/>Chg ${fmt(chg, "pct_signed")} · Vol ${fmt(b.volume, "int")}${at}`;
        },
      },
      axisPointer: { link: [{ xAxisIndex: [0, 1] }] },
      grid: [
        { left: 8, right: 16, top: 30, height: "62%", containLabel: true },
        { left: 8, right: 16, top: "76%", bottom: 34, containLabel: true },
      ],
      xAxis: [
        { type: "category", data: labels, ...axisStyle(p), axisLabel: { show: false }, splitLine: { show: false }, boundaryGap: true },
        { type: "category", data: labels, gridIndex: 1, ...axisStyle(p), splitLine: { show: false }, boundaryGap: true },
        ...(profile ? [{ type: "value", gridIndex: 0, min: 0, max: 1, show: false, axisPointer: { show: false } }] : []),
      ],
      yAxis: [
        { type: "value", scale: true, ...axisStyle(p, "money") },
        { type: "value", gridIndex: 1, ...axisStyle(p, "int"), splitNumber: 2 },
        ...(gaps.length ? [{ type: "value", min: 0, max: 1, show: false }] : []),   // the gaps' shading: full height
      ],
      dataZoom: [
        { type: "inside", xAxisIndex: [0, 1] },
        { type: "slider", xAxisIndex: [0, 1], height: 16, bottom: 6, borderColor: p.axis, textStyle: { color: p.muted } },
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
        ...(gaps.length ? [{
          name: "Gap", type: "bar", yAxisIndex: 2, silent: true, barCategoryGap: 0, z: 0, tooltip: { show: false },
          itemStyle: { color: p.muted, opacity: 0.16 },
          data: bars.map((_, i) => {
            const g = gaps.find((x) => x.from <= i && i <= x.to);
            if (!g) return "-";
            const mid = Math.floor((g.from + g.to) / 2);
            return i === mid ? { value: 1, label: { show: true, formatter: g.label, rotate: 90, position: "inside", color: p.fg2, fontSize: 10, opacity: 1 } } : 1;
          }),
        }] : []),
        ...(profile ? [profileSeries(profile, p)] : []),
      ],
    };
  }, [p, series, profile]);
  const shown = series.bars.flatMap((b, i) => (b ? [i] : []));
  const n = shown.length;
  const li = shown[n - 1];
  const last = li === undefined ? null : series.bars[li];
  return (
    <>
      <EChart option={option} height={height} keepZoom={live} ariaLabel="Price candlestick chart with volume" onPointer={profile ? onPointer : undefined} />
      {last && (
        <p className="sr-only chart-summary" data-bars={n} data-gaps={series.gaps?.length ?? 0}>
          {n} bars; last bar {series.titles[li]}: open {fmt(last.open, "num2")}, high {fmt(last.high, "num2")}, low {fmt(last.low, "num2")},
          close {fmt(last.close, "num2")}, volume {fmt(last.volume, "int")}
        </p>
      )}
      {profile && (
        <p className="sr-only profile-summary" data-bins={profile.bins.length}>
          Volume profile: {Object.values(levelLabels(profile)).join(", ")}
        </p>
      )}
    </>
  );
}
