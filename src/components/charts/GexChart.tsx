// By-strike charts of the Gamma exposure tab: horizontal bars with the strikes on the y axis, the spot as a horizontal
// line, the selected gamma flip as a line and the flips' transition zone shaded. GexChart: call GEX to the right, put
// GEX to the left, a net marker per strike and the call / put walls labelled; StrikeValueChart: one signed value per
// strike (vanna, charm).
import { useMemo } from "react";
import type { GexStrike } from "../../api/types";
import { bandOnStrikes } from "../../lib/dealer";
import { fmt, type MoneyStyle } from "../../lib/format";
import { gexStrikeTip, strikeIndexOf } from "../../lib/gex";
import { useMoney } from "../Money";
import { EChart, type Palette, usePalette } from "./EChart";
import { axisStyle, GRID, legendStyle, tooltipStyle } from "./common";

/** Where the strike axis' guides go: the spot, the selected flip (null: none) and the transition zone (null: none). */
export interface StrikeGuides { spot: number; flip?: number | null; band?: [number, number] | null }

const ROW_PX = 15;
const chartHeight = (rows: number) => Math.min(1400, Math.max(320, rows * ROW_PX + 70));

/** The strike axes (categories, and a hidden strike-index axis the guides are placed on) and the guides' series. */
function strikeAxes(ks: number[], g: StrikeGuides, p: Palette, money: MoneyStyle) {
  const cats = ks.map((k) => fmt(k, "num"));
  const at = (price: number) => strikeIndexOf(ks, price);
  const band = bandOnStrikes(ks, g.band ?? null);
  const flipC = p.series[6];
  const inRange = (v: number) => ks.length > 0 && v >= ks[0] && v <= ks[ks.length - 1];
  const flip = g.flip !== null && g.flip !== undefined && inRange(g.flip) ? g.flip : null;
  return {
    yAxis: [
      { type: "category", data: cats, ...axisStyle(p), splitLine: { show: false } },
      { type: "value", min: -0.5, max: Math.max(0, cats.length - 1) + 0.5, show: false },   // strike index: places the guides
    ],
    guides: {
      name: "Spot", type: "line", yAxisIndex: 1, data: [[0, at(g.spot)]], symbol: "none", silent: true,
      markLine: { symbol: "none", silent: true, animation: false, data: [
        { yAxis: at(g.spot), lineStyle: { color: p.accent, type: "dashed", width: 1.5 },
          label: { formatter: `Spot ${fmt(g.spot, "money", money)}`, position: "insideEndTop", color: p.accent, fontSize: 11 } },
        ...(flip !== null ? [{ yAxis: at(flip), lineStyle: { color: flipC, type: [8, 3, 2, 3], width: 1.5 },
          label: { formatter: `Flip ${fmt(flip, "num2")}`, position: "insideStartBottom", color: flipC, fontSize: 11 } }] : []),
      ] },
      ...(band ? { markArea: { silent: true, animation: false, data: [[
        { yAxis: band[0], name: "Flip zone", itemStyle: { color: flipC, opacity: 0.12 }, label: { position: "insideRight", color: flipC, fontSize: 10 } },
        { yAxis: band[1] },
      ]] } } : {}),
    },
  };
}

export interface GexChartProps extends StrikeGuides {
  strikes: GexStrike[];
  callWall: number | null;
  putWall: number | null;
}

export function GexChart({ strikes, spot, flip, band, callWall, putWall }: GexChartProps) {
  const p = usePalette();
  const money = useMoney();
  const option = useMemo(() => {
    const ks = strikes.map((s) => s.strike);
    const axes = strikeAxes(ks, { spot, flip, band }, p, money);
    const callC = p.series[0], putC = p.series[1];
    const wallLabel = (text: string, side: "right" | "left", color: string) => ({
      show: true, formatter: text, position: side, color, fontSize: 11, fontWeight: 600,
    });
    const bar = (s: GexStrike, key: "call_gex" | "put_gex", wall: number | null, color: string, text: string) => (
      s.strike === wall
        ? { value: s[key], itemStyle: { color, borderColor: p.fg, borderWidth: 1.5 }, label: wallLabel(text, key === "call_gex" ? "right" : "left", p.fg) }
        : s[key]
    );
    const big = (v: unknown) => fmt(v, "bigmoney", money);
    return {
      animation: false,
      grid: { ...GRID, top: 30, right: 24 },
      legend: { ...legendStyle(p), data: ["Call GEX", "Put GEX", "Net"] },
      tooltip: {
        trigger: "axis", ...tooltipStyle(p), axisPointer: { type: "shadow" },
        formatter: (raw: { dataIndex: number }[] | { dataIndex: number }) => {
          const it = Array.isArray(raw) ? raw[0] : raw;
          const s = it ? strikes[it.dataIndex] : undefined;
          return s ? gexStrikeTip(s, money) : "";
        },
      },
      xAxis: { type: "value", ...axisStyle(p), axisLabel: { ...axisStyle(p).axisLabel, formatter: (v: number) => big(v) } },
      yAxis: axes.yAxis,
      series: [
        { name: "Call GEX", type: "bar", stack: "gex", barMaxWidth: 12, itemStyle: { color: callC, borderRadius: [0, 2, 2, 0] },
          data: strikes.map((s) => bar(s, "call_gex", callWall, callC, "Call wall")) },
        { name: "Put GEX", type: "bar", stack: "gex", barMaxWidth: 12, itemStyle: { color: putC, borderRadius: [2, 0, 0, 2] },
          data: strikes.map((s) => bar(s, "put_gex", putWall, putC, "Put wall")) },
        { name: "Net", type: "scatter", symbol: "diamond", symbolSize: 7, itemStyle: { color: p.fg2 }, data: strikes.map((s) => s.net_gex) },
        axes.guides,
      ],
    };
  }, [p, money, strikes, spot, flip, band, callWall, putWall]);
  return <EChart option={option} height={chartHeight(strikes.length)} ariaLabel="Gamma exposure by strike" />;
}

export interface StrikeValueChartProps extends StrikeGuides {
  strikes: number[];
  values: number[];
  name: string;
  /** Tooltip value text. */
  valueText: (v: number) => string;
  ariaLabel: string;
}

/** One signed value per strike as a bar coloured by its sign (positive: the up colour, negative: the down colour). */
export function StrikeValueChart({ strikes, values, name, valueText, spot, flip, band, ariaLabel }: StrikeValueChartProps) {
  const p = usePalette();
  const money = useMoney();
  const option = useMemo(() => {
    const axes = strikeAxes(strikes, { spot, flip, band }, p, money);
    return {
      animation: false,
      grid: { ...GRID, top: 14, right: 24 },
      tooltip: {
        trigger: "axis", ...tooltipStyle(p), axisPointer: { type: "shadow" },
        formatter: (raw: { dataIndex: number }[] | { dataIndex: number }) => {
          const it = Array.isArray(raw) ? raw[0] : raw;
          return it ? `<div class="strike-tip">Strike ${fmt(strikes[it.dataIndex], "money", money)}<br/>${name} <b>${valueText(values[it.dataIndex])}</b></div>` : "";
        },
      },
      xAxis: { type: "value", ...axisStyle(p), axisLabel: { ...axisStyle(p).axisLabel, formatter: (v: number) => fmt(v, "bigmoney", money) } },
      yAxis: axes.yAxis,
      series: [
        { name, type: "bar", barMaxWidth: 12, data: values.map((v) => ({ value: v, itemStyle: { color: v >= 0 ? p.up : p.down } })) },
        axes.guides,
      ],
    };
  }, [p, money, strikes, values, name, valueText, spot, flip, band]);
  return <EChart option={option} height={chartHeight(strikes.length)} ariaLabel={ariaLabel} />;
}
