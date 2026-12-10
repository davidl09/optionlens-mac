// Per-ticker view state (docs/ticker-state.md): a symbol tab keeps its controls while the user moves between the
// symbol's tabs; another symbol starts at the defaults.
import { expect, type Page, test } from "@playwright/test";
import { mockEngine } from "./mocks/engine";

/** A radio of a radiogroup, by its text (the first radio of a <label>-wrapped group has the label in its name). */
const radio = (page: Page, group: string, text: string) =>
  page.getByRole("radiogroup", { name: group }).getByRole("radio").filter({ hasText: new RegExp(`^${text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}$`) });
const expectChecked = (page: Page, group: string, text: string) => expect(radio(page, group, text)).toHaveAttribute("aria-checked", "true");
/** A toggle chip by its label ("SMA 20" is not "SMA 200"; intraday SMAs read "SMA 20 (bars)"). */
const chip = (page: Page, text: string) => page.locator("label.chip", { hasText: new RegExp(`^${text}( \\(bars\\))?$`) });

/** Open a tab of the current symbol from its sub-nav (no query string: what a user does). */
async function tab(page: Page, label: string) {
  await page.locator("nav.sub-nav").getByRole("link", { name: label, exact: true }).click();
}

/** Go to another symbol in the app (the header search), then to one of its tabs. */
async function otherSymbol(page: Page, sym: string, label: string) {
  await page.getByLabel("Search symbols").fill(sym);
  await page.getByLabel("Search symbols").press("Enter");
  await expect(page).toHaveURL(new RegExp(`/s/${sym}/summary$`));
  await tab(page, label);
}

/** The engine requests the page sends to paths containing `part` (query strings included). */
function requests(page: Page, part: string): string[] {
  const out: string[] = [];
  page.on("request", (r) => { const u = new URL(r.url()); if (u.pathname.includes(part)) out.push(u.pathname + u.search); });
  return out;
}

test("Chart: range, interval, SMA, VWAP, volume profile and gamma chips are kept per ticker", async ({ page }) => {
  const errors = await mockEngine(page);
  const bars = requests(page, "/bars");
  await page.goto("/s/AAPL/chart?range=5d");
  await radio(page, "Interval", "15m").click();
  await expect(chip(page, "Extended hours")).toHaveCount(0);
  await chip(page, "SMA 20").click();
  await chip(page, "SMA 200").click();
  await chip(page, "VWAP").click();
  await chip(page, "Volume profile").click();
  await chip(page, "Gamma levels").click();
  await expect(chip(page, "SMA 20")).toHaveClass(/\bon\b/);
  await expect(page.locator(".chart-summary")).toHaveAttribute("data-bars", String(4 * 64 + 47));

  await tab(page, "Trade ideas");
  await expect(page.getByText("Ranked by edge (EV under the vol forecast ÷ risk)")).toBeVisible();
  const before = bars.length;
  await tab(page, "Chart");
  await expect(page).toHaveURL(/\/s\/AAPL\/chart\?range=5d&interval=15m$/);
  await expectChecked(page, "Range", "5D");
  await expectChecked(page, "Interval", "15m");
  await expect(chip(page, "VWAP")).not.toHaveClass(/\bon\b/);
  await expect(chip(page, "Volume profile")).toHaveClass(/\bon\b/);
  await expect(chip(page, "Gamma levels")).toHaveClass(/\bon\b/);
  await expect(chip(page, "Gamma exposure")).not.toHaveClass(/\bon\b/);
  await expect(chip(page, "SMA 20")).toHaveClass(/\bon\b/);
  await expect(chip(page, "SMA 50")).toHaveClass(/\bon\b/);
  await expect(chip(page, "SMA 200")).not.toHaveClass(/\bon\b/);
  await expect(page.locator(".chart-summary")).toHaveAttribute("data-bars", String(4 * 64 + 47));
  // restored before the tab mounted: only the remembered bars were asked for, never the default 1Y daily ones
  expect(bars.slice(before)).toEqual(["/api/symbol/AAPL/bars?interval=15m&range=5d"]);
  expect(bars.some((b) => b.endsWith("/bars?range=1y"))).toBe(false);

  await otherSymbol(page, "MSFT", "Chart");
  await expect(page).toHaveURL(/\/s\/MSFT\/chart$/);
  await expectChecked(page, "Range", "1Y");
  await expect(chip(page, "Gamma levels")).not.toHaveClass(/\bon\b/);
  await expect(chip(page, "SMA 20")).not.toHaveClass(/\bon\b/);
  await expect(chip(page, "SMA 50")).toHaveClass(/\bon\b/);
  await expect(chip(page, "SMA 200")).toHaveClass(/\bon\b/);
  expect(errors).toEqual([]);
});

test("Gamma exposure: expiries, strike range and walls are kept per ticker", async ({ page }) => {
  const errors = await mockEngine(page);
  const gex = requests(page, "/gex");
  await page.goto("/s/AAPL/gex");
  await radio(page, "Expiries", "≤ 30 DTE").click();
  await radio(page, "Strike range", "±25%").click();
  await radio(page, "Walls", "Largest").click();
  await expect(page).toHaveURL(/expiries=30d/);
  await expect(page).toHaveURL(/walls=largest/);
  await tab(page, "Chain");
  await expect(page.locator("th.calls-h")).toBeVisible();
  const before = gex.length;
  await tab(page, "Gamma exposure");
  await expect(page).toHaveURL(/\/s\/AAPL\/gex\?expiries=30d&range=25&walls=largest$/);
  await expectChecked(page, "Expiries", "≤ 30 DTE");
  await expectChecked(page, "Strike range", "±25%");
  await expectChecked(page, "Walls", "Largest");
  expect(gex.slice(before).every((g) => g.includes("expiries=30d&range=25&walls=largest"))).toBe(true);

  await otherSymbol(page, "MSFT", "Gamma exposure");
  await expect(page).toHaveURL(/\/s\/MSFT\/gex$/);
  await expectChecked(page, "Expiries", "All");
  await expectChecked(page, "Strike range", "±15%");
  await expectChecked(page, "Walls", "Support / resistance");
  expect(errors).toEqual([]);
});

test("Chain: expiry, side, strike range and greeks are kept per ticker", async ({ page }) => {
  const errors = await mockEngine(page);
  await page.goto("/s/AAPL/chain");
  const pill = page.getByRole("tablist", { name: "Expiry" }).getByRole("tab").nth(3);
  await pill.click();
  await expect(pill).toHaveAttribute("aria-selected", "true");
  const expiry = new URL(page.url()).searchParams.get("expiry");
  expect(expiry).toMatch(/^\d{4}-\d{2}-\d{2}$/);
  await radio(page, "Side", "Puts").click();
  await radio(page, "Strikes", "±20").click();
  await page.getByLabel("Greeks").check();
  await expect(page.locator("th.calls-h")).toHaveCount(0);

  await tab(page, "Open interest");
  await expect(page.getByText("Max pain by expiry")).toBeVisible();
  await tab(page, "Chain");
  await expect(page).toHaveURL(new RegExp(`/s/AAPL/chain\\?expiry=${expiry}$`));
  await expect(page.getByRole("tablist", { name: "Expiry" }).getByRole("tab").nth(3)).toHaveAttribute("aria-selected", "true");
  await expectChecked(page, "Side", "Puts");
  await expectChecked(page, "Strikes", "±20");
  await expect(page.getByLabel("Greeks")).toBeChecked();
  await expect(page.locator("th.calls-h")).toHaveCount(0);

  await otherSymbol(page, "MSFT", "Chain");
  await expect(page).toHaveURL(/\/s\/MSFT\/chain$/);
  await expectChecked(page, "Side", "Both");
  await expectChecked(page, "Strikes", "±10");
  await expect(page.getByLabel("Greeks")).not.toBeChecked();
  await expect(page.getByRole("tablist", { name: "Expiry" }).getByRole("tab").first()).toHaveAttribute("aria-selected", "true");
  expect(errors).toEqual([]);
});

test("Skew: expiry, smile axis and the IV surface's rows / colour are kept per ticker", async ({ page }) => {
  const errors = await mockEngine(page);
  await page.goto("/s/AAPL/skew");
  await page.getByRole("tablist", { name: "Expiry" }).getByRole("tab").nth(2).click();
  await radio(page, "Smile axis", "By delta").click();
  await radio(page, "Rows", "Moneyness").click();
  await radio(page, "Colour", "vs ATM").click();
  await expect(page).toHaveURL(/expiry=/);
  const url = page.url();

  await tab(page, "Volatility");
  await expect(page.getByText("Constant-maturity IV")).toBeVisible();
  await tab(page, "Skew");
  await expect(page).toHaveURL(url);
  await expect(page.getByRole("tablist", { name: "Expiry" }).getByRole("tab").nth(2)).toHaveAttribute("aria-selected", "true");
  await expectChecked(page, "Smile axis", "By delta");
  await expectChecked(page, "Rows", "Moneyness");
  await expectChecked(page, "Colour", "vs ATM");

  await otherSymbol(page, "MSFT", "Skew");
  await expectChecked(page, "Smile axis", "By strike");
  await expectChecked(page, "Rows", "Delta");
  await expectChecked(page, "Colour", "IV");
  expect(errors).toEqual([]);
});

test("Trade ideas: the strategy family and the tables' sort are kept per ticker", async ({ page }) => {
  const errors = await mockEngine(page);
  await page.goto("/s/AAPL/ideas");
  await radio(page, "Strategy family", "Straddles").click();
  const edge = page.locator(".card", { has: page.getByText("Ranked by edge (EV under the vol forecast ÷ risk)", { exact: true }) });
  await expect(edge.locator("tbody tr")).toHaveCount(2);
  await edge.locator("th", { hasText: "Cost / credit" }).click();                        // sort: descending cost
  await expect(edge.locator("tbody tr").first()).toContainText("2027-02-19");

  await tab(page, "Straddle");
  await expect(page.getByText("ATM straddle by expiry")).toBeVisible();
  await tab(page, "Trade ideas");
  await expectChecked(page, "Strategy family", "Straddles");
  await expect(edge.locator("tbody tr")).toHaveCount(2);
  await expect(edge.locator("tbody tr").first()).toContainText("2027-02-19");
  await radio(page, "Strategy family", "All").click();
  await expect(edge.locator("tbody tr").first()).toContainText("2027-02-19");             // still sorted by cost

  await otherSymbol(page, "MSFT", "Trade ideas");
  await expectChecked(page, "Strategy family", "All");
  await expect(edge.locator("tbody tr").first()).toContainText("Bull put spread");         // the engine's order (edge)
  expect(errors).toEqual([]);
});
