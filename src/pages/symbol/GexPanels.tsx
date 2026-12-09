// The Gamma exposure tab's dealer-positioning panels over GET /gex: wall status, vanna & charm with their hedge flows,
// and the next vol event (docs/INTEGRATION.md §5 "Dealer positioning").
import type { Gex, GexEvent, GexWallDetail } from "../../api/types";
import { StrikeValueChart } from "../../components/charts/GexChart";
import { MacroStrip } from "../../components/MacroStrip";
import { MoneyText, useMoney } from "../../components/Money";
import { Sparkline } from "../../components/Sparkline";
import { StatGrid, StatValue } from "../../components/StatGrid";
import { Card, Empty, Segmented } from "../../components/ui";
import { bandRangeText, charmToCloseText, distanceText, eventTimeText, flipBand, flowText, holdRateText, impliedMoveText, ivScenarioRows,
  strengthText, WALL_STATUS, zoneShort } from "../../lib/dealer";
import { fmt } from "../../lib/format";
import { useTabState } from "../../state/tabState";
import { shortDate } from "./shared";

export function WallStatusChip({ wall }: { wall: Pick<GexWallDetail, "status"> }) {
  const s = WALL_STATUS[wall.status];
  return <span className={`badge ${s.tone} wall-status`} title={s.title}>{s.label}</span>;
}

/** Per wall: strike, distance, strength, status, zone, historical hold rate and the strike's range over the OI band. */
export function WallStatusPanel({ g }: { g: Gex }) {
  const money = useMoney();
  const rows: { side: "call" | "put"; label: string; w: GexWallDetail | null; range: [number, number] | null }[] = [
    { side: "call", label: "Call wall", w: g.walls_detail.call, range: g.oi_band.call_wall_range },
    { side: "put", label: "Put wall", w: g.walls_detail.put, range: g.oi_band.put_wall_range },
  ];
  return (
    <Card title="Wall status" subtitle={g.walls_detail.bars ? `from ${fmt(g.walls_detail.bars, "int")} one-minute bars today` : "no one-minute bars today yet: status from the spot only"}>
      <div className="dt-scroll">
        <table className="dt wall-table" data-testid="wall-status">
          <thead><tr>
            <th>Wall</th><th className="num">Strike</th><th className="num">Distance</th><th>Strength</th><th>Status</th><th>Zone</th>
            <th title="How often walls of this strength bucket held in the logged history (n = walls seen)">Hold rate</th>
            <th title="The wall's strike with every contract's open interest at the low / high end of its intraday band (OI ∓ today's volume)">With today's volume</th>
          </tr></thead>
          <tbody>
            {rows.map(({ side, label, w, range }) => (
              <tr key={side} data-wall={side}>
                <td>{label}</td>
                {w ? (
                  <>
                    <td className="num"><MoneyText value={w.strike} /></td>
                    <td className="num">{distanceText(w, money)}</td>
                    <td>{strengthText(w)}</td>
                    <td><WallStatusChip wall={w} /></td>
                    <td className="wrap-cell" title={w.zone}>{zoneShort(side, w)}</td>
                    <td className={w.hold_rate ? "" : "muted"}>{holdRateText(w.hold_rate)}</td>
                    <td>{bandRangeText(range) ?? "—"}</td>
                  </>
                ) : <td colSpan={7} className="muted">No open interest with gamma on this side.</td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="chart-note muted small">
        Status from today's regular-session one-minute closes: <b>approaching</b> within 0.5% on the defended side, <b>testing</b> at the wall,
        {" "}<b>held</b> tested then turned back, <b>broken</b> a close beyond it. The zone says what dealers' hedging does past the wall.
      </div>
    </Card>
  );
}

type Greek = "vanna" | "charm";
const GREEKS: { value: Greek; label: string; title: string }[] = [
  { value: "vanna", label: "Vanna", title: "Change of dealers' $-delta for a 1 vol-point IV drop, by strike" },
  { value: "charm", label: "Charm", title: "Change of dealers' $-delta per calendar hour passing, by strike" },
];

/** Vanna and charm by strike, their totals and the hedge flows they imply: charm into the close, IV drops and rises. */
export function FlowsPanel({ g }: { g: Gex }) {
  const money = useMoney();
  const [greek, setGreek] = useTabState<Greek>("flowGreek", "vanna");
  const ks = g.strikes.map((s) => s.strike);
  const values = g.strikes.map((s) => (greek === "vanna" ? s.net_vanna : s.net_charm));
  const charm = g.flows.charm_to_close;
  const band = flipBand(g.transition_zone);
  return (
    <Card title="Vanna & charm" subtitle="hedge flows: + buy = dealers buy the underlying, − sell = they sell it"
      actions={<Segmented label="By strike" value={greek} onChange={setGreek} options={GREEKS} />}>
      <StatGrid items={[
        { label: "Vanna exposure", node: <StatValue value={g.vanna.total} kind="bigmoney" signed />, sub: "dealers' $-delta per 1 pt IV drop",
          title: "Total change of dealers' $-delta if every IV drops 1 vol point (to stay hedged they then sell a positive change, buy a negative one)" },
        { label: "Charm exposure", node: <StatValue value={g.charm.total_per_hour} kind="bigmoney" signed />, sub: "dealers' $-delta per hour",
          title: "Total change of dealers' $-delta per calendar hour passing, spot and IVs held" },
      ]} />
      <p className="charm-line" title="The dealers' hedge flow from now to the regular close from time decay alone (spot and IVs held); the line is its cumulative path">
        <span data-testid="charm-to-close">{charmToCloseText(charm, g.evaluated_at, money)}</span>
        {" "}<Sparkline values={charm.path.map((x) => x.flow)} width={120} height={22} />
      </p>
      <div className="grid-2">
        <div>
          {g.strikes.length
            ? <StrikeValueChart strikes={ks} values={values} name={greek === "vanna" ? "Vanna" : "Charm"} spot={g.spot} flip={g.flip} band={band}
                valueText={(v) => fmt(v, "bigmoney", money)} ariaLabel={`${greek === "vanna" ? "Vanna" : "Charm"} exposure by strike`} />
            : <Empty>No open interest on the selected expiries within this strike range.</Empty>}
        </div>
        <div>
          <table className="dt iv-scenarios" data-testid="iv-scenarios">
            <thead><tr><th>IV change (every contract)</th><th className="num">If IV drops</th><th className="num">If IV rises</th></tr></thead>
            <tbody>
              {ivScenarioRows(g.flows.vanna).map((r) => (
                <tr key={r.pts}>
                  <td>{r.pts} vol {r.pts === 1 ? "point" : "points"}</td>
                  <td className={`num ${(r.drop ?? 0) >= 0 ? "pos" : "neg"}`}>{flowText(r.drop, money)}</td>
                  <td className={`num ${(r.rise ?? 0) >= 0 ? "pos" : "neg"}`}>{flowText(r.rise, money)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="chart-note muted small">An instant IV change on every contract (full repricing), spot held: the shares dealers buy or sell to stay hedged.</div>
          <EventCard event={g.event} />
          <MacroStrip />
        </div>
      </div>
    </Card>
  );
}

/** The next scheduled vol event (FOMC / CPI for index and ETF symbols, earnings for stocks): when, the implied move,
 * the IV drop per expiry and the vanna flow when its premium leaves the IVs. */
export function EventCard({ event: e }: { event: GexEvent | null }) {
  const money = useMoney();
  if (!e) return null;
  const move = impliedMoveText(e);
  return (
    <div className="event-card" data-testid="event-card">
      <div className="event-head">
        <b>{e.name}</b> · {eventTimeText(e.at)}
        {!e.confirmed && <span className="badge warn" title="This date has not been re-read from the official schedule">unconfirmed date</span>}
      </div>
      {e.reason && move === null ? <div className="muted small">No estimate: {e.reason}</div> : (
        <>
          <div className="small">
            Implied move <b>{move ?? "—"}</b>
            {" "}· vanna flow when its premium leaves the IVs: <b className={(e.vanna_flow ?? 0) >= 0 ? "pos" : "neg"}>{flowText(e.vanna_flow, money)}</b>
          </div>
          {e.iv_drop.length > 0 && (
            <table className="dt event-ivs">
              <thead><tr><th>Expiry</th><th className="num">ATM IV now</th><th className="num">After</th><th className="num">Drop</th></tr></thead>
              <tbody>
                {e.iv_drop.map((d) => (
                  <tr key={d.expiry}>
                    <td>{shortDate(d.expiry)}</td><td className="num">{fmt(d.atm_iv, "vol")}</td><td className="num">{fmt(d.iv_after, "vol")}</td>
                    <td className="num">{d.drop_pts > 0 ? "−" : "+"}{Math.abs(d.drop_pts).toFixed(1)} pts</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </>
      )}
    </div>
  );
}
