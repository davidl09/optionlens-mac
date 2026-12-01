// Every listed expiry (INTEGRATION.md §6 "Expiries", §7): the near ones are pills, the rest are in "More expiries"; an
// expiry without a stored chain is fetched on demand (its own refresh round: "Fetching chain…"), then shown. The
// calculator's expiry selects list them all and picking a far one loads its strikes.
import { expect, test } from "@playwright/test";
import { sse, STATUS } from "./mocks/live";
import { resetRefresh } from "./mocks/refresh";
import { setup } from "./mocks/stream";

test.beforeEach(() => resetRefresh({ state: "ok" }));   // Questrade connected: it delivers what it is asked for
test.afterEach(() => resetRefresh(null));

test("the chain lists every expiry; picking one not fetched yet fetches it, then shows its chain", async ({ page }) => {
  const live = await setup(page);
  live.serve(sse("status", STATUS.closed));
  const refreshes: string[] = [];
  page.on("request", (r) => { if (r.method() === "POST" && r.url().includes("/refresh")) refreshes.push(new URL(r.url()).search); });
  await page.goto("/s/AAPL/chain");
  const pills = page.locator('.pills[aria-label="Expiry"] button[role="tab"]');
  await expect(pills).toHaveCount(10);                                         // the near ones as pills
  await expect(pills.nth(9)).toHaveClass(/unstored/);                          // 2027-12-17: listed, not fetched yet
  const more = page.getByLabel("More expiries");
  await expect(more.locator("option")).toHaveText(["More expiries (3)…", /^Jan 21 ’28 · \d+d · not fetched$/, /^Jun 16 ’28 · \d+d · not fetched$/, /^Dec 15 ’28 · \d+d · not fetched$/]);
  await more.selectOption("2028-06-16");
  await expect(page.getByRole("status").filter({ hasText: "Jun 16 ’28: Fetching chain (Questrade)…" })).toBeVisible();
  await expect(page.getByText("Expiry", { exact: true }).locator("..")).toContainText("2026-11-20");   // still the shown expiry
  // delivered: the page reloads, the expiry is selected and its chain shown
  await expect(page).toHaveURL(/expiry=2028-06-16/);
  await expect(more).toHaveValue("2028-06-16");
  await expect(page.locator(".stat", { hasText: "Expiry" }).first()).toContainText("2028-06-16");
  await expect(page.locator("table.chain tbody tr").first()).toBeVisible();
  expect(refreshes).toContain("?expiry=2028-06-16");
  await expect(more.locator("option", { hasText: "Jun 16 ’28" })).not.toContainText("not fetched");
  // a pill not fetched yet: the same
  await pills.nth(9).click();
  await expect(page).toHaveURL(/expiry=2027-12-17/);
  await expect(pills.nth(9)).not.toHaveClass(/unstored/);
});

test("a link to an expiry not fetched yet fetches it in place of the view (or says why it cannot)", async ({ page }) => {
  const live = await setup(page);
  live.serve(sse("status", STATUS.closed));
  await page.goto("/s/AAPL/chain?expiry=2028-01-21");
  await expect(page.getByRole("status").filter({ hasText: "Fetching AAPL’s 2028-01-21 option chain (Questrade)…" })).toBeVisible();
  await expect(page.locator(".stat", { hasText: "Expiry" }).first()).toContainText("2028-01-21");   // delivered: shown
  resetRefresh(null);                                                         // no chain source connected
  await page.goto("/s/AAPL/skew?expiry=2028-12-15");
  await expect(page.getByText("No option chain stored for AAPL 2028-12-15 yet: no chain source connected.")).toBeVisible();
});

test("the calculator's expiry selects list every expiry; a far one is fetched and its strikes load", async ({ page }) => {
  const live = await setup(page);
  live.serve(sse("status", STATUS.closed));
  await page.goto("/s/AAPL/calculator");
  const base = page.getByLabel("Base expiry");
  await expect(base.locator("option")).toHaveCount(13);
  await expect(base.locator('option[value="2028-12-15"]')).toContainText("not fetched");
  await page.getByRole("button", { name: "+ Call" }).click();
  const legExpiry = page.locator(".legs-table tbody tr").first().getByLabel("Expiry");
  await legExpiry.selectOption("2028-12-15");
  await expect(page.getByRole("status").filter({ hasText: "Dec 15 ’28: Fetching chain (Questrade)…" })).toBeVisible();
  await expect(legExpiry).toHaveValue("2028-12-15");                         // moved once delivered
  const strike = page.locator(".legs-table tbody tr").first().getByLabel("Strike");
  await expect(strike.locator("option")).toHaveCount(33);                    // that expiry's listed strikes
  await expect(base.locator('option[value="2028-12-15"]')).not.toContainText("not fetched");
});
