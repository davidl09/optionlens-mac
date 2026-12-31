// Options group: dealer positioning. Gamma exposure (GEX) by strike, the call / put walls with their status, the gamma
// flip and its transition zone, vanna & charm hedge flows, the next vol event, the gamma heatmap (the day so far), the gamma clock (the time to come) and the customer
// cash-out tracker (docs/INTEGRATION.md §5 "Dealer positioning").
import { Link, useLocation } from "react-router-dom";
import type { ExpiryInfo, Gex, GexExpiries } from "../../api/types";
import { GexChart } from "../../components/charts/GexChart";
import { MoneyText } from "../../components/Money";
import { StatGrid, StatValue } from "../../components/StatGrid";
import { Async, Card, Empty, Segmented } from "../../components/ui";
import { bandRangeText, flipBand, flipsText, modelShiftText, OI_STALE_HOURS, oiAgeText } from "../../lib/dealer";
import { fmt, fmtDateTime } from "../../lib/format";
import { flowCoverageText, GEX_DEFAULTS, GEX_EXPIRY_SETS, GEX_LIMITS, GEX_RANGES, GEX_SIGN_MODELS, GEX_WALLS, gexConvention, gexFilterParts, gexRegimeText, gexSettings,
  type GexSettings } from "../../lib/gex";
import { GexCashoutPanel, GexClockPanel } from "./GexParts";
import { GexHeatmapPanel } from "./GexHeatmapPanel";
import { FlowsPanel, WallStatusChip, WallStatusPanel } from "./GexPanels";
import { useLiveGex } from "./liveGex";
import { ExpiryFetchStatus, useExpiryPick, useQueryValue, useSym } from "./shared";

const SETS = new Set<string>(GEX_EXPIRY_SETS.map((o) => o.value));

function Wall({ wall, detail }: { wall: Gex["call_wall"]; detail: Gex["walls_detail"]["call"] }) {
  if (!wall) return <StatValue value={null} hint="No open interest with gamma on this side." />;
  return <span><MoneyText value={wall.strike} />{detail && detail.status !== "away" && <> <WallStatusChip wall={detail} /></>}</span>;
}

/** What the figures are of: the filters, the open interest's age and the time they are evaluated at. */
function GexHeader({ g, settings }: { g: Gex; settings: GexSettings }) {
  const shift = modelShiftText(settings.sign_model, g.model_shift);
  const n = g.selected_expiries.length;
  return (
    <span className="gex-header" data-testid="gex-header">
      <span className="gex-filters">{gexFilterParts(settings, g.selected_expiries).join(" · ")} ({n} {n === 1 ? "expiry" : "expiries"})</span>
      <span className={`badge ${g.oi_stale || g.oi_age_hours > OI_STALE_HOURS ? "warn" : "neutral"}`} data-testid="oi-age"
        title={g.oi_warning ?? `Open interest is published once a day, after the close it is from (${fmtDateTime(g.oi_asof)}); today's trades are not in it`}>
        {oiAgeText(g.oi_asof, g.oi_age_hours, g.evaluated_at)}
      </span>
      <span title="Every figure uses each contract's time to its expiry close from this moment, at the spot shown">evaluated {fmtDateTime(g.evaluated_at)} at <MoneyText value={g.spot} /></span>
      {shift && <span data-testid="model-shift">{shift}</span>}
      {g.flow_coverage && <span data-testid="flow-coverage">{flowCoverageText(g.flow_coverage)}</span>}
      <Link to="/signals">How reliable are these signals?</Link>
    </span>
  );
}

function GexBody({ g, settings }: { g: Gex; settings: GexSettings }) {
  const regime = gexRegimeText(g);
  const band = flipBand(g.transition_zone);
  const flipRange = bandRangeText(g.oi_band.flip_range, "num2");
  return (
    <div className="stack">
      <Card title="Dealer gamma exposure" subtitle={<GexHeader g={g} settings={settings} />}>
        <StatGrid items={[
          { label: "Net GEX ($ per 1%)", node: <StatValue value={g.total_net_gex} kind="bigmoney" signed />, sub: `calls ${fmt(g.total_call_gex, "bigmoney")} · puts ${fmt(g.total_put_gex, "bigmoney")}`, title: "Total dealer gamma exposure of the selected expiries: the dollar delta dealers would hedge per 1% move" },
          { label: "Call wall", node: <Wall wall={g.call_wall} detail={g.walls_detail.call} />, sub: g.call_wall ? `${fmt(g.call_wall.gex, "bigmoney")} · ${fmt(g.call_wall.strike / g.spot - 1, "pct_signed")} vs spot` : undefined, title: g.walls === "sides" ? "Resistance: the strike at or above spot with the largest call gamma exposure" : "Strike with the largest call gamma exposure (either side of spot)" },
          { label: "Put wall", node: <Wall wall={g.put_wall} detail={g.walls_detail.put} />, sub: g.put_wall ? `${fmt(g.put_wall.gex, "bigmoney")} · ${fmt(g.put_wall.strike / g.spot - 1, "pct_signed")} vs spot` : undefined, title: g.walls === "sides" ? "Support: the strike at or below spot with the largest put gamma exposure" : "Strike with the largest put gamma exposure (either side of spot)" },
          { label: "Gamma flip", node: g.flip === null ? <StatValue value={null} hint={g.flip_reason ?? undefined} /> : <span data-testid="gex-flip"><MoneyText value={g.flip} /></span>,
            sub: g.flip_pct !== null ? `${fmt(g.flip_pct, "pct_signed")} from spot${flipRange ? ` · with today's volume ${flipRange}` : ""}` : g.flip_reason ?? undefined,
            title: "Spot level where the total net GEX, recomputed with each contract's Black-Scholes gamma at that price, crosses zero (searched within ±20%)" },
          { label: "Flip band", node: <span data-testid="gex-flips">{flipsText(g.flips)}</span>,
            sub: `0–1 DTE / week / all · ${band ? `transition zone ${fmt(band[0], "num2")} – ${fmt(band[1], "num2")}` : "no transition zone"}`,
            title: "The gamma flip of each expiry set: near-dated gamma flips first. Between the lowest and the highest the regime is mixed (the shaded transition zone)" },
        ]} />
        {regime && <p className="small" data-testid="gex-regime">{regime}</p>}
      </Card>
      <WallStatusPanel g={g} />
      <Card title="GEX by strike" subtitle={`${g.selected_expiries.length} ${g.selected_expiries.length === 1 ? "expiry" : "expiries"} · ${g.contracts} contracts`}>
        {g.strikes.length ? <GexChart strikes={g.strikes} spot={g.spot} flip={g.flip} band={band} callWall={g.call_wall?.strike ?? null} putWall={g.put_wall?.strike ?? null} />
          : <Empty>No open interest on the selected expiries within this strike range.</Empty>}
        <div className="chart-note muted small">{gexConvention(settings.sign_model)}{band ? " The shaded band is the flips' transition zone." : ""}</div>
        <div className="chart-note muted small">{GEX_LIMITS}</div>
      </Card>
      <FlowsPanel g={g} />
    </div>
  );
}

export function GexTab() {
  const sym = useSym();
  const settings = gexSettings(useLocation().search);
  const [, setExpiries] = useQueryValue("expiries", GEX_DEFAULTS.expiries);
  const [, setRange] = useQueryValue("range", GEX_DEFAULTS.range);
  const [, setWalls] = useQueryValue("walls", GEX_DEFAULTS.walls);
  const [, setModel] = useQueryValue("sign_model", GEX_DEFAULTS.sign_model);
  const sel = settings.expiries;
  const st = useLiveGex(sym, settings);
  return (
    <div className="stack">
      <Async state={st}>{(g) => (
        <div className="stack">
          <Card>
            <div className="toolbar">
              <label className="field-inline">Expiries
                <Segmented label="Expiries" value={SETS.has(sel) ? (sel as GexExpiries) : ("" as GexExpiries)} onChange={setExpiries} options={GEX_EXPIRY_SETS} />
              </label>
              <label className="field-inline">Expiry
                <SingleExpiry expiries={g.expiries} value={SETS.has(sel) ? "" : sel} onChange={setExpiries} />
              </label>
              <label className="field-inline">Strikes
                <Segmented label="Strike range" value={settings.range} onChange={setRange} options={GEX_RANGES} />
              </label>
              <label className="field-inline">Walls
                <Segmented label="Walls" value={settings.walls} onChange={setWalls} options={GEX_WALLS} />
              </label>
              <label className="field-inline">Sign model
                <Segmented label="Sign model" value={settings.sign_model} onChange={setModel} options={GEX_SIGN_MODELS} />
              </label>
            </div>
          </Card>
          <ExpiryFetchStatus expiries={g.expiries} />
          <GexBody g={g} settings={settings} />
        </div>
      )}</Async>
      {st.data && (
        <>
          <GexHeatmapPanel sym={sym} expiries={sel} signModel={settings.sign_model} />
          <GexClockPanel sym={sym} expiries={sel} signModel={settings.sign_model} />
          <GexCashoutPanel sym={sym} expiries={sel} signModel={settings.sign_model} />
        </>
      )}
    </div>
  );
}

/** One expiry of every listed one (an expiry without a stored chain is fetched first: useExpiryPick); "—": all. */
function SingleExpiry({ expiries, value, onChange }: { expiries: ExpiryInfo[]; value: string; onChange: (v: string) => void }) {
  const pick = useExpiryPick(expiries, onChange);
  return (
    <select aria-label="Single expiry" value={value} onChange={(e) => (e.target.value ? pick(e.target.value) : onChange("all"))}>
      <option value="">—</option>
      {expiries.map((e) => <option key={e.expiry} value={e.expiry}>{e.expiry} · {e.dte}d{e.stored === false ? " · not fetched" : ""}</option>)}
    </select>
  );
}
