// GET /gex kept live: while quotes flow, the walls and the flip are recomputed at the live price (gammas move with spot
// and time; OI is daily), at most every LIVE_EVERY_MS. The request reads the newest price from a ref and re-runs
// quietly, so the view does not dim on every tick. Used by the Gamma exposure tab and the price chart's gamma overlays.
// The tab's heavier, slower-moving parts (the cash-out list, the gamma clock) are separate requests refreshed every
// PART_EVERY_MS while quotes flow (useLiveGexPart).
import { type DependencyList, useEffect, useRef } from "react";
import { api } from "../../api/client";
import type { Gex } from "../../api/types";
import { type ApiState, useApi } from "../../api/useApi";
import type { GexSettings } from "../../lib/gex";
import { isFlowing, useLive, useLiveInterval, useLiveQuote, useLiveStatus, useThrottled } from "../../live";

const LIVE_EVERY_MS = 5000;
export const PART_EVERY_MS = 60_000;

/** The live price (throttled to LIVE_EVERY_MS) in a ref while quotes flow (null otherwise), and whether they flow. */
function useLiveSpot(sym: string) {
  useLive({ symbols: [sym] });
  const flowing = isFlowing(useLiveStatus());
  const live = useThrottled(useLiveQuote(sym)?.price ?? null, LIVE_EVERY_MS);
  const spot = useRef<number | null>(null);
  spot.current = flowing ? live : null;
  return { spot, flowing, live };
}

/** `settings` null: not loaded (no request). */
export function useLiveGex(sym: string, settings: GexSettings | null): ApiState<Gex> {
  const { spot, flowing, live } = useLiveSpot(sym);
  const on = settings !== null;
  const { expiries, range, walls, sign_model } = settings ?? { expiries: "", range: null, walls: null, sign_model: null };
  const st = useApi(settings ? () => api.gex(sym, settings.expiries, settings.range, settings.walls, spot.current, settings.sign_model) : null,
    [sym, expiries, range, walls, sign_model, on]);
  const { reload } = st;
  useEffect(() => { if (on && flowing && live !== null) reload(); }, [on, flowing, live, reload]);
  return st;
}

/** A GEX request taking the live spot (`fetch(spot)`), refreshed quietly every PART_EVERY_MS while quotes flow. */
export function useLiveGexPart<T>(sym: string, fetch: (spot: number | null) => Promise<T>, deps: DependencyList): ApiState<T> {
  const { spot } = useLiveSpot(sym);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const st = useApi(() => fetch(spot.current), [sym, ...deps]);
  useLiveInterval(st.reload, PART_EVERY_MS);
  return st;
}
