// My → Signal scorecard (GET /api/signals/scorecard): how the dealer-positioning signals (walls holding, flips, flows)
// did against what followed them, and how the volatility forecast behind EV (forecast) did against HV30, one row per
// signal. While there are no results yet: "Collecting …".
import { api } from "../api/client";
import type { ColumnDef, ReportRow, SignalScorecard } from "../api/types";
import { useApi } from "../api/useApi";
import { DataTable } from "../components/DataTable";
import { Async, Card, EmptyNotice } from "../components/ui";
import { collectingText, scorecardRow, sortScorecard } from "../lib/dealer";

/** One row per signal (lib/dealer scorecardRow): value and chance in the signal's own unit, useful signals first. */
const COLUMNS: ColumnDef[] = [
  { key: "signal", label: "Signal", fmt: "text" },
  { key: "symbol", label: "Symbol", fmt: "text" },
  { key: "strength", label: "Wall strength", fmt: "text" },
  { key: "resolution", label: "Data", fmt: "text", description: "5m: logged every 5 minutes · 1d: rebuilt from daily closing chains" },
  { key: "value", label: "Result", fmt: "text" },
  { key: "baseline", label: "Chance", fmt: "text", description: "What the same test gives without the signal (control strikes, a coin flip, the other side of the flip, or — for the volatility forecast — no improvement over HV30)" },
  { key: "ci", label: "95% interval", fmt: "text" },
  { key: "n", label: "n", fmt: "int", description: "How many times the signal could be tested" },
  { key: "verdict", label: "Verdict", fmt: "text" },
  { key: "note", label: "Note", fmt: "text" },
];

function Body({ s }: { s: SignalScorecard }) {
  if (!s.available || !s.signals.length) {
    return (
      <EmptyNotice>
        <span data-testid="scorecard-collecting">{collectingText(s)}</span>: the engine logs the GEX tab's signals every 5 minutes while the market is open and
        {" "}scores them once enough of them have played out{s.reason && s.reason !== "collecting" ? ` (${s.reason})` : ""}.
      </EmptyNotice>
    );
  }
  const rows = sortScorecard(s.signals).map(scorecardRow) as unknown as ReportRow[];
  return <DataTable columns={COLUMNS} rows={rows} rowLink={false} csvName="signal-scorecard" />;
}

export function SignalScorecardPage() {
  const st = useApi(() => api.signalScorecard(), []);
  return (
    <div className="stack">
      <div className="page-head"><h1 className="page-title">Signal scorecard</h1></div>
      <Card title="How reliable are the dealer-positioning signals and the volatility forecast?"
        subtitle="each signal against what followed it: hit rate and average move over its horizon, with the sample size; the volatility forecast by how much lower its out-of-sample loss is than HV30's">
        <Async state={st}>{(s) => <Body s={s} />}</Async>
      </Card>
    </div>
  );
}
