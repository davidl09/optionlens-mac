// Startup benchmark against the mocked engine (PERF=1 to run; skipped otherwise): for a few entry pages, the JS the
// window loads before the page shows its first card, and the time until then, at a 4× CPU slowdown (a slower Mac;
// differences show more clearly). Prints one line per page: median of RUNS loads in fresh pages.
import { expect, test } from "@playwright/test";
import { sse, STATUS } from "./mocks/live";
import { setup } from "./mocks/stream";

const RUNS = 5;
const PAGES = ["/", "/s/AAPL/summary", "/s/AAPL/chart?range=1d", "/s/AAPL/chain", "/s/AAPL/gex", "/settings"];
const median = (xs: number[]) => [...xs].sort((a, b) => a - b)[Math.floor(xs.length / 2)];

test("startup: JS loaded and time to the first card", async ({ browser }) => {
  test.skip(!process.env.PERF, "PERF not set");
  test.setTimeout(300_000);
  for (const path of PAGES) {
    const ms: number[] = [], kb: number[] = [], heap: number[] = [];
    for (let i = 0; i < RUNS; i++) {
      const page = await browser.newPage();
      const cdp = await page.context().newCDPSession(page);
      await cdp.send("Emulation.setCPUThrottlingRate", { rate: 4 });
      await cdp.send("Performance.enable");
      const live = await setup(page);
      live.serve(sse("status", STATUS.closed));
      await page.goto(path);
      await expect(page.locator("main :is(.card, h1, h2)").first()).toBeVisible({ timeout: 30_000 });
      ms.push(await page.evaluate(() => performance.now()));
      const bytes = await page.evaluate(() => performance.getEntriesByType("resource")
        .filter((e) => (e as PerformanceResourceTiming).initiatorType === "script" || e.name.endsWith(".js"))
        .reduce((s, e) => s + (e as PerformanceResourceTiming).decodedBodySize, 0));
      const m = await cdp.send("Performance.getMetrics");
      heap.push((m.metrics.find((x) => x.name === "JSHeapUsedSize")?.value ?? 0) / 1e6);
      kb.push(bytes / 1024);
      expect(live.errors).toEqual([]);
      await page.close();
    }
    console.log(`PERF ${path.padEnd(24)} first card ${median(ms).toFixed(0).padStart(5)} ms · JS ${median(kb).toFixed(0).padStart(5)} KB · heap ${median(heap).toFixed(1)} MB`);
  }
});
