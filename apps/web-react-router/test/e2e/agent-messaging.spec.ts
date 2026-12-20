import { expect, test } from "@playwright/test";
import { previewHtml } from "./staff-preview.ts";

let html: string;
test.beforeAll(async () => {
  html = await previewHtml("agent-messaging-fixture.tsx");
});

for (const width of [375, 1280]) {
  test("team agent enrollment and revocation at " + width + "px", async ({ page }) => {
    let linked = true;
    const requests: string[] = [];
    await page.setViewportSize({ width, height: 844 });
    await page.route("**/team/settings", (r) => r.fulfill({ contentType: "text/html", body: html }));
    await page.route("**/api/sernia-ai/agent-messaging**", (r) => {
      const endpoint = new URL(r.request().url()).pathname;
      requests.push(r.request().method() + " " + endpoint);
      if (endpoint.endsWith("/unlink")) linked = false;
      if (endpoint.endsWith("/connect"))
        return r.fulfill({ json: { authorize: "https://unexpected.invalid/authorize" } });
      return r.fulfill({ json: { available: true, linked, url: "https://agents.invalid",
          name: "Sernia AI", agent_id: linked ? "team-agent" : null, active: linked, receipt: linked ? "AM-DEMO" : null } });
    });
    await page.goto("http://localhost/team/settings");
    await expect(page.getByText("Last delivery check", { exact: false })).toBeVisible();
    await expect(page.getByRole("link", { name: "Open this agent in Relay" })).toHaveAttribute(
      "href", "https://agents.invalid/?agent=team-agent",
    );
    await Promise.all([
      page.waitForRequest("**/agent-messaging?refresh=true"),
      page.getByRole("button", { name: "Refresh status" }).click(),
    ]);
    await page.getByRole("button", { name: "Unlink" }).click();
    await page.getByRole("button", { name: "Cancel" }).click();
    expect(requests.some(r => r.startsWith("POST"))).toBe(false);
    await page.getByRole("button", { name: "Unlink" }).click();
    await page.getByRole("button", { name: "Revoke access" }).click();
    await expect(page.getByRole("link", { name: "Open this agent in Relay" })).toHaveCount(0);
    await page.getByRole("button", { name: "Connect team agent" }).click();
    await expect(page.getByRole("alert")).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    expect(requests.filter(r => r.startsWith("POST"))).toEqual([
      "POST /api/sernia-ai/agent-messaging/unlink",
      "POST /api/sernia-ai/agent-messaging/connect",
    ]);
  });
}


test("edit only the reply and see its destination before approval", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 844 });
  await page.route("**/team/settings?review", (r) =>
    r.fulfill({ contentType: "text/html", body: html }));
  const approved: unknown[] = [];
  await page.route("**/conversation/review/approve", (r) => {
    approved.push(r.request().postDataJSON());
    return r.fulfill({ json: { status: "completed" } });
  });
  await page.goto("http://localhost/team/settings?review");
  await expect(page.getByText("Final reply to Travel (peer@example.com)").last()).toBeVisible();
  await expect(page.getByText(/may wake the other agent/)).toBeVisible();
  await expect(page.getByText(/draft can use team memory/)).toBeVisible();
  await page.getByRole("button", { name: "Edit", exact: true }).click();
  await page.getByRole("textbox", { name: "Message" }).fill("Please confirm first.");
  await page.getByRole("button", { name: "Done", exact: true }).click();
  const approve = page.getByRole("button", { name: "Approve", exact: true });
  await approve.first().click();
  expect(approved).toEqual([]);
  await expect(page.locator("details pre")).not.toBeVisible();
  await page.getByRole("button", { name: "Confirm reply", exact: true }).click();
  await expect.poll(() => approved.length).toBe(1);
  expect(approved[0]).toEqual({
    decisions: [{ tool_call_id: "am_example", approved: true, override_args: { text: "Please confirm first." } }],
  });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("a final answer replaces the queue label with a plain-text reply on mobile", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 650 });
  await page.route("**/team/chat?answer", (r) => r.fulfill({ contentType: "text/html", body: html }));
  await page.goto("http://localhost/team/chat?answer");
  await expect(page.getByText("Reply received")).toBeVisible();
  await expect(page.getByText("Wake-up queued")).toHaveCount(0);
  const answer = page.getByRole("status");
  await expect(answer).toContainText("Reply from Travel");
  await expect(answer).toContainText("Which platform?");
  await expect(answer).toContainText("Platform 4. [Follow me](https://untrusted.invalid)");
  await expect(page.getByRole("link")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Approve" })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("a previously declined Relay draft never looks like a completed send", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 844 });
  await page.route("**/team/settings?declined", (r) =>
    r.fulfill({ contentType: "text/html", body: html }));
  await page.goto("http://localhost/team/settings?declined");
  await expect(page.getByText("Declined · Nothing sent", { exact: true })).toBeVisible();
  await expect(page.getByText("Completed", { exact: true })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("a separate owner review and a muted wake stay visible when settings change", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 });
  await page.route("**/team/settings?quiet", r => r.fulfill({ contentType: "text/html", body: html }));
  await page.route("**/conversation/review/approve", r => r.fulfill({
    status: 409, json: { detail: "The agent or its rules changed. Ask for a fresh draft." },
  }));
  await page.goto("http://localhost/team/settings?quiet");
  await expect(page.getByText(/Quiet inbox delivery/)).toBeVisible();
  await expect(page.getByText(/owner must also approve in Relay/)).toBeVisible();
  await expect(page.getByText(/may wake/)).toHaveCount(0);
  await page.getByRole("button", { name: "Approve", exact: true }).click();
  await page.getByRole("button", { name: "Confirm reply" }).click();
  await expect(page.getByRole("alert")).toContainText("Ask for a fresh draft");
  await expect(page.getByRole("button", { name: "Choose Action" })).toBeDisabled();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("the chat reports delivery and pending owner review separately", async ({ page }) => {
  await page.route("**/team/settings?receipt", r => r.fulfill({ contentType: "text/html", body: html }));
  await page.goto("http://localhost/team/settings?receipt");
  for (const status of ["Awaiting Relay review", "In inbox · No wake-up", "Wake-up queued"])
    await expect(page.getByText(status, { exact: true })).toBeVisible();
  await expect(page.getByText("Completed", { exact: true })).toHaveCount(0);
});

test("a stale cached receipt cannot show verification when reopening settings", async ({ page }) => {
  await page.route("**/team/settings", r => r.fulfill({ contentType: "text/html", body: html }));
  await page.route("**/api/sernia-ai/agent-messaging**", r => {
    const refresh = new URL(r.request().url()).searchParams.get("refresh");
    return r.fulfill({ json: {
      available: true, linked: true, automatic: true, active: refresh !== "true",
      receipt: "AM-DEMO", name: "Team", url: "https://agents.invalid",
      last_issue: refresh === "true" ? "Could not verify access." : null,
    } });
  });
  await page.goto("http://localhost/team/settings");
  await expect(page.getByRole("alert")).toContainText("Could not verify access.");
  await page.reload();
  await expect(page.getByText("Team · Check connection")).toBeVisible();
  await expect(page.getByText(/Delivery verified/)).toHaveCount(0);
});
