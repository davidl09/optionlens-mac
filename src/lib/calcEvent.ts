// The calculator's earnings wording (pure): the note above the payoff chart and the IVs a leg is valued with when
// they differ from its entered IV (the engine's earnings IV crush, CalcResult.event / CalcLeg.iv_eval / iv_expiry).
import type { CalcEvent, CalcLeg, EvHvBasis, EvVolBasis, VolMethod } from "../api/types";

/** The EV label (ev_hv: EV under the engine's volatility forecast): "EV (forecast + earnings)" when the engine added the
 *  implied earnings move to the forecast (ev_hv_basis "…+earnings"), else "EV (forecast)". Shared by the calculator and
 *  the trade-idea tables. */
export const EV_FORECAST = "EV (forecast)";
export const EV_FORECAST_EARNINGS = "EV (forecast + earnings)";
export const EV_EARNINGS_HINT = "plus the market-implied earnings move: the earnings react before expiry";
export const evLabel = (basis: EvHvBasis | null | undefined): string =>
  basis?.endsWith("+earnings") ? EV_FORECAST_EARNINGS : EV_FORECAST;

const METHOD_NOTE: Record<VolMethod, string | null> = {
  har_blend: null,
  vrp_iv: "implied vol less its usual premium (little price history)",
  reversion: "recent realized vol reverting to its 1-year norm (little history)",
  hv30: "last 30 days' realized vol (no forecast fitted yet)",
};

/** "forecast vol 21% (implied 18%, last 30 days 33%)", "+ earnings move" when added, and how the forecast was made when
 *  it is not the usual HAR / implied blend. null without a basis. */
export function volBasisText(b: EvVolBasis | null | undefined): string | null {
  if (!b || b.forecast_vol == null) return null;
  const ref = [b.iv != null ? `implied ${vol0(b.iv)}` : null, b.hv30 != null ? `last 30 days ${vol0(b.hv30)}` : null].filter(Boolean);
  const note = METHOD_NOTE[b.method];
  return `forecast vol ${vol0(b.forecast_vol)}${ref.length ? ` (${ref.join(", ")})` : ""}${b.earnings ? " + earnings move" : ""}${note ? ` · ${note}` : ""}`;
}

/** The EV cell's tooltip: "EV (forecast): forecast vol 21% (implied 18%, last 30 days 33%) to 2027-01-15 …". */
export function evTitle(basis: EvHvBasis | null | undefined, b: EvVolBasis | null | undefined): string {
  const text = volBasisText(b);
  const head = `${evLabel(basis)}: expected P/L at expiry if the stock moves with the forecast volatility (no drift)`;
  return `${head}${text ? ` — ${text}${b ? ` over ${b.horizon} days` : ""}` : ""}${basis?.endsWith("+earnings") ? `, ${EV_EARNINGS_HINT}` : ""}`;
}

const pct1 = (x: number) => `${(x * 100).toFixed(1)}%`;
const vol0 = (x: number) => `${Math.round(x * 100)}%`;

/** The IV after earnings of the latest-expiring leg the crush applies to (else the chain's ex-event IV). */
export function ivAfterEarnings(ev: CalcEvent, legs: CalcLeg[]): number | null {
  const crushed = legs.filter((l) => l.iv_base != null && l.expiry).sort((a, b) => (a.expiry! < b.expiry! ? 1 : -1));
  return crushed[0]?.iv_base ?? ev.base_iv;
}

/** "Earnings 2026-12-02 (implied move ±12.8%): IV crush modelled — back-month IV after earnings 42%" and the like. */
export function earningsNote(ev: CalcEvent, legs: CalcLeg[]): string {
  const head = `Earnings ${ev.earnings_date ?? ev.reaction_date}${ev.implied_move_pct != null ? ` (implied move ±${pct1(ev.implied_move_pct)})` : ""}`;
  if (ev.applied) {
    const after = ivAfterEarnings(ev, legs);
    return `${head}: IV crush modelled${after != null ? ` — back-month IV after earnings ${vol0(after)}` : ""}`;
  }
  if (ev.implied_move_pct != null) return `${head}: IV crush off — every leg keeps its IV through the report`;
  return `${head}: IV crush not modelled — ${ev.reason ?? "no estimate"}`;
}

const DIFF = 0.0005;   // 0.05 vol pt: below this the used IV is the entered one

/** "at 2026-12-04: 42.3%"-style notes for the dates a leg is valued at an IV other than its entered IV (+ shift). */
export function legIvNotes(leg: CalcLeg, ivShift: number, evalDate: string, expiryUsed: string | null): string[] {
  if (leg.kind !== "option" || leg.iv == null) return [];
  const entered = leg.iv + ivShift;
  const out: string[] = [];
  if (leg.iv_eval != null && Math.abs(leg.iv_eval - entered) > DIFF) out.push(`at ${evalDate}: ${pct1(leg.iv_eval)}`);
  if (leg.iv_expiry != null && Math.abs(leg.iv_expiry - entered) > DIFF && expiryUsed !== evalDate) out.push(`at ${expiryUsed ?? "expiry"}: ${pct1(leg.iv_expiry)}`);
  if (out.length && leg.base_floored) out.push("ex-earnings IV floored");
  return out;
}
