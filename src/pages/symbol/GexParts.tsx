// The Gamma exposure tab's separate requests, refreshed every minute while quotes flow (liveGex.useLiveGexPart): the
// gamma clock (GET /gex/clock: total net GEX by price × time to the close) and the customer cash-out tracker
// (GET /gex/cashout: contracts traded today by closing-flow risk; a row opens the contract in the calculator).
import { useMemo } from "react";
import { api } from "../../api/client";
import type { ColumnDef, GexCashout, GexCashoutItem, GexClock, GexSignModel, ReportRow } from "../../api/types";
import { Heatmap, type HeatCell, type HeatGuide } from "../../components/charts/Charts";
import { DataTable } from "../../components/DataTable";
import { useMoney } from "../../components/Money";
import { Async, Card, EmptyNotice } from "../../components/ui";
import { nyClock } from "../../lib/dates";
import { cashoutBasisText, flowText } from "../../lib/dealer";
import { fmt } from "../../lib/format";
import { strikeIndexOf } from "../../lib/gex";
import { calculatorLink } from "../../state/legs";
import { shortDate } from "./shared";
import { PART_EVERY_MS, useLiveGexPart } from "./liveGex";

interface PartProps { sym: string; expiries: string; signModel: GexSignModel }

const refreshNote = `refreshed every ${PART_EVERY_MS / 60_000} min while quotes flow`;

/** The clock as heatmap cells and guides: prices on x, times on y (the first time on top), the spot and the flip per
 * time as lines. */
export function clockView(c: GexClock) {
  const n = c.times.length;
  const row = (i: number) => n - 1 - i;   // the first time on the top row
  const cells: HeatCell[] = c.net_gex.flatMap((r, i) => r.map((v, j) => ({ x: j, y: row(i), value: v })));
  const inside = (v: number) => c.prices.length > 0 && v >= c.prices[0] && v <= c.prices[c.prices.length - 1];
  const flips = c.times.map((_, i) => c.flips[row(i)]).map((f) => (f !== null && inside(f) ? strikeIndexOf(c.prices, f) : null));
  const guides: HeatGuide[] = [
    { name: "Spot", xs: c.times.map(() => (inside(c.spot) ? strikeIndexOf(c.prices, c.spot) : null)), tone: "accent", dashed: true },
    { name: "Flip", xs: flips, tone: "flip" },
  ];
  return {
    xLabels: c.prices.map((p) => fmt(p, "num2")),
    yLabels: c.times.map((_, i) => nyClock(c.times[row(i)]).time),
    cells, guides,
  };
}

function ClockBody({ c }: { c: GexClock }) {
  const money = useMoney();
  const v = useMemo(() => clockView(c), [c]);
  if (!c.times.length || !c.prices.length) return <EmptyNotice>No session left to project before this expiry set's close.</EmptyNotice>;
  return (
    <>
      <Heatmap xLabels={v.xLabels} yLabels={v.yLabels} cells={v.cells} guides={v.guides} valueFmt="bigmoney" cellText={() => ""}
        tooltip={(cell) => `${v.yLabels[cell.y]} ET at ${v.xLabels[cell.x]}: net GEX <b>${fmt(cell.value, "bigmoney", money)}</b>`}
        height={Math.max(260, 40 + v.yLabels.length * 18)} ariaLabel="Gamma clock: net GEX by price and time to the close" />
      <p className="sr-only clock-summary" data-times={c.times.length} data-prices={c.prices.length}>
        Gamma clock: {c.times.length} times from {v.yLabels[v.yLabels.length - 1]} to {v.yLabels[0]}, flips {c.flips.map((f) => fmt(f, "num2")).join(", ")}
      </p>
    </>
  );
}

/** The clock follows the tab's expiry choice, except "All": then 0–1 DTE, the options whose gamma moves most into the close. */
export const clockExpiries = (tab: string) => (tab === "all" ? "near" : tab);

export function GexClockPanel({ sym, expiries, signModel }: PartProps) {
  const which = clockExpiries(expiries);
  const st = useLiveGexPart(sym, (spot) => api.gexClock(sym, which, spot, signModel), [which, signModel]);
  return (
    <Card title="Gamma clock" subtitle={`net GEX if the price were x at time y, to the close · ${which === "near" ? "0–1 DTE" : "the tab's expiries"} · ${refreshNote}`}>
      <Async state={st}>{(c) => <ClockBody c={c} />}</Async>
      <div className="chart-note muted small">
        Green: dealers long gamma (they damp moves); red: short gamma (they speed them up). Each contract's time to expiry shrinks with the clock, so 0DTE gamma
        {" "}concentrates near the strikes into the close; the flip line shows where the regime changes over time.
      </div>
    </Card>
  );
}

const CASHOUT_COLUMNS: ColumnDef[] = [
  { key: "score", label: "Score", fmt: "int", description: "Closing-flow risk, 0–100: volume / OI, closeness to spot and the customers' profit today" },
  { key: "contract", label: "Contract", fmt: "text" },
  { key: "volume", label: "Volume", fmt: "int" },
  { key: "vol_oi", label: "Vol / OI", fmt: "ratio" },
  { key: "money", label: "ITM / OTM", fmt: "text" },
  { key: "moneyness", label: "Distance", fmt: "pct_signed", description: "Strike vs spot" },
  { key: "profit_pct", label: "Profit today", fmt: "pct_signed", description: "The customers' profit since the previous session's close (their side: the opposite of the dealers')" },
  { key: "unwind_flow", label: "Unwind flow", fmt: "bigmoney", description: "Dealers' hedge flow if customers close min(volume, OI): + = dealers buy the underlying" },
  { key: "text", label: "Why", fmt: "text" },
];

/** A cash-out item as a table row (the contract named "715P Dec 19"). */
export function cashoutRow(it: GexCashoutItem): ReportRow {
  return { ...it, contract: `${fmt(it.strike, "num")}${it.right} ${shortDate(it.expiry)}`, money: it.itm ? "ITM" : "OTM" };
}

function CashoutBody({ sym, c }: { sym: string; c: GexCashout }) {
  const money = useMoney();
  const rows = useMemo(() => c.items.map(cashoutRow), [c.items]);
  return (
    <DataTable columns={CASHOUT_COLUMNS} rows={rows} stateKey="cashout" defaultSort={{ key: "score", dir: "desc" }} minimal
      rowLink={(r) => ({ ...calculatorLink(sym, [{ kind: "option", right: r.right as "C" | "P", strike: Number(r.strike), expiry: String(r.expiry), qty: 1 }]),
        title: "Open this contract in the calculator" })}
      renderCell={(col, r) => {
        if (col.key === "unwind_flow") return <span className={(Number(r.unwind_flow) || 0) >= 0 ? "pos" : "neg"}>{flowText(r.unwind_flow as number | null, money)}</span>;
        if (col.key === "money") return <span className={`badge ${r.itm ? "info" : "neutral"}`}>{String(r.money)}</span>;
        return undefined;
      }}
      emptyState={<EmptyNotice>No contracts of the selected expiries traded today yet.</EmptyNotice>} />
  );
}

export function GexCashoutPanel({ sym, expiries, signModel }: PartProps) {
  const st = useLiveGexPart(sym, (spot) => api.gexCashout(sym, expiries, 10, spot, signModel), [expiries, signModel]);
  return (
    <Card title="Customer cash-out tracker" subtitle={`contracts traded today most likely to be closed, and the dealers' flow if they are · ${refreshNote}`}>
      <Async state={st}>{(c) => (
        <>
          <CashoutBody sym={sym} c={c} />
          <div className="chart-note muted small">
            {cashoutBasisText(c.basis)}. Click a row to open the contract in the calculator.
          </div>
        </>
      )}</Async>
    </Card>
  );
}
