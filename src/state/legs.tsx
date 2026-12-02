// Calculator legs shared by one symbol's tabs (Chain, IV surface, Calculator), and handed over by a navigation
// ("Open in calculator": Portfolio positions, trade ideas, strategy screener rows) — replacing the legs, with an Undo.
import { createContext, ReactNode, useCallback, useContext, useMemo, useState } from "react";
import type { Leg, Right } from "../api/types";

interface LegsState {
  legs: Leg[]; setLegs: (legs: Leg[]) => void; addLeg: (leg: Leg) => void;
  /** Remove every leg of one option contract (the chain / surface toggle of a marked contract). */
  removeContract: (expiry: string, strike: number, right: Right) => void;
  /** Replace the legs with handed-over ones (a strategy opened in the calculator). */
  handOver: (legs: Leg[]) => void;
  /** The legs the last handover replaced (none: null), until undone, dismissed or the legs change otherwise. */
  replaced: Leg[] | null;
  undoHandover: () => void; dismissHandover: () => void;
}

const LegsCtx = createContext<LegsState | null>(null);

/** Calculator legs a navigation hands over to a symbol's pages (the location state). */
export interface SymbolNavState { legs?: Leg[] }

/** Where "Open in calculator" goes: the symbol's Calculator tab, handing `legs` over. */
export function calculatorLink(sym: string, legs: Leg[]): { to: string; state: SymbolNavState } {
  return { to: `/s/${encodeURIComponent(sym)}/calculator`, state: { legs } };
}

/** A row with structured legs (`leg_list`: trade ideas, strategy screener rows) as a link opening them in its symbol's
 *  calculator; null without legs (not clickable). */
export function openInCalculator(sym: string | null, legs: unknown): { to: string; state: SymbolNavState; title: string } | null {
  if (!sym || !Array.isArray(legs) || !legs.length) return null;
  return { ...calculatorLink(sym, legs as Leg[]), title: "Open in calculator" };
}

interface Held { legs: Leg[]; replaced: Leg[] | null }

/** A handover replaces the legs; the previous ones stay restorable (Undo) when there were any. */
export function handOverLegs(cur: Held, legs: Leg[]): Held {
  return { legs, replaced: cur.legs.length ? cur.legs : null };
}

export function LegsProvider({ children }: { children: ReactNode }) {
  const [held, setHeld] = useState<Held>({ legs: [], replaced: null });
  const setLegs = useCallback((legs: Leg[]) => setHeld({ legs, replaced: null }), []);
  const addLeg = useCallback((leg: Leg) => setHeld((h) => ({ legs: [...h.legs, leg], replaced: null })), []);
  const removeContract = useCallback((expiry: string, strike: number, right: Right) =>
    setHeld((h) => ({ legs: withoutContract(h.legs, contractKey(expiry, strike, right)), replaced: null })), []);
  const handOver = useCallback((legs: Leg[]) => setHeld((h) => handOverLegs(h, legs)), []);
  const undoHandover = useCallback(() => setHeld((h) => ({ legs: h.replaced ?? h.legs, replaced: null })), []);
  const dismissHandover = useCallback(() => setHeld((h) => ({ ...h, replaced: null })), []);
  const value = useMemo(() => ({ legs: held.legs, replaced: held.replaced, setLegs, addLeg, removeContract, handOver, undoHandover, dismissHandover }),
    [held, setLegs, addLeg, removeContract, handOver, undoHandover, dismissHandover]);
  return <LegsCtx.Provider value={value}>{children}</LegsCtx.Provider>;
}

export function useLegs(): LegsState {
  const v = useContext(LegsCtx);
  if (!v) throw new Error("useLegs must be used inside LegsProvider");
  return v;
}

/** One option contract's key in `heldQty` (expiry, strike, right). */
export function contractKey(expiry: string, strike: number, right: Right): string {
  return `${expiry}|${strike}|${right}`;
}

/** `legs` without the option legs of the contract `key` (contractKey). */
export function withoutContract(legs: Leg[], key: string): Leg[] {
  return legs.filter((l) => l.kind !== "option" || !l.expiry || l.strike == null || !l.right || contractKey(l.expiry, l.strike, l.right) !== key);
}

/** Net quantity per option contract over the legs (buys positive, sells negative); contracts netting to 0 left out. */
export function heldQty(legs: Leg[]): Map<string, number> {
  const out = new Map<string, number>();
  for (const l of legs) {
    if (l.kind !== "option" || !l.expiry || l.strike == null || !l.right) continue;
    const k = contractKey(l.expiry, l.strike, l.right);
    const q = (out.get(k) ?? 0) + l.qty;
    if (q === 0) out.delete(k); else out.set(k, q);
  }
  return out;
}

export function describeLeg(l: Leg): string {
  const q = l.qty > 0 ? `+${l.qty}` : String(l.qty);
  return l.kind === "stock" ? `${q} shares` : `${q} ${l.right} ${l.strike} ${l.expiry}`;
}
