// GET /gex kept live: while quotes flow, the walls and the flip are recomputed at the live price (gammas move with spot
// and time; OI is daily), at most every LIVE_EVERY_MS. The request reads the newest price from a ref and re-runs
// quietly, so the view does not dim on every tick. Used by the Gamma exposure tab and the price chart's gamma overlays.
import { useEffect, useRef } from "react";
import { api } from "../../api/client";
import type { Gex } from "../../api/types";
import { type ApiState, useApi } from "../../api/useApi";
import type { GexSettings } from "../../lib/gex";
import { isFlowing, useLive, useLiveQuote, useLiveStatus, useThrottled } from "../../live";

const LIVE_EVERY_MS = 5000;

/** `settings` null: not loaded (no request). */
export function useLiveGex(sym: string, settings: GexSettings | null): ApiState<Gex> {
  useLive({ symbols: [sym] });
  const flowing = isFlowing(useLiveStatus());
  const live = useThrottled(useLiveQuote(sym)?.price ?? null, LIVE_EVERY_MS);
  const spot = useRef<number | null>(null);
  spot.current = flowing ? live : null;
  const on = settings !== null;
  const { expiries, range, walls } = settings ?? { expiries: "", range: null, walls: null };
  const st = useApi(settings ? () => api.gex(sym, settings.expiries, settings.range, settings.walls, spot.current) : null, [sym, expiries, range, walls, on]);
  const { reload } = st;
  useEffect(() => { if (on && flowing && live !== null) reload(); }, [on, flowing, live, reload]);
  return st;
}
