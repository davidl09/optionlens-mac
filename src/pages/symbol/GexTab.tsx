// Options group: dealer gamma exposure (GEX) by strike, call / put walls and the gamma flip.
import { api } from "../../api/client";
import type { ExpiryInfo, Gex, GexExpiries, GexRange, GexWalls } from "../../api/types";
import { useApi } from "../../api/useApi";
import { GexChart } from "../../components/charts/GexChart";
import { MoneyText } from "../../components/Money";
import { StatGrid, StatValue } from "../../components/StatGrid";
import { AsOf, Async, Card, Empty, Segmented } from "../../components/ui";
import { fmt } from "../../lib/format";
import { GEX_CONVENTION, GEX_EXPIRY_SETS, GEX_LIMITS, GEX_RANGES, GEX_WALLS, gexRegimeText } from "../../lib/gex";
import { isFlowing, useLive, useLiveQuote, useLiveStatus, useThrottled } from "../../live";
import { useEffect, useRef } from "react";
import { ExpiryFetchStatus, useExpiryPick, useQueryValue, useSym } from "./shared";

const SETS = new Set<string>(GEX_EXPIRY_SETS.map((o) => o.value));

function Wall({ wall }: { wall: Gex["call_wall"] }) {
  if (!wall) return <StatValue value={null} hint="No open interest with gamma on this side." />;
  return <span><MoneyText value={wall.strike} /></span>;
}

function GexBody({ g }: { g: Gex }) {
  const regime = gexRegimeText(g);
  return (
    <div className="stack">
      <Card title="Dealer gamma exposure" subtitle={<AsOf ts={g.asof} />}>
        <StatGrid items={[
          { label: "Net GEX ($ per 1%)", node: <StatValue value={g.total_net_gex} kind="bigmoney" signed />, sub: `calls ${fmt(g.total_call_gex, "bigmoney")} · puts ${fmt(g.total_put_gex, "bigmoney")}`, title: "Total dealer gamma exposure of the selected expiries: the dollar delta dealers would hedge per 1% move" },
          { label: "Call wall", node: <Wall wall={g.call_wall} />, sub: g.call_wall ? `${fmt(g.call_wall.gex, "bigmoney")} · ${fmt(g.call_wall.strike / g.spot - 1, "pct_signed")} vs spot` : undefined, title: g.walls === "sides" ? "Resistance: the strike at or above spot with the largest call gamma exposure" : "Strike with the largest call gamma exposure (either side of spot)" },
          { label: "Put wall", node: <Wall wall={g.put_wall} />, sub: g.put_wall ? `${fmt(g.put_wall.gex, "bigmoney")} · ${fmt(g.put_wall.strike / g.spot - 1, "pct_signed")} vs spot` : undefined, title: g.walls === "sides" ? "Support: the strike at or below spot with the largest put gamma exposure" : "Strike with the largest put gamma exposure (either side of spot)" },
          { label: "Gamma flip", node: g.flip === null ? <StatValue value={null} hint={g.flip_reason ?? undefined} /> : <span data-testid="gex-flip"><MoneyText value={g.flip} /></span>,
            sub: g.flip_pct !== null ? `${fmt(g.flip_pct, "pct_signed")} from spot` : g.flip_reason ?? undefined,
            title: "Spot level where the total net GEX, recomputed with each contract's Black-Scholes gamma at that price, crosses zero (searched within ±20%)" },
        ]} />
        {regime && <p className="small" data-testid="gex-regime">{regime}</p>}
      </Card>
      <Card title="GEX by strike" subtitle={`${g.selected_expiries.length} ${g.selected_expiries.length === 1 ? "expiry" : "expiries"} · ${g.contracts} contracts`}>
        {g.strikes.length ? <GexChart strikes={g.strikes} spot={g.spot} callWall={g.call_wall?.strike ?? null} putWall={g.put_wall?.strike ?? null} />
          : <Empty>No open interest on the selected expiries within this strike range.</Empty>}
        <div className="chart-note muted small">{GEX_CONVENTION}</div>
        <div className="chart-note muted small">{GEX_LIMITS}</div>
      </Card>
    </div>
  );
}

const LIVE_EVERY_MS = 5000;

export function GexTab() {
  const sym = useSym();
  const [expiries, setExpiries] = useQueryValue("expiries", "all");
  const [range, setRange] = useQueryValue("range", "15");
  const [wallsQ, setWalls] = useQueryValue("walls", "sides");
  const walls = (wallsQ ?? "sides") as GexWalls;
  const sel = expiries ?? "all";
  const rng = (range ?? "15") as GexRange;
  // Live: the walls and the flip are recomputed at the live price (gammas move with spot and time; OI is daily).
  // The request reads the newest price from a ref and re-runs quietly, so the page does not dim on every tick.
  useLive({ symbols: [sym] });
  const flowing = isFlowing(useLiveStatus());
  const live = useThrottled(useLiveQuote(sym)?.price ?? null, LIVE_EVERY_MS);
  const spot = useRef<number | null>(null);
  spot.current = flowing ? live : null;
  const st = useApi(() => api.gex(sym, sel, rng, walls, spot.current), [sym, sel, rng, walls]);
  const { reload } = st;
  useEffect(() => { if (flowing && live !== null) reload(); }, [flowing, live, reload]);
  return (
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
              <Segmented label="Strike range" value={rng} onChange={setRange} options={GEX_RANGES} />
            </label>
            <label className="field-inline">Walls
              <Segmented label="Walls" value={walls} onChange={setWalls} options={GEX_WALLS} />
            </label>
          </div>
        </Card>
        <ExpiryFetchStatus expiries={g.expiries} />
        <GexBody g={g} />
      </div>
    )}</Async>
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
