// The gamma heatmap of the Gamma exposure tab: one session so far, strikes × time, with the price as a line
// (GET /gex/heatmap). The gamma clock below it covers the time still to come.
import { useCallback, useMemo, useState } from "react";
import { api } from "../../api/client";
import type { GexHeatmap, GexHeatmapRange, GexSignModel } from "../../api/types";
import { useApi } from "../../api/useApi";
import { Heatmap, type HeatCell, type HeatGuide } from "../../components/charts/Charts";
import { useMoney } from "../../components/Money";
import { Async, Card, EmptyNotice, Segmented } from "../../components/ui";
import { fmt } from "../../lib/format";
import { GEX_EXPIRY_SETS, GEX_SIGN_MODELS } from "../../lib/gex";
import { heatmapView, priceNote, regimeText, sourceText, staleText } from "../../lib/gexHeatmap";
import { useLiveInterval } from "../../live";
import { clockExpiries } from "./GexParts";
import { PART_EVERY_MS } from "./liveGex";
import { shortDate } from "./shared";

const RANGES: { value: GexHeatmapRange; label: string; title: string }[] = [
  { value: "1", label: "±1%", title: "Strikes within 1% of the day's price range" },
  { value: "2", label: "±2%", title: "Strikes within 2% of the day's price range" },
  { value: "3", label: "±3%", title: "Strikes within 3% of the day's price range" },
];
const labelOf = (opts: { value: string; label: string }[], v: string) => opts.find((o) => o.value === v)?.label ?? v;
const noText = () => "";
const SOURCE = { logged: "logged live", rebuilt: "rebuilt, approximate" };

function Body({ h }: { h: GexHeatmap }) {
  const money = useMoney();
  const v = useMemo(() => heatmapView(h), [h]);
  const guides = useMemo<HeatGuide[]>(() => [{ name: h.symbol, ys: v.price, tone: "ink" }], [h.symbol, v]);
  // stable between renders: the chart (thousands of cells) is only drawn again when the data changes
  const tooltip = useCallback((cell: HeatCell) => {
    const c = h.columns[cell.x];
    return `${v.xLabels[cell.x]} ET · strike <b>${v.yLabels[cell.y]}</b><br/>net GEX <b>${fmt(cell.value, "bigmoney", money)}</b><br/>${h.symbol} ${fmt(c.spot, "num2")} · all strikes ${fmt(c.total_net_gex, "bigmoney", money)}<br/>${c.source ? SOURCE[c.source] : ""}`;
  }, [h, v, money]);
  if (!h.strikes.length) return <EmptyNotice>Nothing to show for {shortDate(h.day)}: {h.reason}.</EmptyNotice>;
  const regime = regimeText(h, money), stale = staleText(h);
  return (
    <>
      {regime && <p className="small" data-testid="heatmap-regime">{regime}</p>}
      {stale && <p className="small neg" data-testid="heatmap-stale">{stale}</p>}
      <Heatmap xLabels={v.xLabels} yLabels={v.yLabels} cells={v.cells} guides={guides} maxAbs={v.maxAbs} dense valueFmt="bigmoney" cellText={noText} tooltip={tooltip}
        height={Math.min(720, Math.max(320, 40 + v.yLabels.length * 9))} ariaLabel="Gamma heatmap: net GEX by strike and time, with the price" />
      <p className="sr-only heatmap-summary" data-times={h.columns.length} data-strikes={h.strikes.length}>
        Gamma heatmap of {h.day}: {h.columns.length} times from {v.xLabels[0]} to {v.xLabels[v.xLabels.length - 1]}, strikes {v.yLabels[0]} to {v.yLabels[v.yLabels.length - 1]}
      </p>
      <div className="chart-note muted small" data-testid="heatmap-source">{sourceText(h)} {priceNote(h.symbol)}</div>
    </>
  );
}

export function GexHeatmapPanel({ sym, expiries, signModel }: { sym: string; expiries: string; signModel: GexSignModel }) {
  const which = clockExpiries(expiries);
  const [picked, setPicked] = useState<{ sym: string; day: string } | null>(null);
  const [range, setRange] = useState<GexHeatmapRange>("2");
  const day = picked?.sym === sym ? picked.day : "";          // "": the latest session
  const st = useApi(() => api.gexHeatmap(sym, { day: day || undefined, expiries: which, signModel, range }), [sym, day, which, signModel, range]);
  useLiveInterval(() => { if (!day) st.reload(); }, PART_EVERY_MS);
  const latest = st.data?.days[0];
  return (
    <Card title="Gamma heatmap"
      subtitle={`net GEX by strike through the day · ${labelOf(GEX_EXPIRY_SETS, which)} · sign model ${labelOf(GEX_SIGN_MODELS, signModel).toLowerCase()}`}
      actions={<>
        <label className="field-inline">Day
          <select aria-label="Heatmap day" value={day} onChange={(e) => setPicked(e.target.value ? { sym, day: e.target.value } : null)}>
            <option value="">{latest ? `Latest (${shortDate(latest)})` : "Latest"}</option>
            {st.data?.days.slice(1).map((d) => <option key={d} value={d}>{shortDate(d)}</option>)}
          </select>
        </label>
        <Segmented label="Heatmap strikes" value={range} onChange={setRange} options={RANGES} />
      </>}>
      <Async state={st}>{(h) => <Body h={h} />}</Async>
      <div className="chart-note muted small">
        Green: dealers long gamma at that strike (they damp moves near it); red: short gamma (they speed them up). Open interest is published once a day,
        {" "}so colours change during the day because of price, time and volatility, not because of new positions.
      </div>
    </Card>
  );
}
