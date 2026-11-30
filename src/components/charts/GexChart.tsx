// Gamma exposure by strike: horizontal bars (strikes on the y axis), call GEX to the right, put GEX to the left, a
// net marker per strike, the spot as a horizontal line and the call / put walls labelled.
import { useMemo } from "react";
import type { GexStrike } from "../../api/types";
import { fmt } from "../../lib/format";
import { strikeIndexOf } from "../../lib/gex";
import { useMoney } from "../Money";
import { EChart, usePalette } from "./EChart";
import { axisStyle, GRID, legendStyle, tooltipStyle } from "./common";

export interface GexChartProps {
  strikes: GexStrike[];
  spot: number;
  callWall: number | null;
  putWall: number | null;
}

const ROW_PX = 15;

export function GexChart({ strikes, spot, callWall, putWall }: GexChartProps) {
  const p = usePalette();
  const money = useMoney();
  const option = useMemo(() => {
    const ks = strikes.map((s) => s.strike);
    const cats = ks.map((k) => fmt(k, "num"));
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
          if (!s) return "";
          const line = (label: string, v: string) => `${label}<b style="float:right;margin-left:16px">${v}</b>`;
          return `<div style="min-width:170px"><div style="opacity:.7;margin-bottom:2px">Strike ${fmt(s.strike, "money", money)}</div>${[
            line("Call GEX", big(s.call_gex)), line("Put GEX", big(s.put_gex)), line("Net", big(s.net_gex)),
            line("Call OI / put OI", `${fmt(s.call_oi, "int")} / ${fmt(s.put_oi, "int")}`),
          ].join("<br/>")}</div>`;
        },
      },
      xAxis: { type: "value", ...axisStyle(p), axisLabel: { ...axisStyle(p).axisLabel, formatter: (v: number) => big(v) } },
      yAxis: [
        { type: "category", data: cats, ...axisStyle(p), splitLine: { show: false } },
        { type: "value", min: -0.5, max: Math.max(0, cats.length - 1) + 0.5, show: false },   // strike index: places the spot line
      ],
      series: [
        { name: "Call GEX", type: "bar", stack: "gex", barMaxWidth: 12, itemStyle: { color: callC, borderRadius: [0, 2, 2, 0] },
          data: strikes.map((s) => bar(s, "call_gex", callWall, callC, "Call wall")) },
        { name: "Put GEX", type: "bar", stack: "gex", barMaxWidth: 12, itemStyle: { color: putC, borderRadius: [2, 0, 0, 2] },
          data: strikes.map((s) => bar(s, "put_gex", putWall, putC, "Put wall")) },
        { name: "Net", type: "scatter", symbol: "diamond", symbolSize: 7, itemStyle: { color: p.fg2 }, data: strikes.map((s) => s.net_gex) },
        { name: "Spot", type: "line", yAxisIndex: 1, data: [[0, strikeIndexOf(ks, spot)]], symbol: "none", silent: true,
          markLine: { symbol: "none", silent: true, animation: false, data: [{ yAxis: strikeIndexOf(ks, spot) }],
            lineStyle: { color: p.accent, type: "dashed", width: 1.5 },
            label: { formatter: `Spot ${fmt(spot, "money", money)}`, position: "insideEndTop", color: p.accent, fontSize: 11 } } },
      ],
    };
  }, [p, money, strikes, spot, callWall, putWall]);
  const height = Math.min(1400, Math.max(320, strikes.length * ROW_PX + 70));
  return <EChart option={option} height={height} ariaLabel="Gamma exposure by strike" />;
}
