/**
 * The portfolio's Light/Dark switch against the system setting: either way into
 * a theme shows the same elements on every page, in the same colors. A style that
 * asks for `prefers-color-scheme` follows the system alone, and fails here.
 */
import type { Page } from "@playwright/test";

import { expect, test } from "./fixtures.ts";
import { WEB_PORT } from "./setup.ts";

const PORTFOLIO = `http://localhost:${WEB_PORT}`;
const UNKNOWN = "/no-such-page";

const themeSwitch = (page: Page) => page.getByRole("switch", { name: "Light/Dark mode" });

/** The sitemap's pages, so a new one is covered once it is listed there, and two it leaves out. */
async function portfolioPages(page: Page): Promise<string[]> {
  const sitemap = await (await page.request.get(`${PORTFOLIO}/sitemap.xml`)).text();
  const listed = [...sitemap.matchAll(/<loc>(.+?)<\/loc>/g)].map(([, url]) => new URL(url).pathname);
  expect(listed).toContain("/systems/leasing-leads");
  return [...listed, "/calendly", UNKNOWN];
}

/** Opens a page, expects it in the theme, and reads how each element looks, in document order. */
async function looks(page: Page, path: string, theme: "dark" | "light"): Promise<string[]> {
  await page.goto(PORTFOLIO + path);
  await expect(page.locator("html"), path).toHaveCSS("color-scheme", theme);
  // The menu with the switch is drawn after hydration. The 404 page has no menu.
  if (path !== UNKNOWN) await expect(themeSwitch(page), path).toBeChecked({ checked: theme === "dark" });
  // The server streams the end of a page inside hidden elements. React removes them within
  // about 0.3 s, before or after it draws the menu.
  await expect(page.locator("body template, body > [hidden]"), path).toHaveCount(0);
  return page.locator("html, body, body *").evaluateAll((elements) => {
    // With `display`, because a page can hold a picture for each theme and hide one of them.
    const names = [...getComputedStyle(elements[0])].filter((name) =>
      /color|display|fill|stroke|shadow|image|filter|opacity/.test(name),
    );
    return elements.map((element) => {
      const style = getComputedStyle(element);
      const values = names.map((name) => `${name}: ${style.getPropertyValue(name)}`);
      return [`<${element.localName} class="${element.getAttribute("class")}">`, ...values].join("\n");
    });
  });
}

for (const theme of ["dark", "light"] as const) {
  test(`${theme} mode by the switch looks like ${theme} mode by the system`, async ({ page }) => {
    const paths = await portfolioPages(page);

    await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
    const bySystem: Record<string, string[]> = {};
    for (const path of paths) bySystem[path] = await looks(page, path, theme);

    // One press is the visitor's choice: it holds on every page, whatever the system says.
    await page.emulateMedia({ colorScheme: theme === "dark" ? "light" : "dark" });
    await page.goto(PORTFOLIO);
    await themeSwitch(page).press("Space");
    for (const path of paths) {
      const bySwitch = await looks(page, path, theme);
      expect(bySwitch.length, path).toBe(bySystem[path].length);
      // The first difference is enough to find the cause, and keeps the message short.
      const at = bySystem[path].findIndex((element, i) => element !== bySwitch[i]);
      if (at >= 0) expect(bySwitch[at], path).toBe(bySystem[path][at]);
    }
  });
}
