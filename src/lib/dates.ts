// Date helpers for ISO "YYYY-MM-DD" strings (America/New_York calendar).
import { MONTHS } from "./format";

const NY_DATE = new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit" });

export function todayNY(): string {
  return NY_DATE.format(new Date());
}

export function addDays(iso: string, days: number): string {
  const d = new Date(`${iso}T12:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

export function daysBetween(a: string, b: string): number {
  return Math.round((Date.parse(`${b}T12:00:00Z`) - Date.parse(`${a}T12:00:00Z`)) / 86_400_000);
}

const NY_CLOCK = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false });

/** The New York calendar date ("YYYY-MM-DD") of an instant. */
export function nyDate(iso: string): string {
  return NY_DATE.format(new Date(iso));
}

/** The New York wall-clock time ("14:00") and short weekday ("Wed") of an instant. */
export function nyClock(iso: string): { time: string; weekday: string } {
  const parts = Object.fromEntries(NY_CLOCK.formatToParts(new Date(iso)).map((p) => [p.type, p.value]));
  return { time: `${parts.hour === "24" ? "00" : parts.hour}:${parts.minute}`, weekday: parts.weekday };
}

/** "Dec 16" ("Jan 15 ’27" outside the current year) of an ISO date. */
export function shortDate(iso: string): string {
  const [y, m, d] = iso.split("-");
  return `${MONTHS[Number(m) - 1]} ${Number(d)}${y !== String(new Date().getFullYear()) ? ` ’${y.slice(2)}` : ""}`;
}
