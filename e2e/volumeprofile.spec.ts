// Volume profile on the price chart (symbol → Chart) against a mocked engine: the toggle loads GET /volume-profile for
// the range shown and draws it on the price axis with its POC / value area levels, and hovering the profile's area adds
// the bin under the pointer to the tooltip. VP_SHOTS=<dir> also saves screenshots (1D and 5D, dark and light).
import { expect, type Page, test } from "@playwright/test";
import { sse, STATUS } from "./mocks/live";
import { setup } from "./mocks/stream";
import { volumeProfile } from "./mocks/symbol";

const radio = (page: Page, group: string, name: string) => page.getByRole("radiogroup", { name: group }).getByRole("radio", { name, exact: true });
const chip = (page: Page) => page.locator("label.chip", { hasText: "Volume profile" });
const num2 = (v: number) => v.toFixed(2);

test("the toggle shows the range's volume profile with its levels, and the tooltip reads the bin under the pointer", async ({ page }) => {
  const live = await setup(page);
  live.serve(sse("status", STATUS.closed));
  const asked: string[] = [];
  page.on("request", (r) => { if (r.url().includes("/volume-profile")) asked.push(new URL(r.url()).search); });
  await page.goto("/s/AAPL/chart?range=1d");
  await expect(page.locator(".chart-summary")).toHaveAttribute("data-bars", String(6 * 60 + 15));
  await expect(chip(page)).not.toHaveClass(/\bon\b/);
  await expect(page.locator(".profile-summary")).toHaveCount(0);
  expect(asked).toEqual([]);                                                            // off by default: not loaded

  await chip(page).click();
  const p = volumeProfile("AAPL", "1d", false);
  const levels = `POC ${num2(p.poc!)}, VAH ${num2(p.value_area_high!)}, VAL ${num2(p.value_area_low!)}`;
  await expect(page.locator(".profile-summary")).toHaveText(`Volume profile: ${levels}`);
  await expect(page.locator(".profile-summary")).toHaveAttribute("data-bins", "60");
  await expect(page.locator(".profile-note")).toContainText(`Volume profile from 1m bars · POC ${num2(p.poc!)} · value area ${num2(p.value_area_low!)}–${num2(p.value_area_high!)} (70.0% of volume)`);
  await expect(page.locator(".profile-note")).toContainText("a buy/sell proxy");
  expect(asked).toEqual(["?range=1d&extended=0"]);

  // hover the profile's area (the plot's right part) at the POC's height: the tooltip names that bin
  const canvas = page.locator(".echart canvas").first();
  const box = (await canvas.boundingBox())!;
  // the price axis' pixel for the POC: found by moving down the plot's right edge until the tooltip names the POC bin
  const pocBin = p.bins.reduce((a, b) => (b.volume > a.volume ? b : a));
  const want = `${num2(pocBin.low)}–${num2(pocBin.high)} · Vol `;
  let found = false;
  for (let y = box.y + 35; y < box.y + box.height * 0.65 && !found; y += 2) {
    await page.mouse.move(box.x + box.width - 60, y);
    const tip = await page.locator(".vp-tip").textContent({ timeout: 200 }).catch(() => null);
    found = !!tip && tip.includes(want);
  }
  expect(found).toBe(true);
  await expect(page.locator(".vp-tip")).toContainText(/Volume at price.*\(\d+\.\d+%\)/);
  // over the candles (left part) the tooltip has no profile line
  await page.mouse.move(box.x + box.width * 0.3, box.y + box.height * 0.3);
  await expect(page.locator(".vp-tip")).toHaveCount(0);

  // the range follows the chart; the choice is remembered
  await radio(page, "Range", "5D").click();
  const p5 = volumeProfile("AAPL", "5d", false);
  await expect(page.locator(".profile-summary")).toHaveText(`Volume profile: POC ${num2(p5.poc!)}, VAH ${num2(p5.value_area_high!)}, VAL ${num2(p5.value_area_low!)}`);
  await radio(page, "Range", "1Y").click();
  await expect(page.locator(".profile-note")).toContainText("Volume profile from daily bars (approximate");
  expect(asked).toEqual(["?range=1d&extended=0", "?range=5d&extended=0", "?range=1y&extended=0"]);
  await page.reload();
  await expect(chip(page)).toHaveClass(/\bon\b/);
  await chip(page).click();
  await expect(page.locator(".profile-summary")).toHaveCount(0);
  await expect(page.locator(".profile-note")).toHaveCount(0);
  expect(live.errors).toEqual([]);
});

test("screenshots: 1D and 5D with the profile, dark and light", async ({ page }) => {
  const dir = process.env.VP_SHOTS;
  test.skip(!dir, "VP_SHOTS not set");
  const live = await setup(page);
  live.serve(sse("status", STATUS.closed));
  await page.goto("/s/AAPL/chart?range=1d");
  await chip(page).click();
  for (const theme of ["dark", "light"]) {
    if (theme === "light") {
      await page.getByRole("button", { name: /Switch to light theme/ }).click();
      await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    }
    for (const range of ["1D", "5D"]) {
      await radio(page, "Range", range).click();
      await expect(page.locator(".profile-summary")).toBeVisible();
      await page.waitForTimeout(300);
      await page.locator(".card", { has: page.locator(".echart") }).first().screenshot({ path: `${dir}/vp-${range}-${theme}.png` });
    }
  }
  const box = (await page.locator(".echart canvas").first().boundingBox())!;      // zoomed in: the price axis rescales
  await page.mouse.move(box.x + box.width * 0.4, box.y + box.height * 0.3);
  for (let i = 0; i < 14; i++) await page.mouse.wheel(0, -200);
  await page.waitForTimeout(300);
  await page.locator(".card", { has: page.locator(".echart") }).first().screenshot({ path: `${dir}/vp-5D-zoomed-light.png` });
});
