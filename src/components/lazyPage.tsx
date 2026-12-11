// Pages loaded on first visit (their own chunks, with the chart library where they draw charts), so the window starts
// with the app shell and the page it opens only.
import { type ComponentType, lazy, type LazyExoticComponent, type ReactNode, Suspense } from "react";
import { Spinner } from "./ui";

/** `name` (a named export) of the module `load` imports, as a lazily loaded component. */
export function lazyNamed<M, K extends keyof M>(load: () => Promise<M>, name: K): LazyExoticComponent<ComponentType> {
  return lazy(() => load().then((m) => ({ default: m[name] as unknown as ComponentType })));
}

/** A spinner while a lazily loaded page's chunk arrives. */
export function PageSuspense({ children }: { children: ReactNode }) {
  return <Suspense fallback={<Spinner />}>{children}</Suspense>;
}
