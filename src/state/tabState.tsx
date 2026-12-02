// The view state of a symbol tab's controls (docs/ticker-state.md): useTabState is the one hook every tab control
// keeps its value in; <TabView> names the tab its controls belong to.
import { createContext, createElement, Dispatch, ReactNode, SetStateAction, useState } from "react";

const TabCtx = createContext("");

/** The tab (route path) whose controls are inside. */
export function TabView({ tab, children }: { tab: string; children: ReactNode }) {
  return createElement(TabCtx.Provider, { value: tab }, children);
}

/** A tab control's value. `key` names it within its tab (null: a plain local value). */
export function useTabState<T>(key: string | null, initial: T | (() => T)): [T, Dispatch<SetStateAction<T>>] {
  void key;
  return useState<T>(initial);
}
