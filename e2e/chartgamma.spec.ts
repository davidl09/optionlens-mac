// Gamma overlays and the VWAP chip on the price chart (symbol → Chart) against a mocked engine: "Gamma exposure" draws
// GEX by strike in a panel beside the price axis (GET /gex with the Gamma exposure tab's settings), "Gamma levels"
// the call wall, put wall and flip across the plot; the chips keep their state per ticker; a symbol without a chain
// gets a short note. CHART_SHOTS=<dir> also saves screenshots (1D and 5D with all three on, dark and light).
import { expect, type Page, test } from "@playwright/test";
import { PANEL_WIDTH } from "../src/lib/priceSide";
import { sse, STATUS } from "./mocks/live";
import { setup } from "./mocks/stream";
import { gex } from "./mocks/symbol";

const radio = (page: Page, group: string, text: string) =>
  page.getByRole("radiogroup", { name: group }).getByRole("radio").filter({ hasText: new RegExp(`^${text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}$`) });
const chip = (page: Page, text: string) => page.locator("label.chip", { hasText: new RegExp(`^${text}$`) });
const tab = (page: Page, label: string) => page.locator("nav.sub-nav").getByRole("link", { name: label, exact: true }).click();

function requests(page: Page, part: string): string[] {
  const out: string[] = [];
  page.on("request", (r) => { const u = new URL(r.url()); if (u.pathname.endsWith(part)) out.push(u.search); });
  return out;
}

test("Gamma exposure draws GEX by strike beside the price axis, with a tooltip; Gamma levels labels the walls and the flip", async ({ page }) => {
  const live = await setup(page);
  live.serve(sse("status", STATUS.closed));
  const asked = requests(page, "/gex");
  await page.goto("/s/AAPL/chart?range=1d");
  await expect(page.locator(".chart-summary")).toBeVisible();
  await expect(chip(page, "Gamma exposure")).not.toHaveClass(/\bon\b/);
  expect(asked).toEqual([]);                                                       // off by default: not loaded

  await chip(page, "Gamma exposure").click();
  const g = gex("AAPL", "all", "15");
  await expect(page.locator(".gex-summary")).toHaveAttribute("data-strikes", String(g.strikes.length));
  expect(asked).toEqual(["?expiries=all&range=15&walls=sides&sign_model=naive"]); // the Gamma exposure tab's defaults
  await expect(page.locator(".gamma-note")).toContainText("Gamma exposure (All expiries · strikes ±15% · walls support / resistance, as on the Gamma exposure tab) · bars right = call GEX, left = put GEX, the longest = the largest in view");

  // hover the GEX panel (right of the plot) down the price axis: a strike's tooltip
  const box = (await page.locator(".echart canvas").first().boundingBox())!;
  const x = box.x + box.width - 16 - PANEL_WIDTH.gex / 2 + 20;                    // right of the centre line: call bars
  let tip: string | null = null;
  for (let y = box.y + 35; y < box.y + box.height * 0.65 && !tip; y += 3) {
    await page.mouse.move(x, y);
    tip = await page.locator(".gex-tip").textContent({ timeout: 150 }).catch(() => null);
  }
  expect(tip).toMatch(/^Strike \$\d+\.\d\dCall GEX.*Put GEX.*Net.*Call OI \/ put OI[\d,]+ \/ [\d,]+$/);
  const k = Number(/^Strike \$(\d+\.\d\d)/.exec(tip!)![1]);
  expect(g.strikes.map((s) => s.strike)).toContain(k);

  await chip(page, "Gamma levels").click();
  // each wall labelled with its zone (status too unless away); the flips' transition zone shaded
  await expect(page.locator(".gamma-summary")).toHaveText("Gamma levels: Call wall 250 · resistance · above: long gamma (damped moves), "
    + "Put wall 215 · support · below: short gamma (faster moves), Flip 226.10; Flip zone 226.10 – 228.40");
  await expect(page.locator(".gamma-note")).toContainText("Call wall 250 · resistance · above: long gamma (damped moves) · Put wall 215 · support · below: short gamma (faster moves) · Flip 226.10 · flip zone 226.10 – 228.40 (shaded)");
  expect(asked).toHaveLength(1);                                                   // one request feeds both
  await chip(page, "Gamma exposure").click();
  await expect(page.locator(".gex-summary")).toHaveCount(0);
  await expect(page.locator(".gamma-summary")).toBeVisible();                     // the levels alone
  expect(live.errors).toEqual([]);
});

test("the chips keep their state across the symbol's tabs; the GEX settings follow the Gamma exposure tab", async ({ page }) => {
  const live = await setup(page);
  live.serve(sse("status", STATUS.closed));
  const asked = requests(page, "/gex");
  await page.goto("/s/AAPL/chart?range=1d");
  await expect(chip(page, "VWAP")).toHaveClass(/\bon\b/);                          // on by default
  await expect(page.getByText("VWAP computed from the bars")).toBeVisible();
  await chip(page, "VWAP").click();
  await expect(page.getByText("VWAP computed from the bars")).toHaveCount(0);
  await chip(page, "Gamma exposure").click();
  await chip(page, "Gamma levels").click();
  await expect(page.locator(".gex-summary")).toBeVisible();

  await tab(page, "Gamma exposure");
  await radio(page, "Strike range", "±25%").click();
  await radio(page, "Walls", "Largest").click();
  await expect(page).toHaveURL(/range=25/);
  await tab(page, "Chart");
  await expect(chip(page, "VWAP")).not.toHaveClass(/\bon\b/);
  await expect(chip(page, "Gamma exposure")).toHaveClass(/\bon\b/);
  await expect(chip(page, "Gamma levels")).toHaveClass(/\bon\b/);
  await expect(page.getByText("VWAP computed from the bars")).toHaveCount(0);
  await expect(page.locator(".gex-summary")).toHaveAttribute("data-strikes", String(gex("AAPL", "all", "25").strikes.length));
  expect(asked.at(-1)).toBe("?expiries=all&range=25&walls=largest&sign_model=naive");
  await expect(page.locator(".gamma-note")).toContainText("strikes ±25% · walls largest, as on");

  // the sign model follows the tab too, named in the note when it is not the naive one; the levels move with it
  await tab(page, "Gamma exposure");
  await page.getByRole("radiogroup", { name: "Sign model" }).getByRole("radio", { name: "OTM buyers" }).click();
  await expect(page).toHaveURL(/sign_model=otm_customer/);
  await tab(page, "Chart");
  await expect(page.locator(".gamma-note")).toContainText("walls largest · sign model otm buyers, as on the Gamma exposure tab");
  expect(asked.at(-1)).toBe("?expiries=all&range=25&walls=largest&sign_model=otm_customer");
  await expect(page.locator(".gamma-summary")).toContainText("Call wall 255 · resistance");
  await expect(page.locator(".gamma-summary")).toContainText("Flip 223.30");
  expect(live.errors).toEqual([]);
});

test("Gamma levels label a wall being tested with its status chip and zone", async ({ page }) => {
  const live = await setup(page);
  live.serve(sse("status", STATUS.closed));
  await page.goto("/s/SPY/chart?range=1d");
  await chip(page, "Gamma levels").click();
  await expect(page.locator(".gamma-summary")).toHaveText("Gamma levels: Call wall 250 · approaching · resistance · above: long gamma (damped moves), "
    + "Put wall 215 · testing · support · below: short gamma (faster moves), Flip 226.10; Flip zone 226.10 – 228.40");
  expect(live.errors).toEqual([]);
});

test("a symbol without an option chain gets a short note instead of the gamma overlays", async ({ page }) => {
  const live = await setup(page);
  live.serve(sse("status", STATUS.closed));
  await page.goto("/s/DELL/chart?range=1d");
  await chip(page, "Gamma exposure").click();
  await expect(page.locator(".gamma-note")).toHaveText("Gamma exposure: no option chain stored for DELL yet");
  await expect(page.locator(".gex-summary")).toHaveCount(0);
  await expect(page.locator(".chart-summary")).toBeVisible();                     // the chart itself is unaffected
  await page.goto("/s/XNOP/chart?range=1d");
  await chip(page, "Gamma levels").click();
  await expect(page.locator(".gamma-note")).toHaveText("Gamma exposure: no listed options for XNOP");
  await expect(page.locator(".gamma-summary")).toHaveCount(0);
});

test("screenshots: 1D and 5D with the volume profile, gamma exposure and gamma levels, dark and light", async ({ page }) => {
  const dir = process.env.CHART_SHOTS;
  test.skip(!dir, "CHART_SHOTS not set");
  const live = await setup(page);
  live.serve(sse("status", STATUS.closed));
  await page.goto("/s/AAPL/chart?range=1d");
  for (const c of ["Volume profile", "Gamma exposure", "Gamma levels"]) await chip(page, c).click();
  for (const theme of ["dark", "light"]) {
    if (theme === "light") {
      await page.getByRole("button", { name: /Switch to light theme/ }).click();
      await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    }
    for (const range of ["1D", "5D"]) {
      await radio(page, "Range", range).click();
      await expect(page.locator(".profile-summary")).toBeVisible();
      await expect(page.locator(".gex-summary")).toBeVisible();
      await page.waitForTimeout(400);
      await page.locator(".card", { has: page.locator(".echart") }).first().screenshot({ path: `${dir}/chart-${range}-${theme}.png` });
    }
  }
});
