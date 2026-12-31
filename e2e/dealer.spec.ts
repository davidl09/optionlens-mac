// Dealer positioning on the Gamma exposure tab (docs/INTEGRATION.md §5 "Dealer positioning") against a mocked engine
// pinned to the mocks' now (2026-11-19 15:45 ET): the header (filters, the open interest's age, evaluated-at), wall
// status, the flip band, the sign-model switch (refetching every part), vanna & charm flows, the event card and the
// macro strip, the gamma clock, the cash-out tracker (a row opens the calculator), the signal scorecard page and the
// one-minute refresh of the clock and the cash-out list while quotes flow. DEALER_SHOTS=<dir> also saves screenshots of
// the tab in dark and light.
import { expect, type Page, test } from "@playwright/test";
import { mockEngine } from "./mocks/engine";
import { sse, STATUS } from "./mocks/live";
import { setup } from "./mocks/stream";
import { gex as gexMock } from "./mocks/symbol";

const sub = (page: Page, label: string) => page.getByRole("navigation", { name: /sections$/ }).getByRole("link", { name: label, exact: true }).click();
const card = (page: Page, title: string) => page.locator(".card", { has: page.locator(".card-head h3", { hasText: new RegExp(`^${title}$`) }) });

function requests(page: Page, part: string): string[] {
  const out: string[] = [];
  page.on("request", (r) => { const u = new URL(r.url()); if (u.pathname.endsWith(part)) out.push(u.search); });
  return out;
}

test("the header names the filters, the open interest's age and when the figures are evaluated", async ({ page }) => {
  const errors = await mockEngine(page);
  await page.goto("/s/AAPL/gex");
  const head = page.getByTestId("gex-header");
  await expect(head).toContainText("All expiries · strikes ±15% · walls support / resistance · sign model naive (8 expiries)");
  await expect(page.getByTestId("oi-age")).toHaveText("OI: yesterday's close, 23 h old");
  await expect(page.getByTestId("oi-age")).toHaveClass(/neutral/);
  await expect(head).toContainText("evaluated 2026-11-19 15:45 ET at $231.42");
  await expect(page.getByTestId("model-shift")).toHaveCount(0);                     // naive: no shift to state
  await expect(page.getByTestId("gex-flips")).toHaveText("228.40 / 227.20 / 226.10");
  await expect(page.locator(".stat", { hasText: "Flip band" })).toContainText("0–1 DTE / week / all · transition zone 226.10 – 228.40");
  await expect(page.locator(".stat", { hasText: "Gamma flip" })).toContainText("with today's volume 224.90 – 227.30");
  await expect(card(page, "GEX by strike")).toContainText("The shaded band is the flips' transition zone.");
  expect(errors).toEqual([]);
});

test("wall status: strike, distance, strength, status, zone, hold rate (collecting until logged) and the OI band", async ({ page }) => {
  const errors = await mockEngine(page);
  await page.goto("/s/AAPL/gex");
  const call = page.getByTestId("wall-status").locator("tr[data-wall=call]");
  const put = page.getByTestId("wall-status").locator("tr[data-wall=put]");
  await expect(call).toContainText("Call wall$250.00+$18.58 (+8.03%)12.0% of total GEX · moderateawayresistance · above: long gamma (damped moves)collectingunchanged");
  await expect(put).toContainText("Put wall$215.00−$16.42 (-7.09%)9.00% of total GEX · moderateawaysupport · below: short gamma (faster moves)collecting215 – 220");
  await expect(card(page, "Wall status")).toContainText("no one-minute bars today yet");

  await page.goto("/s/SPY/gex");
  await expect(page.getByTestId("wall-status").locator("tr[data-wall=put] .wall-status")).toHaveText("testing");
  await expect(page.getByTestId("wall-status").locator("tr[data-wall=put] .wall-status")).toHaveClass(/info/);
  await expect(page.getByTestId("wall-status").locator("tr[data-wall=call] .wall-status")).toHaveText("approaching");
  await expect(page.getByTestId("wall-status").locator("tr[data-wall=call]")).toContainText("71.0% held (n = 48, moderate walls)");
  await expect(card(page, "Wall status")).toContainText("from 352 one-minute bars today");
  await expect(page.locator(".stat", { hasText: "Put wall" }).locator(".wall-status")).toHaveText("testing");   // chip beside the stat too
  expect(errors).toEqual([]);
});

test("the sign-model switch refetches every part with the model, states its shift and stays per ticker", async ({ page }) => {
  const errors = await mockEngine(page);
  const gex = requests(page, "/gex"), cash = requests(page, "/gex/cashout"), clock = requests(page, "/gex/clock");
  await page.goto("/s/AAPL/gex");
  await expect(page.getByTestId("gex-flip")).toHaveText("$226.10");
  await expect.poll(() => [gex.at(-1), cash.at(-1), clock.at(-1)]).toEqual([
    "?expiries=all&range=15&walls=sides&sign_model=naive", "?expiries=all&n=10&sign_model=naive", "?expiries=near&sign_model=naive",   // the clock: 0–1 DTE when the tab shows all
  ]);

  await page.getByRole("radiogroup", { name: "Sign model" }).getByRole("radio", { name: "OTM buyers" }).click();
  await expect(page).toHaveURL(/sign_model=otm_customer/);
  await expect(page.getByTestId("model-shift")).toHaveText("vs naive: flip −2.80 · call wall +5 · put wall 0");
  await expect(page.getByTestId("flow-coverage")).toHaveCount(0);                    // only the flow model has one
  await expect(page.getByTestId("gex-flip")).toHaveText("$223.30");
  await expect(page.getByTestId("gex-header")).toContainText("sign model otm buyers");
  await expect(card(page, "GEX by strike")).toContainText('Estimate with the "OTM buyers" sign model');
  await expect.poll(() => [gex.at(-1), cash.at(-1), clock.at(-1)]).toEqual([
    "?expiries=all&range=15&walls=sides&sign_model=otm_customer",
    "?expiries=all&n=10&sign_model=otm_customer",
    "?expiries=near&sign_model=otm_customer",
  ]);

  await sub(page, "Chain");
  await sub(page, "Gamma exposure");
  await expect(page).toHaveURL(/sign_model=otm_customer/);                         // remembered for the ticker
  await expect(page.getByRole("radiogroup", { name: "Sign model" }).getByRole("radio", { name: "OTM buyers" })).toHaveAttribute("aria-checked", "true");
  await page.goto("/s/MSFT/gex");
  await expect(page.getByRole("radiogroup", { name: "Sign model" }).getByRole("radio", { name: "Covered calls" })).toHaveAttribute("aria-checked", "false");
  await expect(page.getByTestId("model-shift")).toHaveCount(0);                     // another ticker starts naive

  // the measured-flow model says how much of the open interest it measured
  await page.getByRole("radiogroup", { name: "Sign model" }).getByRole("radio", { name: "Measured flow" }).click();
  await expect(page).toHaveURL(/sign_model=flow/);
  await expect(page.getByTestId("flow-coverage")).toHaveText("Measured flow: 41.2% of the open interest (351 contracts, last 14 days); the rest uses the naive side.");
  await expect(page.getByTestId("model-shift")).toHaveText("vs naive: flip −1.10 · call wall 0 · put wall +5");
  expect(errors).toEqual([]);
});

test("vanna & charm: totals, the charm flow to the close, IV scenarios, a per-ticker greek switch; no event card without an event", async ({ page }) => {
  const errors = await mockEngine(page);
  await page.goto("/s/AAPL/gex");
  const flows = card(page, "Vanna & charm");
  await expect(page.getByTestId("charm-to-close")).toHaveText("Charm flow to close: +$21.0M buy (until 16:00)");
  await expect(flows.locator(".charm-line svg.spark")).toHaveCount(1);
  await expect(flows.locator(".stat", { hasText: "Vanna exposure" })).toContainText("-410.0M");
  await expect(flows.locator(".stat", { hasText: "Charm exposure" })).toContainText("-22.0M");
  const rows = page.getByTestId("iv-scenarios").locator("tbody tr");
  await expect(rows).toHaveText(["1 vol point+$430.0M buy−$430.0M sell", "5 vol points+$2.15B buy−$2.15B sell", "10 vol points+$4.30B buy−$4.30B sell"]);
  await expect(flows.getByRole("img", { name: "Vanna exposure by strike" })).toBeVisible();
  await flows.getByRole("radiogroup", { name: "By strike" }).getByRole("radio", { name: "Charm" }).click();
  await expect(flows.getByRole("img", { name: "Charm exposure by strike" })).toBeVisible();
  await expect(page.getByTestId("event-card")).toHaveCount(0);
  await expect(page.getByTestId("macro-strip")).toHaveText("Upcoming: CPI Dec 10 08:30 (unconfirmed) · FOMC Dec 16 14:00");
  await sub(page, "Chain");
  await sub(page, "Gamma exposure");
  await expect(card(page, "Vanna & charm").getByRole("img", { name: "Charm exposure by strike" })).toBeVisible();   // kept per ticker
  expect(errors).toEqual([]);
});

test("event mode: the next FOMC with its implied move, IV drop per expiry and vanna flow", async ({ page }) => {
  const errors = await mockEngine(page);
  await page.goto("/s/SPY/gex");
  const ev = page.getByTestId("event-card");
  await expect(ev.locator(".event-head")).toHaveText("FOMC statement · Wed Dec 16, 14:00 ET");
  await expect(ev).toContainText("Implied move ±1.23% · vanna flow when its premium leaves the IVs: +$1.84B buy");
  await expect(ev.locator("tbody tr")).toHaveText(["Dec 1821.416.8−4.6 pts", "Jan 15 ’2718.917.1−1.8 pts"]);
  await expect(ev.getByText("unconfirmed date")).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("an unconfirmed event date is marked; an event without an estimate says why", async ({ page }) => {
  const errors = await mockEngine(page);
  await page.route((u) => u.pathname === "/api/symbol/SPY/gex", async (route) => {
    const g = gexMock("SPY", "all", "15");
    await route.fulfill({ json: { ...g, event: { ...g.event, kind: "cpi", name: "CPI release", at: "2026-12-10T08:30:00-05:00", confirmed: false,
      implied_move: null, variance: null, vanna_flow: null, iv_drop: [], reason: "no expiry before the event to separate its variance" } } });
  });
  await page.goto("/s/SPY/gex");
  const ev = page.getByTestId("event-card");
  await expect(ev.locator(".event-head")).toHaveText("CPI release · Thu Dec 10, 08:30 ETunconfirmed date");
  await expect(ev).toContainText("No estimate: no expiry before the event to separate its variance");
  expect(errors).toEqual([]);
});

test("the gamma clock draws net GEX by price and time with the spot and the flip over time", async ({ page }) => {
  const errors = await mockEngine(page);
  await page.goto("/s/AAPL/gex");
  const clock = card(page, "Gamma clock");
  await expect(clock).toContainText("refreshed every 1 min while quotes flow");
  await expect(clock.locator(".clock-summary")).toHaveAttribute("data-times", "3");
  await expect(clock.locator(".clock-summary")).toHaveAttribute("data-prices", "5");
  await expect(clock.locator(".clock-summary")).toHaveText("Gamma clock: 3 times from 15:30 to 16:00, flips 229.60, 230.40, 231.10");
  await expect(clock.getByRole("img", { name: "Gamma clock: net GEX by price and time to the close" })).toBeVisible();
  expect(errors).toEqual([]);
});

test("the cash-out tracker lists today's contracts by score, sortable; a row opens the contract in the calculator", async ({ page }) => {
  const errors = await mockEngine(page);
  await page.goto("/s/AAPL/gex");
  const t = card(page, "Customer cash-out tracker");
  const rows = t.locator("tbody tr");
  await expect(rows).toHaveCount(3);
  await expect(rows.first()).toContainText("82235P Dec 1833,1006.13×ITM");
  await expect(rows.first()).toContainText("+$140.0M buy");
  await expect(rows.nth(1)).toContainText("230C Dec 18");                           // score 63
  const volume = t.locator("th", { has: page.getByRole("button", { name: /^Volume/ }) });
  await volume.getByRole("button").click();
  await expect(volume).toHaveAttribute("aria-sort", "descending");
  await volume.getByRole("button").click();
  await expect(volume).toHaveAttribute("aria-sort", "ascending");                    // 15k, 21k, 33.1k
  await expect(rows).toContainText(["230C Dec 18", "240C Dec 18", "235P Dec 18"]);
  await expect(t).toContainText("Profit since the Nov 18 close.");
  const row = rows.filter({ hasText: "235P Dec 18" });
  await expect(row).toHaveAttribute("title", "Open this contract in the calculator");
  await row.click();
  await expect(page).toHaveURL(/\/s\/AAPL\/calculator$/);
  const legRow = page.locator(".legs-table tbody tr");
  await expect(legRow).toHaveCount(1);
  await expect(legRow.getByLabel("Call or put")).toHaveValue("P");
  await expect(legRow.getByLabel("Strike")).toHaveValue("235");
  await expect(legRow.getByLabel("Expiry")).toHaveValue("2026-12-18");
  expect(errors).toEqual([]);
});

test("the signal scorecard says it is collecting while unavailable, lists signals once available; the GEX tab links to it", async ({ page }) => {
  const errors = await mockEngine(page);
  await page.goto("/s/AAPL/gex");
  await page.getByRole("link", { name: "How reliable are these signals?" }).click();
  await expect(page).toHaveURL(/\/signals$/);
  await expect(page.getByRole("heading", { name: "Signal scorecard" })).toBeVisible();
  await expect(page.getByTestId("scorecard-collecting")).toHaveText("Collecting data");

  await page.route("**/api/signals/scorecard", (route) => route.fulfill({ json: { available: true, reason: null, signals: [
    { signal: "wall_hold", metric: "hold_rate", symbol: null, strength_bucket: "moderate", resolution: "5m", value: 0.71, baseline: 0.42, n: 48,
      ci: [0.57, 0.83], verdict: "useful", note: "", hit_rate: 0.71, avg_move: null, horizon_minutes: 0 },
    { signal: "flip_regime", metric: "vol_ratio", symbol: "SPY", strength_bucket: null, resolution: "5m", value: 1.1, baseline: 1, n: 12,
      ci: [0.8, 1.4], verdict: "insufficient data", note: "", hit_rate: null, avg_move: 0.0035, horizon_minutes: 5 },
  ] } }));
  await page.reload();
  const rows = page.locator(".dt tbody tr");
  await expect(rows).toHaveCount(2);
  await expect(rows.first()).toContainText("Walls hold");
  await expect(rows.first()).toContainText("71.0%");
  await expect(rows.first()).toContainText("useful");
  await expect(rows.nth(1)).toContainText("1.10×");
  await page.route("**/api/signals/scorecard", (route) => route.fulfill({ json: { available: false, reason: "collecting", since: "2026-12-09", signals: [] } }));
  await page.reload();
  await expect(page.getByTestId("scorecard-collecting")).toHaveText("Collecting since Dec 9");
  expect(errors).toEqual([]);
});

test("the market dashboard shows the upcoming FOMC and CPI", async ({ page }) => {
  const errors = await mockEngine(page);
  await page.goto("/");
  await expect(page.getByTestId("macro-strip")).toHaveText("Upcoming: CPI Dec 10 08:30 (unconfirmed) · FOMC Dec 16 14:00");
  expect(errors).toEqual([]);
});

test("while quotes flow the clock and the cash-out list refresh every minute with the live spot", async ({ page }) => {
  await page.clock.install({ time: new Date("2026-11-19T20:30:00Z") });
  const live = await setup(page);
  live.serve(sse("status", STATUS.live) + sse("patch", { quotes: { AAPL: { price: 232.5, ts: "2026-11-19T20:30:00Z", source: "questrade", session: "regular" } } }));
  const cash = requests(page, "/gex/cashout"), clock = requests(page, "/gex/clock");
  await page.goto("/s/AAPL/gex");
  await expect(card(page, "Gamma clock").locator(".clock-summary")).toHaveCount(1);
  await expect.poll(() => [cash.length, clock.length]).toEqual([1, 1]);
  await page.clock.runFor(61_000);
  await expect.poll(() => [cash.length, clock.length]).toEqual([2, 2]);
  expect(clock.at(-1)).toContain("spot=232.5");
  expect(cash.at(-1)).toContain("spot=232.5");
  expect(live.errors).toEqual([]);
});

test("the gamma heatmap: strikes by time with the price, its sources, the models' disagreement, another day and range", async ({ page }) => {
  const errors = await mockEngine(page);
  const heat = requests(page, "/gex/heatmap");
  await page.goto("/s/SPY/gex");
  const c = card(page, "Gamma heatmap");
  await expect(c.locator(".heatmap-summary")).toHaveText("Gamma heatmap of 2026-11-19: 60 times from 09:35 to 14:30, strikes 226 to 238");
  await expect(c.getByRole("img", { name: /Gamma heatmap/ })).toBeVisible();
  await expect(page.getByTestId("heatmap-regime")).toContainText("They disagree: no regime call (disagreed at 10 of 59 times).");
  await expect(page.getByTestId("heatmap-source")).toContainText("Logged live: 11:35–14:30. Rebuilt afterwards: 09:35–10:30, 10:40–11:30");
  await expect(page.getByTestId("heatmap-source")).toContainText("No data: 10:35. Strikes and the line are SPY prices.");
  await expect(page.getByTestId("heatmap-stale")).toHaveCount(0);
  expect(heat.at(-1)).toBe("?expiries=near&sign_model=naive&range=2");              // the tab's "All" is 0–1 DTE here, as for the clock
  await c.getByLabel("Heatmap day").selectOption("2026-11-18");
  await expect.poll(() => heat.at(-1)).toBe("?day=2026-11-18&expiries=near&sign_model=naive&range=2");
  await c.getByRole("radio", { name: "±1%" }).click();
  await expect.poll(() => heat.at(-1)).toBe("?day=2026-11-18&expiries=near&sign_model=naive&range=1");
  await page.getByRole("radiogroup", { name: "Sign model" }).getByRole("radio", { name: "Measured flow" }).click();
  await expect.poll(() => heat.at(-1)).toContain("sign_model=flow&range=1");
  expect(errors).toEqual([]);
});

test("screenshots: the Gamma exposure tab, dark and light", async ({ page }) => {
  const dir = process.env.DEALER_SHOTS;
  test.skip(!dir, "DEALER_SHOTS not set");
  await mockEngine(page);
  await page.setViewportSize({ width: 1440, height: 2600 });
  await page.goto("/s/SPY/gex");
  await expect(card(page, "Gamma clock").locator(".clock-summary")).toHaveCount(1);
  for (const theme of ["dark", "light"]) {
    if (theme === "light") {
      await page.getByRole("button", { name: /Switch to light theme/ }).click();
      await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    }
    await page.waitForTimeout(400);
    await page.locator(".symbol-body").screenshot({ path: `${dir}/gex-tab-${theme}.png` });
  }
});
