/**
 * The team's pages as a signed-in team member sees them, with the Clerk test
 * app "Portfolio Factory". Skipped unless E2E_SIGNED_IN=1; see "Browser test"
 * in README.md.
 */
import type { Page } from "@playwright/test";

import { expect, test } from "./fixtures.ts";
import { SIGNED_IN, SIGNED_IN_CLERK_HOST, SIGNED_IN_USER } from "./setup.ts";

test.skip(!SIGNED_IN, "needs E2E_SIGNED_IN=1 and the Clerk test app's key");
// A trace would keep the sign-in token and the session.
test.use({ trace: "off" });

const PENDING = "/api/sernia-ai/workflow/pending";

/** A single-use token that signs the made-up user in. The secret key stays in this process, out of the browser. */
async function signInToken(): Promise<string> {
  const response = await fetch("https://api.clerk.com/v1/sign_in_tokens", {
    method: "POST",
    headers: { Authorization: `Bearer ${process.env.CLERK_SECRET_KEY}`, "Content-Type": "application/json" },
    body: JSON.stringify({ user_id: SIGNED_IN_USER.id, expires_in_seconds: 60 }),
  });
  if (!response.ok) throw new Error(`Clerk refused a sign-in token: ${response.status} ${await response.text()}`);
  return ((await response.json()) as { token: string }).token;
}

type ClerkWindow = {
  Clerk?: {
    loaded: boolean;
    client: { signIn: { create(options: { strategy: "ticket"; ticket: string }): Promise<{ createdSessionId: string | null }> } };
    setActive(options: { session: string | null }): Promise<void>;
  };
};

async function signIn(page: Page) {
  await page.waitForFunction(() => (window as unknown as ClerkWindow).Clerk?.loaded);
  await page.evaluate(async (ticket) => {
    const clerk = (window as unknown as ClerkWindow).Clerk!;
    const { createdSessionId } = await clerk.client.signIn.create({ strategy: "ticket", ticket });
    await clerk.setActive({ session: createdSessionId });
  }, await signInToken());
}

async function expectTeamNavigation(page: Page) {
  await expect(page.getByRole("link", { name: "Team home", exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Scheduler", exact: true })).toBeVisible();
  await expect(page.getByText(SIGNED_IN_USER.email)).toBeVisible();
  await expect(page.getByText("This area is for the Sernia Capital team.")).toHaveCount(0);
}

test("a team member signs in and opens the team home and the tasks", async ({ page }) => {
  await page.context().route(`https://${SIGNED_IN_CLERK_HOST}/**`, (route) => route.continue());
  // The API would ask ClickUp for the tasks, so the browser answers this one.
  await page.context().route("**/api/team-tasks", (route) =>
    route.fulfill({ json: { clickup_lists: [], tasks: [], unavailable: [], incomplete: [] } }),
  );

  await page.goto("/team");
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
  await signIn(page);
  await expectTeamNavigation(page);

  // Opened again, the page asks the API as the signed-in user, and the API accepts it.
  const pending = page.waitForResponse((response) => new URL(response.url()).pathname === PENDING);
  await page.goto("/team");
  await expectTeamNavigation(page);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Sernia Capital team");
  expect((await pending).status()).toBe(200);
  // The same request without the sign-in is refused.
  expect(await page.evaluate(async (url) => (await fetch(url, { credentials: "omit" })).status, PENDING)).toBe(401);

  await page.goto("/team/tasks");
  await expectTeamNavigation(page);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Tasks");
  await expect(page.getByRole("link", { name: "Tasks", exact: true })).toHaveAttribute("aria-current", "page");
  await expect(page.getByText("No open tasks assigned to you in this view.")).toBeVisible();
});
