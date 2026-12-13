import { expect, test } from "./fixtures.ts";
import { previewHtml } from "./staff-preview.ts";

let html: string;
test.beforeAll(async () => {
  html = await previewHtml();
});

for (const width of [375, 1280]) {
  test("staff can link listings, prepare units and resolve an alert at " + width + "px", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.route("**/team/leads/*", (route) => route.fulfill({ contentType: "text/html", body: html }));
    await page.setViewportSize({ width, height: 830 });
    const fits = async () =>
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.goto("/team/leads/listings");
    await page.getByLabel("Link another apartment").selectOption("900-02");
    await page.getByLabel("Include 900-02").selectOption("auto");
    await expect(page.getByLabel("Apply both ways")).toBeChecked();
    await page.getByRole("combobox", { name: "Resident notices" }).selectOption("paused");
    await page.getByLabel("First showing date").fill("2027-05-01");
    await page.getByLabel("Through (inclusive)").fill("2027-05-07");
    await fits();
    await page.getByRole("button", { name: "Save", exact: true }).first().click();
    await expect(page.getByRole("button", { name: /900-01.*Linked/ })).toBeVisible();
    await expect(page.getByLabel("Include 900-02")).toHaveValue("auto");
    await expect(page.getByLabel("Through (inclusive)")).toHaveValue("2027-05-07");
    await page.goto("/team/leads/bookings");
    await expect(page.getByText("Notice needs review")).toBeVisible();
    page.on("dialog", (dialog) => void dialog.accept());
    await page.getByText("Mark checked").click();
    await expect(page.getByText("Checked by team")).toBeVisible();
    await page.getByText("+ Add unit", { exact: true }).click();
    await page.getByLabel("Add an optional apartment").selectOption("902-03");
    await fits();
    await page.getByText("Add to visit").click();
    await expect(page.getByText("Notice queued")).toBeVisible();
    await page.getByLabel("Also requested by Alex Parker").selectOption("902-03");
    await expect(page.getByText(/Viewing 900-01, 902-03/)).toBeVisible();
    await fits();
    await page.goto("/team/leads/overview");
    await page.getByText("Hosting the visit", { exact: true }).click();
    await expect(page.getByText(/Check the guest list/)).toBeVisible();
    await fits();
    expect(errors).toEqual([]);
  });
}
