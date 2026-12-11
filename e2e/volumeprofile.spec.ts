// Volume profile on the price chart (symbol → Chart) against a mocked engine: the toggle loads GET /volume-profile for
// the range shown and draws it in a panel right of the price plot, on its price axis, with its POC / value area levels;
// hovering the panel shows the bin's tooltip; zooming the chart reloads it for the bars in view. VP_SHOTS=<dir> also
// saves screenshots (1D and 5D, dark and light).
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
  await expect(page.locator(".chart-summary")).toHaveAttribute("data-bars", String(11 * 60 + 45));
  await expect(chip(page)).not.toHaveClass(/\bon\b/);
  await expect(page.locator(".profile-summary")).toHaveCount(0);
  expect(asked).toEqual([]);                                                            // off by default: not loaded

  await chip(page).click();
  const p = volumeProfile("AAPL", "1d");
  const levels = `POC ${num2(p.poc!)}, VAH ${num2(p.value_area_high!)}, VAL ${num2(p.value_area_low!)}`;
  await expect(page.locator(".profile-summary")).toHaveText(`Volume profile: ${levels}`);
  await expect(page.locator(".profile-summary")).toHaveAttribute("data-bins", "60");
  await expect(page.locator(".profile-note")).toContainText(`Volume profile from 1m bars of every session · POC ${num2(p.poc!)} · value area ${num2(p.value_area_low!)}–${num2(p.value_area_high!)} (70.0% of volume)`);
  await expect(page.locator(".profile-note")).toContainText("a buy/sell proxy");
  expect(asked).toEqual(["?range=1d"]);

  // hover the panel (right of the plot) at the POC's height: the tooltip names that bin
  const canvas = page.locator(".echart canvas").first();
  const box = (await canvas.boundingBox())!;
  const pocBin = p.bins.reduce((a, b) => (b.volume > a.volume ? b : a));
  const want = `${num2(pocBin.low)}–${num2(pocBin.high)} · Vol `;
  const panelX = box.x + box.width - 16 - 10;                                     // inside the panel, near its right end
  const vpTip = () => page.locator(".vp-tip").textContent({ timeout: 200 }).catch(() => null);
  let pocY = -1;
  for (let y = box.y + 35; y < box.y + box.height * 0.65 && pocY < 0; y += 2) {
    await page.mouse.move(panelX, y);
    const tip = await vpTip();
    if (tip && tip.includes(want)) pocY = y;
  }
  expect(pocY).toBeGreaterThan(0);
  await expect(page.locator(".vp-tip")).toContainText(/Volume at price.*\(\d+\.\d+%\)/);
  // the panel is right of the last candle, not over it: moving left along the POC row, the bin's tooltip ends at the
  // panel's left edge; just left of that (past the gap) is the plot, whose tooltip is the last bar's
  let panelLeft = panelX;
  while (panelLeft > box.x && (await vpTip())?.includes(want)) { panelLeft -= 2; await page.mouse.move(panelLeft, pocY); }
  expect(panelLeft).toBeLessThan(panelX - 100);                                   // the panel is ~120 px wide
  const lastTitle = /last bar (.+?):/.exec((await page.locator(".chart-summary").textContent())!)![1];
  await page.mouse.move(panelLeft - 14, pocY);
  await expect(page.locator(".echart").first().getByText(lastTitle)).toBeVisible();
  await expect(page.locator(".vp-tip")).toHaveCount(0);
  // over the candles the tooltip has no profile line
  await page.mouse.move(box.x + box.width * 0.3, box.y + box.height * 0.3);
  await expect(page.locator(".vp-tip")).toHaveCount(0);

  // the range follows the chart; the choice is remembered
  await radio(page, "Range", "5D").click();
  const p5 = volumeProfile("AAPL", "5d");
  await expect(page.locator(".profile-summary")).toHaveText(`Volume profile: POC ${num2(p5.poc!)}, VAH ${num2(p5.value_area_high!)}, VAL ${num2(p5.value_area_low!)}`);
  await radio(page, "Range", "1Y").click();
  await expect(page.locator(".profile-note")).toContainText("Volume profile from daily bars (approximate");
  expect(asked).toEqual(["?range=1d", "?range=5d", "?range=1y"]);
  await page.reload();
  await expect(chip(page)).toHaveClass(/\bon\b/);
  await chip(page).click();
  await expect(page.locator(".profile-summary")).toHaveCount(0);
  await expect(page.locator(".profile-note")).toHaveCount(0);
  expect(live.errors).toEqual([]);
});

test("zooming the chart profiles only the bars in view", async ({ page }) => {
  const live = await setup(page);
  live.serve(sse("status", STATUS.closed));
  const asked: string[] = [];
  page.on("request", (r) => { if (r.url().includes("/volume-profile")) asked.push(new URL(r.url()).search); });
  await page.goto("/s/AAPL/chart?range=1d");
  await chip(page).click();
  const whole = volumeProfile("AAPL", "1d");
  const text = (v: typeof whole) => `Volume profile: POC ${num2(v.poc!)}, VAH ${num2(v.value_area_high!)}, VAL ${num2(v.value_area_low!)}`;
  await expect(page.locator(".profile-summary")).toHaveText(text(whole));
  expect(asked).toEqual(["?range=1d"]);

  // zoom into the last part of the day (the wheel over the plot's right end): one request, once the zoom settles
  const box = (await page.locator(".echart canvas").first().boundingBox())!;
  await page.mouse.move(box.x + box.width - 16 - 120 - 10 - 8, box.y + box.height * 0.3);
  for (let i = 0; i < 8; i++) await page.mouse.wheel(0, -200);
  await expect.poll(() => asked.length).toBe(2);
  const q = new URLSearchParams(asked[1]);
  const start = q.get("start");
  expect(start).toMatch(/^2026-.*T/);
  const bars = Number(/^(\d+) bars/.exec((await page.locator(".chart-summary").textContent())!)![1]);
  const windowed = volumeProfile("AAPL", "1d", start, q.get("end"));
  expect(windowed.bars).toBeLessThan(bars / 2);                                 // the last part of the day only
  await expect(page.locator(".profile-summary")).toHaveText(text(windowed));
  expect(text(windowed)).not.toBe(text(whole));
  await expect(page.locator(".profile-note")).toContainText(`Volume profile from 1m bars of every session in view (`);
  await expect(page.locator(".profile-note")).toContainText(`POC ${num2(windowed.poc!)} · value area ${num2(windowed.value_area_low!)}–${num2(windowed.value_area_high!)}`);
  await page.waitForTimeout(500);
  expect(asked).toHaveLength(2);                                                // settled: no more requests

  // another range starts unzoomed: the whole range again
  await radio(page, "Range", "5D").click();
  await expect(page.locator(".profile-summary")).toHaveText(text(volumeProfile("AAPL", "5d")));
  expect(asked.at(-1)).toBe("?range=5d");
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

test("Options hours holds the 1D chart on 09:30 onward; zooming by hand turns it off", async ({ page }) => {
  const live = await setup(page);
  live.serve(sse("status", STATUS.closed));
  const asked: string[] = [];
  page.on("request", (r) => { if (r.url().includes("/volume-profile")) asked.push(new URL(r.url()).search); });
  const hours = page.locator("label.chip", { hasText: "Options hours" });
  await page.goto("/s/AAPL/chart?range=5d");
  await expect(page.locator(".chart-summary")).toBeAttached();
  await expect(hours).toHaveCount(0);                                            // 1D only
  await page.goto("/s/AAPL/chart?range=1d");
  await chip(page).click();
  await expect.poll(() => asked.length).toBe(1);
  await hours.click();
  await expect(hours).toHaveClass(/\bon\b/);
  await expect.poll(() => asked.length).toBe(2);
  const q = new URLSearchParams(asked[1]);
  expect(new Date(q.get("start")!).toISOString()).toMatch(/T14:30:00/);           // 09:30 EST
  expect(q.get("end")).toBeNull();                                               // through the newest bar

  const box = (await page.locator(".echart canvas").first().boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height * 0.3);
  for (let i = 0; i < 4; i++) await page.mouse.wheel(0, -200);
  await expect(hours).not.toHaveClass(/\bon\b/);
  expect(live.errors).toEqual([]);
});
