// Per-ticker view state (docs/ticker-state.md): what each symbol tab's controls are set to, kept while the user stays
// on the symbol. One ViewMemory per symbol (<SymbolViewState> in SymbolLayout, keyed by the symbol: another symbol, or
// leaving the symbol pages, starts fresh; nothing is persisted). A tab reaches it two ways:
//  - useTabState(key, initial): a control's value (a toggle, a table's sort / filters / columns, a slider);
//  - its URL query (useQueryValue: chart range, chain expiry, GEX expiries…): <TabView> remembers the tab's query
//    string and, when the tab is opened without one (sub-nav, "Open calculator →"), restores it before the tab mounts,
//    so the tab fetches once, with the restored values.
import { createContext, createElement, Dispatch, ReactNode, SetStateAction, useContext, useEffect, useRef, useState } from "react";
import { Navigate, useLocation } from "react-router-dom";

/** The remembered values of one symbol's tabs: `tab:key` for a control, `tab?` for a tab's query string. */
export class ViewMemory {
  private values = new Map<string, unknown>();
  has(key: string): boolean { return this.values.has(key); }
  get<T>(key: string): T | undefined { return this.values.get(key) as T | undefined; }
  set(key: string, value: unknown): void { this.values.set(key, value); }
}

export const controlKey = (tab: string, key: string) => `${tab}:${key}`;
const searchKey = (tab: string) => `${tab}?`;

/** The query string a tab opened with `search` restores: its remembered one when opened without any, else null. */
export function searchToRestore(memory: ViewMemory, tab: string, search: string): string | null {
  if (search && search !== "?") return null;
  return memory.get<string>(searchKey(tab)) || null;
}

/** Remember a tab's query string (an empty one too: the user reset the controls to their defaults). */
export function rememberSearch(memory: ViewMemory, tab: string, search: string): void {
  memory.set(searchKey(tab), search === "?" ? "" : search);
}

/** Another tab's remembered query string ("" when none): e.g. the chart reads the Gamma exposure tab's settings. */
export function rememberedSearch(memory: ViewMemory | null, tab: string): string {
  return memory?.get<string>(searchKey(tab)) ?? "";
}

/** A control's starting value: the remembered one, else `initial`. */
export function initialValue<T>(memory: ViewMemory | null, key: string | null, initial: T | (() => T)): T {
  if (memory && key !== null && memory.has(key)) return memory.get<T>(key) as T;
  return typeof initial === "function" ? (initial as () => T)() : initial;
}

const MemoryCtx = createContext<ViewMemory | null>(null);
const TabCtx = createContext("");

/** One symbol's view memory (mount keyed by the symbol). */
export function SymbolViewState({ children }: { children: ReactNode }) {
  const [memory] = useState(() => new ViewMemory());
  return createElement(MemoryCtx.Provider, { value: memory }, children);
}

/** A tab's controls (mount keyed by the tab): restores the tab's remembered query string, then remembers it. */
export function TabView({ tab, children }: { tab: string; children: ReactNode }) {
  const memory = useContext(MemoryCtx);
  const loc = useLocation();
  const [restore] = useState(() => (memory ? searchToRestore(memory, tab, loc.search) : null));   // decided on opening
  const restored = useRef(restore === null);
  if (!restored.current && loc.search === restore) restored.current = true;
  useEffect(() => { if (memory && restored.current) rememberSearch(memory, tab, loc.search); }, [memory, tab, loc.search]);
  if (!restored.current) return createElement(Navigate, { replace: true, to: { pathname: loc.pathname, search: restore! }, state: loc.state });
  return createElement(TabCtx.Provider, { value: tab }, children);
}

/** A tab control's value, kept for as long as the user stays on the symbol. `key` names it within its tab (null: a
 *  plain local value); outside a symbol's pages it is local state. */
export function useTabState<T>(key: string | null, initial: T | (() => T)): [T, Dispatch<SetStateAction<T>>] {
  const memory = useContext(MemoryCtx);
  const tab = useContext(TabCtx);
  const k = memory && key !== null ? controlKey(tab, key) : null;
  const [value, setValue] = useState<T>(() => initialValue(memory, k, initial));
  useEffect(() => { if (memory && k !== null) memory.set(k, value); }, [memory, k, value]);
  return [value, setValue];
}

/** The remembered query string of another tab of this symbol ("" when none, or outside a symbol's pages). */
export function useTabQuery(tab: string): string {
  return rememberedSearch(useContext(MemoryCtx), tab);
}
