// "Open in calculator" from a strategy row: a trade idea (Trade ideas tab, Summary) or a strategy screener report row
// opens that exact strategy in the symbol's calculator — replacing the legs, with an Undo restoring the earlier ones.
import { expect, type Page, test } from "@playwright/test";
import { handle } from "./mocks";
import { NOW } from "./mocks/gen";

async function setup(page: Page): Promise<string[]> {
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

const legRows = (page: Page) => page.locator(".legs-table tbody tr");

/** The calculator's legs as "qty right strike expiry" / "qty stock", read from the leg editors. */
async function legs(page: Page): Promise<string[]> {
  const out: string[] = [];
  for (const row of await legRows(page).all()) {
    const qty = (await row.locator(".qty-val").textContent())?.trim();
    if ((await row.getByLabel("Leg type").inputValue()) === "stock") { out.push(`${qty} stock`); continue; }
    out.push(`${qty} ${await row.getByLabel("Call or put").inputValue()} ${await row.getByLabel("Strike").inputValue()} ${await row.getByLabel("Expiry").inputValue()}`);
  }
  return out;
}

const ideaRow = (page: Page, card: string, text: string) =>
  page.locator(".card", { has: page.getByText(card, { exact: true }) }).locator("tbody tr", { hasText: text });

test("a trade idea opens in the calculator, replacing the legs; Undo restores them", async ({ page }) => {
  const errors = await setup(page);
  await page.goto("/s/AAPL/chain");
  await page.locator('button.quote-btn[title^="Buy 1 call 230 @"]').first().click();
  await page.getByRole("link", { name: "Open calculator →" }).click();
  await expect(legRows(page)).toHaveCount(1);
  const before = await legs(page);

  await page.getByRole("navigation", { name: "AAPL sections" }).getByRole("link", { name: "Trade ideas" }).click();
  const row = ideaRow(page, "Ranked by edge (EV under HV ÷ risk)", "-1 P 220 / +1 P 215 2026-12-18");
  await expect(row).toHaveClass(/clickable/);
  await expect(row).toHaveAttribute("title", "Open in calculator");
  await row.click();
  await expect(page).toHaveURL(/\/s\/AAPL\/calculator$/);
  await expect(legRows(page)).toHaveCount(2);
  expect(await legs(page)).toEqual(["-1 P 220 2026-12-18", "+1 P 215 2026-12-18"]);
  // prices unpinned: they follow the live mid / IV, as a leg from a chain click without a price
  for (const input of await page.getByLabel("Entry price").all()) await expect(input).not.toHaveClass(/pinned/);
  const toast = page.getByRole("status").filter({ hasText: "replaced 1 earlier leg" });
  await expect(toast).toBeVisible();
  await toast.getByRole("button", { name: "Undo" }).click();
  await expect(legRows(page)).toHaveCount(1);
  expect(await legs(page)).toEqual(before);
  await expect(toast).toHaveCount(0);

  // a stock idea: the seasonality row hands over +100 shares; back does not hand it over again
  await page.goBack();
  await expect(page).toHaveURL(/\/s\/AAPL\/ideas$/);
  await ideaRow(page, "Ranked by edge (EV under HV ÷ risk)", "December seasonality").click();
  await expect(legRows(page)).toHaveCount(1);
  expect(await legs(page)).toEqual(["+100 stock"]);
  await page.goBack();
  await page.goForward();
  await expect(legRows(page)).toHaveCount(1);
  expect(await legs(page)).toEqual(["+100 stock"]);
  expect(errors).toEqual([]);
});

test("Summary ideas and strategy screener report rows open in the calculator", async ({ page }) => {
  const errors = await setup(page);
  await page.goto("/s/AAPL/summary");
  await ideaRow(page, "Top trade ideas", "+1 C 240 2027-01-15").click();
  await expect(page).toHaveURL(/\/s\/AAPL\/calculator$/);
  await expect(legRows(page)).toHaveCount(1);
  expect(await legs(page)).toEqual(["+1 C 240 2027-01-15"]);
  await expect(page.getByRole("status").filter({ hasText: "earlier leg" })).toHaveCount(0);   // nothing replaced: no Undo

  await page.goto("/reports/covered-calls");
  const first = page.locator(".datatable tbody tr").first();
  await expect(first).toHaveAttribute("title", "Open in calculator");
  const sym = (await first.locator("a.sym-link").textContent())!.trim();
  await first.locator("td").nth(1).click();
  await expect(page).toHaveURL(new RegExp(`/s/${sym.replace(".", "\\.")}/calculator$`));
  await expect(legRows(page)).toHaveCount(2);
  expect(await legs(page)).toEqual(["+100 stock", "-1 C 240 2026-12-18"]);
  expect(errors).toEqual([]);
});
