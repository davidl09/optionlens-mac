// My → Signal scorecard (GET /api/signals/scorecard): how the dealer-positioning signals (walls holding, flips, flows)
// did against what followed them, one row per signal. While the signal log has no results yet: "Collecting …".
import { api } from "../api/client";
import type { ColumnDef, ReportRow, SignalScorecard } from "../api/types";
import { useApi } from "../api/useApi";
import { DataTable, inferColumns } from "../components/DataTable";
import { Async, Card, EmptyNotice } from "../components/ui";
import { collectingText } from "../lib/dealer";

/** The scorecard's known columns (labels, formats); fields the engine adds later are shown too (inferColumns). */
const COLUMNS: ColumnDef[] = [
  { key: "signal", label: "Signal", fmt: "text" },
  { key: "strength_bucket", label: "Strength", fmt: "text" },
  { key: "horizon_minutes", label: "Horizon (min)", fmt: "int" },
  { key: "n", label: "n", fmt: "int", description: "How many times the signal fired in the logged history" },
  { key: "hit_rate", label: "Hit rate", fmt: "pct", description: "How often the move that followed agreed with the signal" },
  { key: "avg_move", label: "Avg move", fmt: "pct_signed", description: "The average move over the horizon after the signal" },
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
  const rows = s.signals as unknown as ReportRow[];
  return <DataTable columns={inferColumns(rows, COLUMNS)} rows={rows} rowLink={false} csvName="signal-scorecard" />;
}

export function SignalScorecardPage() {
  const st = useApi(() => api.signalScorecard(), []);
  return (
    <div className="stack">
      <div className="page-head"><h1 className="page-title">Signal scorecard</h1></div>
      <Card title="How reliable are the dealer-positioning signals?"
        subtitle="each signal against what followed it: hit rate and average move over its horizon, with the sample size">
        <Async state={st}>{(s) => <Body s={s} />}</Async>
      </Card>
    </div>
  );
}
