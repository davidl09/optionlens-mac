// Dealer positioning beyond GEX (docs/INTEGRATION.md §5 "Dealer positioning"): the texts of the Gamma exposure tab's
// panels and of the chart's gamma levels (hedge flows, wall status and zones, the open interest's age and band, the
// sign model's shift, the next vol event) and the transition zone's geometry. Pure.
import type { Gex, GexCashout, GexEvent, GexFlows, GexSignModel, GexWallDetail, GexWallStatus, MacroEvent, SignalStat, SignalVerdict } from "../api/types";
import { daysBetween, nyClock, nyDate, shortDate } from "./dates";
import { fmt, fmtDateTime, moneyPrefix, type MoneyStyle, NULL_TEXT } from "./format";
import { strikeIndexOf } from "./gex";

const MINUS = "−";

/** A dealer hedge flow ($; + = dealers buy the underlying): "+$21.0M buy", "−$5.2M sell", "$0". */
export function flowText(flow: number | null, money?: MoneyStyle): string {
  if (flow === null) return NULL_TEXT;
  const bare = fmt(Math.abs(flow), "bigmoney", money);
  const prefix = moneyPrefix(money);
  const big = bare.startsWith(prefix) ? bare : `${prefix}${bare}`;   // a flow always names its currency ("$21.0M")
  if (Math.abs(flow) < 0.5) return big;
  return flow > 0 ? `+${big} buy` : `${MINUS}${big} sell`;
}

/** When a flow horizon ends, from `from`: "16:00", or "Mon 16:00" on another day. */
export function untilText(until: string, from: string): string {
  const c = nyClock(until);
  return nyDate(until) === nyDate(from) ? c.time : `${c.weekday} ${c.time}`;
}

/** "Charm flow to close: +$21.0M buy (until 16:00)". */
export function charmToCloseText(f: GexFlows["charm_to_close"], evaluatedAt: string, money?: MoneyStyle): string {
  return `Charm flow to close: ${flowText(f.flow, money)} (until ${untilText(f.until, evaluatedAt)})`;
}

/** The IV scenarios paired by size: an IV drop and the same rise per row (1, 5, 10 vol points), largest last. */
export function ivScenarioRows(vanna: GexFlows["vanna"]): { pts: number; drop: number | null; rise: number | null }[] {
  const at = (p: number) => vanna.find((v) => v.iv_change_pts === p)?.flow ?? null;
  const sizes = [...new Set(vanna.map((v) => Math.abs(v.iv_change_pts)))].sort((a, b) => a - b);
  return sizes.map((pts) => ({ pts, drop: at(-pts), rise: at(pts) }));
}

/** How each wall status reads: label, badge tone and what it means. */
export const WALL_STATUS: Record<GexWallStatus, { label: string; tone: "info" | "warn" | "pos" | "neg" | "neutral"; title: string }> = {
  approaching: { label: "approaching", tone: "warn", title: "Price is within 0.5% of the wall on its defended side and coming closer" },
  testing: { label: "testing", tone: "info", title: "Price is at the wall (within 0.10% of it, or a quarter strike step)" },
  held: { label: "held", tone: "pos", title: "The wall was tested today and price moved back at least 0.25% without a 1-minute close beyond it" },
  broken: { label: "broken", tone: "neg", title: "A 1-minute close went at least 0.10% beyond the wall today, and price has not come back to it" },
  away: { label: "away", tone: "neutral", title: "Price is not near the wall" },
};

/** What a wall does and what lies beyond it, compactly: "support · below: short gamma (faster moves)". */
export function zoneShort(side: "call" | "put", w: Pick<GexWallDetail, "beyond_regime">): string {
  const role = side === "call" ? "resistance" : "support";
  if (!w.beyond_regime) return role;
  const where = side === "call" ? "above" : "below";
  const regime = w.beyond_regime === "long_gamma" ? "long gamma (damped moves)" : "short gamma (faster moves)";
  return `${role} · ${where}: ${regime}`;
}

/** A wall's note on the chart: its status unless away, then its zone: "testing · support · below: short gamma (faster moves)". */
export function wallNote(side: "call" | "put", w: Pick<GexWallDetail, "status" | "beyond_regime">): string {
  return [...(w.status === "away" ? [] : [WALL_STATUS[w.status].label]), zoneShort(side, w)].join(" · ");
}

/** "+$18.58 (+8.0%)": a wall's distance from spot. */
export function distanceText(w: Pick<GexWallDetail, "distance" | "distance_pct">, money?: MoneyStyle): string {
  const sign = w.distance > 0 ? "+" : w.distance < 0 ? MINUS : "";
  return `${sign}${fmt(Math.abs(w.distance), "money", money)} (${fmt(w.distance_pct, "pct_signed")})`;
}

/** "12% of total GEX · moderate". */
export function strengthText(w: Pick<GexWallDetail, "strength" | "strength_bucket">): string {
  if (w.strength === null) return NULL_TEXT;
  return `${fmt(w.strength, "pct")} of total GEX${w.strength_bucket ? ` · ${w.strength_bucket}` : ""}`;
}

/** "71% held (n = 48, moderate walls)"; "collecting" until the signal log has walls of this strength (phase 2). */
/** "71.0% held (n = 48, moderate walls)"; pooled over every logged symbol says so; below min_n: "collecting: 7 of 20
 * tests". */
export function holdRateText(h: GexWallDetail["hold_rate"]): string {
  if (!h) return "collecting";
  const scope = h.scope === "pooled" ? ", all symbols" : "";
  if (h.rate === null) return `collecting: ${fmt(h.n, "int")} of ${fmt(h.min_n, "int")} tests (${h.strength_bucket} walls${scope})`;
  return `${fmt(h.rate, "pct")} held (n = ${fmt(h.n, "int")}, ${h.strength_bucket} walls${scope})`;
}

/** What the cash-out tracker's profit is measured from. */
export function cashoutBasisText(b: GexCashout["basis"]): string {
  if (b.kind === "session_snapshot" && b.at) return `Profit since this session's first logged chain (${fmtDateTime(b.at)})`;
  if (b.date) return `Profit since the ${shortDate(b.date)} close`;
  return "Profit since the previous close (not stored: no profit)";
}

const VERDICT_ORDER: Record<SignalVerdict, number> = { useful: 0, weak: 1, "no edge": 2, "insufficient data": 3 };
const SIGNAL_LABEL: Record<SignalStat["signal"], string> = {
  wall_hold: "Walls hold", flip_regime: "Bigger moves below the flip", charm_drift: "Charm flow → late-day drift", vanna_iv: "Vanna flow after IV moves",
  vol_forecast: "Volatility forecast vs HV30",
};

/** A scorecard row for the table: value / chance / interval formatted per metric (a rate as %, a volatility ratio as ×). */
export function scorecardRow(s: SignalStat): Record<string, string | number | null> {
  const v = (x: number | null) => (x === null ? null : s.metric === "vol_ratio" ? `${fmt(x, "num2")}×` : fmt(x, "pct"));
  return {
    signal: SIGNAL_LABEL[s.signal] ?? s.signal, symbol: s.symbol ?? "All symbols", strength: s.strength_bucket ?? "—",
    resolution: s.resolution, value: v(s.value), baseline: v(s.baseline),
    ci: s.ci ? `${v(s.ci[0])} – ${v(s.ci[1])}` : null, n: s.n, verdict: s.verdict, note: s.note,
  };
}

/** Useful signals first, then weak, no edge, insufficient data; pooled before per symbol. */
export function sortScorecard(rows: SignalStat[]): SignalStat[] {
  return [...rows].sort((a, b) => VERDICT_ORDER[a.verdict] - VERDICT_ORDER[b.verdict] || (a.symbol === null ? -1 : 0) - (b.symbol === null ? -1 : 0));
}

/** A level's [min, max] over the open interest's intraday band: "215 – 220"; "unchanged" when it does not move; null
 * when there is none. */
export function bandRangeText(range: [number, number] | null, kind: "num" | "num2" = "num"): string | null {
  if (!range) return null;
  const [lo, hi] = range;
  return lo === hi ? "unchanged" : `${fmt(lo, kind)} – ${fmt(hi, kind)}`;
}

/** The open interest's age: "OI: yesterday's close, 18 h old" (today's / yesterday's / a weekday's / a date's close). */
export function oiAgeText(oiAsof: string, hours: number, evaluatedAt: string): string {
  const day = nyDate(oiAsof);
  const gap = daysBetween(day, nyDate(evaluatedAt));
  const which = gap <= 0 ? "today's" : gap === 1 ? "yesterday's" : gap < 7 ? `${nyClock(oiAsof).weekday}'s` : `${shortDate(day)}`;
  return `OI: ${which} close, ${Math.round(hours)} h old`;
}

/** Open interest older than this (hours) is flagged: more than a weekend old. */
export const OI_STALE_HOURS = 72;

/** The active sign model's shift against naive: "vs naive: flip −2.80 · call wall +5 · put wall 0"; null for naive. */
export function modelShiftText(model: GexSignModel, shift: Gex["model_shift"]): string | null {
  if (model === "naive") return null;
  const one = (label: string, v: number | null, kind: "num" | "num2") => `${label} ${v === null ? "n/a" : `${v > 0 ? "+" : v < 0 ? MINUS : ""}${fmt(Math.abs(v), kind)}`}`;
  return `vs naive: ${[one("flip", shift.flip, "num2"), one("call wall", shift.call_wall, "num"), one("put wall", shift.put_wall, "num")].join(" · ")}`;
}

/** The flips of the expiry sets: "227.70 / 230.50 / 234.70" (near / week / all; "—" where a set has none). */
export function flipsText(f: Gex["flips"]): string {
  return [f.near, f.week, f.all].map((v) => fmt(v, "num2")).join(" / ");
}

/** The transition zone as a band to shade: [low, high], null without one or when it has no width. */
export function flipBand(zone: Gex["transition_zone"]): [number, number] | null {
  if (!zone) return null;
  const [lo, hi] = zone[0] <= zone[1] ? zone : [zone[1], zone[0]];
  return hi > lo ? [lo, hi] : null;
}

/** A price band on an ascending strike axis as fractional strike indexes (clamped to the axis); null when the band
 * lies wholly outside it. */
export function bandOnStrikes(strikes: number[], band: [number, number] | null): [number, number] | null {
  if (!band || !strikes.length) return null;
  if (band[1] < strikes[0] || band[0] > strikes[strikes.length - 1]) return null;
  return [strikeIndexOf(strikes, band[0]), strikeIndexOf(strikes, band[1])];
}

/** An event's time: "Wed Dec 16, 14:00 ET". */
export function eventTimeText(at: string): string {
  const c = nyClock(at);
  return `${c.weekday} ${shortDate(nyDate(at))}, ${c.time} ET`;
}

/** The event's implied move: "±1.2%"; null without an estimate. */
export function impliedMoveText(e: Pick<GexEvent, "implied_move">): string | null {
  return e.implied_move === null ? null : `±${fmt(e.implied_move, "pct")}`;
}

const MACRO_SHORT: Record<MacroEvent["kind"], string> = { fomc: "FOMC", cpi: "CPI" };

/** The next FOMC statement and CPI release at or after `now`, earliest first. */
export function nextMacroEvents(events: MacroEvent[], now: string): MacroEvent[] {
  const t = Date.parse(now);
  return (["fomc", "cpi"] as const)
    .flatMap((k) => events.filter((e) => e.kind === k && Date.parse(e.at) >= t).sort((a, b) => Date.parse(a.at) - Date.parse(b.at)).slice(0, 1))
    .sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
}

/** "FOMC Dec 16 14:00", "CPI Jan 13 08:30 (unconfirmed)". */
export function macroEventText(e: MacroEvent): string {
  return `${MACRO_SHORT[e.kind]} ${shortDate(nyDate(e.at))} ${nyClock(e.at).time}${e.confirmed ? "" : " (unconfirmed)"}`;
}

/** What a phase-2 statistic shows while it has no data yet: "Collecting since Dec 9" (when the answer says since when),
 * else "Collecting data". */
export function collectingText(x: { reason: string | null; since?: string | null }): string {
  if (!x.since) return "Collecting data";
  return `Collecting since ${shortDate(x.since.length === 10 ? x.since : nyDate(x.since))}`;
}

/** A price level of the chart's "Gamma levels": `label` names it ("Call wall 250"), `note` adds the wall's status and
 * zone ("testing · support · below: short gamma (faster moves)"). */
export interface GammaLevel { kind: "call" | "put" | "flip"; price: number; label: string; note: string | null; status?: string | null }

/** The call wall, put wall and gamma flip as price levels ("Call wall 250", "Put wall 215", "Flip 226.10"), each wall
 * with its note; a level the engine has no value for is left out. */
export function gammaLevels(g: Pick<Gex, "call_wall" | "put_wall" | "flip" | "walls_detail">): GammaLevel[] {
  const note = (side: "call" | "put") => { const w = g.walls_detail[side]; return w ? wallNote(side, w) : null; };
  const status = (side: "call" | "put") => { const w = g.walls_detail[side]; return w && w.status !== "away" ? WALL_STATUS[w.status].label : null; };
  return [
    ...(g.call_wall ? [{ kind: "call" as const, price: g.call_wall.strike, label: `Call wall ${fmt(g.call_wall.strike, "num")}`, note: note("call"), status: status("call") }] : []),
    ...(g.put_wall ? [{ kind: "put" as const, price: g.put_wall.strike, label: `Put wall ${fmt(g.put_wall.strike, "num")}`, note: note("put"), status: status("put") }] : []),
    ...(g.flip !== null ? [{ kind: "flip" as const, price: g.flip, label: `Flip ${fmt(g.flip, "num2")}`, note: null }] : []),
  ];
}

/** A level's short tag for the chart's label column: "Put wall 215 · testing" (the zone sentence is in the note under
 * the chart). */
export const levelTag = (l: GammaLevel): string => (l.status ? `${l.label} · ${l.status}` : l.label);

/** A level's full text: "Put wall 215 · support · below: short gamma (faster moves)". */
export const levelText = (l: GammaLevel): string => (l.note ? `${l.label} · ${l.note}` : l.label);

/** The transition zone on the chart: "Flip zone 226.10 – 228.40"; null without a band. */
export function flipZoneText(band: [number, number] | null): string | null {
  return band ? `Flip zone ${fmt(band[0], "num2")} – ${fmt(band[1], "num2")}` : null;
}
