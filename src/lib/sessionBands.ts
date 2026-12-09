// The sessions outside regular hours on an intraday chart: runs of bars the engine tags overnight / pre-market /
// after-hours (IntradayBar.session, the engine's analytics/sessions.py), which the chart lightly shades so regular hours
// stay identifiable. The renderer keeps no session hours of its own. Pure.
import type { BarSession } from "../api/types";
import type { Slot } from "./chartGaps";

/** What each session outside regular hours is called on the chart (tooltip, band label, legend note). */
export const SESSION_LABEL: Record<Exclude<BarSession, "regular">, string> = {
  overnight: "Overnight session", pre: "Pre-market", post: "After-hours",
};

/** Slots `from`..`to` (inclusive) are bars of one session outside regular hours. */
export interface SessionBand { from: number; to: number; session: Exclude<BarSession, "regular">; label: string }

/** A bar's session outside regular hours, or null (regular, or not tagged). */
export function offHours(session: BarSession | null | undefined): Exclude<BarSession, "regular"> | null {
  return session && session !== "regular" ? session : null;
}

/** The runs of consecutive bar slots in one session outside regular hours (a gap's slots end a run: gaps are shaded
 * on their own), in slot order. */
export function sessionBands(slots: readonly Slot[], bars: readonly { session?: BarSession | null }[]): SessionBand[] {
  const out: SessionBand[] = [];
  let run: SessionBand | null = null;
  slots.forEach((s, i) => {
    const kind = "bar" in s ? offHours(bars[s.bar]?.session) : null;
    if (run && kind === run.session) run.to = i;
    else if (kind) out.push(run = { from: i, to: i, session: kind, label: SESSION_LABEL[kind] });
    else run = null;
  });
  return out;
}

/** The sessions outside regular hours among `bars`, in the order of a trade date (for the chart's note). */
export function sessionsShown(bars: readonly { session?: BarSession | null }[]): Exclude<BarSession, "regular">[] {
  const seen = new Set(bars.map((b) => offHours(b.session)));
  return (["overnight", "pre", "post"] as const).filter((k) => seen.has(k));
}
