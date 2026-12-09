// "Upcoming: FOMC Dec 16 14:00 · CPI Jan 13 08:30": the next scheduled US macro vol events (GET /api/market/events),
// on the market dashboard and the Gamma exposure tab. Nothing while loading or when none is ahead.
import { api } from "../api/client";
import { useApi } from "../api/useApi";
import { macroEventText, nextMacroEvents } from "../lib/dealer";

export function MacroStrip({ className = "" }: { className?: string }) {
  const st = useApi(() => api.macroEvents(), []);
  if (!st.data) return null;
  const next = nextMacroEvents(st.data.events, new Date().toISOString());
  if (!next.length) return null;
  return (
    <div className={`macro-strip small ${className}`} data-testid="macro-strip"
      title="The next FOMC statement (14:00 ET) and CPI release (08:30 ET) from the Federal Reserve's and BLS's schedules; dates not re-read from the official page are marked unconfirmed">
      <span className="muted">Upcoming:</span>{" "}
      {next.map((e, i) => (
        <span key={e.kind}>{i > 0 && " · "}<a href={e.source} target="_blank" rel="noreferrer noopener">{macroEventText(e)}</a></span>
      ))}
    </div>
  );
}
