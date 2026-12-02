// A mocked engine for a page (every /api request answered by the shared mocks, index.ts) with the clock pinned to the
// mocks' "now". Returns the page errors and unmocked requests seen (a test expects none).
import type { Page } from "@playwright/test";
import { handle } from "./index";
import { NOW } from "./gen";

export async function mockEngine(page: Page): Promise<string[]> {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.clock.setFixedTime(new Date(NOW));
  await page.route("**/api/**", async (route) => {
    const req = route.request();
    let body: unknown = null;
    try { body = req.postDataJSON(); } catch { body = null; }
    const res = handle(req.method(), new URL(req.url()), body);
    if (!res) { errors.push(`unmocked ${req.url()}`); await route.fulfill({ status: 501, json: { detail: "not mocked" } }); return; }
    await route.fulfill(res.text !== undefined ? { status: res.status, body: res.text, contentType: res.contentType } : { status: res.status, json: res.body });
  });
  return errors;
}
