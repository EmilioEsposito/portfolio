import { expect, test, type Page } from "@playwright/test";
import { previewHtml } from "./staff-preview.ts";

// The real chat page, against a server that keeps one conversation. What it
// saves, and when, is what the API does (agent_conversations/routes.py): the
// calls stay unanswered in the history until the approved work is finished.

test.use({ isMobile: true, hasTouch: true, viewport: { width: 375, height: 812 } });

let html: string;
test.beforeAll(async () => {
  html = await previewHtml("conversations-fixture.tsx", true);
});

type Call = { tool_call_id: string; tool_name: string; args: Record<string, unknown> };
type Decision = { tool_call_id: string; approved: boolean; reason?: string; override_args?: object };

const TASK: Call = {
  tool_call_id: "task-1",
  tool_name: "clickup_update_task",
  args: { task_id: "abc123xyz", due_date: "2026-12-28", description: "" },
};
const TEXT: Call = {
  tool_call_id: "text-1",
  tool_name: "quo_send_sms",
  args: { to: "+14125550123", message: "The plumber comes at two." },
};

class Server {
  decision: { status: string; call_ids: string[]; denied_ids: string[]; started_at: string } | null = null;
  done = false;
  posts: { decisions: Decision[]; user_message?: string }[] = [];
  /** What becomes of an approve request, once it is recorded. */
  answer: "wait" | "drop" | "lose" | "busy" = "wait";
  private release = () => {};

  constructor(readonly calls: Call[]) {}

  claim(denied: string[] = [], status = "running") {
    this.decision = {
      status,
      call_ids: this.calls.map((call) => call.tool_call_id),
      denied_ids: denied,
      started_at: new Date().toISOString(),
    };
  }

  /** The approved work is saved, and a request still waiting for it is answered. */
  finish() {
    this.decision = null;
    this.done = true;
    this.release();
  }

  messages() {
    return {
      messages: [
        { id: "ask", role: "user", parts: [{ type: "text", text: "Scheduled check" }] },
        {
          id: "calls",
          role: "assistant",
          parts: this.calls.map((call) => ({
            type: `tool-${call.tool_name}`,
            toolCallId: call.tool_call_id,
            input: call.args,
            ...(this.done ? { state: "output-available", output: "Done." } : { state: "input-available" }),
          })),
        },
        ...(this.done
          ? [{ id: "end", role: "assistant", parts: [{ type: "text", text: "All finished." }] }]
          : []),
      ],
      run: null,
      pending: this.done ? [] : this.calls,
      decision: this.decision,
    };
  }

  async open(page: Page) {
    await page.route("**/team/chat?*", (r) => r.fulfill({ contentType: "text/html", body: html }));
    await page.route("**/api/**", async (r) => {
      const path = new URL(r.request().url()).pathname;
      if (path.endsWith("/messages")) return r.fulfill({ json: this.messages() });
      if (!path.endsWith("/approve")) return r.fulfill({ json: { conversations: [] } });
      const post = r.request().postDataJSON();
      this.posts.push(post);
      if (this.answer === "lose") return r.abort("connectionfailed");
      if (this.answer === "busy") {
        this.claim();
        return r.fulfill({ status: 409, json: { detail: "A decision for this conversation is already in progress." } });
      }
      this.claim(post.decisions.filter((d: Decision) => !d.approved).map((d: Decision) => d.tool_call_id));
      if (this.answer === "drop") return r.abort("connectionreset");
      await new Promise<void>((resolve) => (this.release = resolve));
      return r.fulfill({ json: {
        status: "completed",
        output: "All finished.",
        pending: [],
        tool_results: Object.fromEntries(this.calls.map((call) => [call.tool_call_id, "Done."])),
        decisions: post.decisions,
      } }).catch(() => {}); // The page may have stopped waiting.
    });
    await page.goto("http://localhost/team/chat?id=review");
    const later = page.getByRole("button", { name: "Not now" });
    if (await later.isVisible()) await later.tap();
  }
}

const approve = (page: Page) => page.getByRole("button", { name: "Approve", exact: true });
const deny = (page: Page) => page.getByRole("button", { name: "Deny", exact: true });
const progress = (page: Page) => page.getByRole("status").filter({ hasText: "carrying on from here" });
const box = (page: Page) => page.getByRole("textbox");
const fits = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);

test("a single request is one card, decided with one press", async ({ page }) => {
  const server = new Server([TASK]);
  await server.open(page);
  await expect(page.getByRole("heading", { name: "Change a ClickUp task" })).toBeVisible();
  // What it changes is on the card, without opening anything.
  await expect(page.getByRole("link", { name: "abc123xyz" })).toHaveAttribute("href", "https://app.clickup.com/t/abc123xyz");
  await expect(page.getByText("Mon, Dec 28, 2026", { exact: true })).toBeVisible();
  await expect(page.getByText("description", { exact: true })).toBeVisible(); // Left empty
  await expect(page.locator("details pre")).toBeHidden();
  await expect(approve(page)).toHaveCount(1);
  for (const button of [approve(page), deny(page)])
    expect((await button.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  expect(await fits(page)).toBe(true);

  await approve(page).tap();
  await expect(progress(page)).toContainText("Approved");
  await expect(approve(page)).toHaveCount(0);
  await expect(box(page)).toBeDisabled();
  server.finish();
  await expect(page.getByText("All finished.")).toBeVisible();
  await expect(progress(page)).toHaveCount(0);
  await expect(box(page)).toBeEnabled();
  expect(server.posts).toEqual([{ decisions: [{ tool_call_id: "task-1", approved: true }] }]);
});

test("a conversation opened while its decision is carried out follows it to the end", async ({ page }) => {
  const server = new Server([TASK]);
  server.claim();
  await server.open(page);
  await expect(progress(page)).toContainText("Change a ClickUp task");
  await expect(approve(page)).toHaveCount(0);
  await expect(deny(page)).toHaveCount(0);
  await expect(box(page)).toBeDisabled();
  server.finish();
  await expect(page.getByText("All finished.")).toBeVisible();
  await expect(box(page)).toBeEnabled();
  expect(server.posts).toEqual([]);
});

for (const answer of ["drop", "busy"] as const) {
  test(`a decision under way shows as such when its request ends early (${answer})`, async ({ page }) => {
    const server = new Server([TASK]);
    server.answer = answer;
    await server.open(page);
    await approve(page).tap();
    await expect(progress(page)).toBeVisible();
    await expect(page.getByRole("alert")).toHaveCount(0);
    server.finish();
    await expect(page.getByText("All finished.")).toBeVisible();
    expect(server.posts).toHaveLength(1);
  });
}

test("coming back to the page stops waiting for a request the phone suspended", async ({ page }) => {
  const server = new Server([TASK]);
  await server.open(page);
  await approve(page).tap();
  await expect(progress(page)).toBeVisible();
  // The work ends, and its answer never reaches the page.
  server.decision = null;
  server.done = true;
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(page.getByText("All finished.")).toBeVisible();
  await expect(box(page)).toBeEnabled();
});

test("a decision that never arrived can be given again, with its edit", async ({ page }) => {
  const server = new Server([TEXT]);
  server.answer = "lose";
  await server.open(page);
  await expect(page.getByRole("heading", { name: "Text to (412) 555-0123" })).toBeVisible();
  await page.getByRole("button", { name: "Edit", exact: true }).tap();
  await page.getByRole("textbox", { name: "Message" }).fill("The plumber comes at three.");
  await page.getByRole("button", { name: "Done", exact: true }).tap();
  await approve(page).tap();
  await expect(page.getByRole("alert")).toContainText("Couldn't confirm that your decision arrived");
  await expect(page.getByText("The plumber comes at three.", { exact: true })).toBeVisible();
  server.answer = "wait";
  await approve(page).tap();
  await expect(progress(page)).toBeVisible();
  server.finish();
  await expect(page.getByText("All finished.")).toBeVisible();
  expect(server.posts[1]).toEqual({ decisions: [{
    tool_call_id: "text-1", approved: true, override_args: { message: "The plumber comes at three." },
  }] });
});

test("an interrupted decision is explained, and can only be closed", async ({ page }) => {
  const server = new Server([TASK]);
  server.claim([], "interrupted");
  await server.open(page);
  await expect(page.getByText(/may already have happened/)).toBeVisible();
  await expect(approve(page)).toHaveCount(0);
  await expect(box(page)).toBeEnabled();
  await page.getByRole("button", { name: "Close request" }).tap();
  await expect(progress(page)).toBeVisible();
  server.finish();
  await expect(page.getByText("All finished.")).toBeVisible();
  expect(server.posts[0].decisions).toEqual([
    { tool_call_id: "task-1", approved: false, reason: expect.stringContaining("may already have run") },
  ]);
});

test("feedback in place of an answer is kept until it is known to have arrived", async ({ page }) => {
  const server = new Server([TASK]);
  server.answer = "lose";
  await server.open(page);
  const send = async () => {
    await page.getByRole("button", { name: "Send message" }).tap();
  };
  await box(page).fill("Friday instead");
  await send();
  await expect(page.getByRole("alert")).toContainText("didn't reach Sernia AI");
  await expect(box(page)).toHaveValue("Friday instead");
  await expect(approve(page)).toBeVisible();

  // It arrives, and the connection breaks before the answer.
  server.answer = "drop";
  await send();
  await expect(box(page)).toHaveValue("");
  await expect(box(page)).toBeDisabled();
  await expect(page.getByText("Friday instead")).toBeVisible();
  server.finish();
  await expect(page.getByText("All finished.")).toBeVisible();
  await expect(box(page)).toHaveValue("");
  await expect(page.getByRole("alert")).toHaveCount(0);
  expect(server.posts[1]).toEqual({
    decisions: [{ tool_call_id: "task-1", approved: false, reason: "Friday instead" }],
    user_message: "Friday instead",
  });
});

test("several requests are decided one by one and submitted together", async ({ page }) => {
  const server = new Server([TASK, TEXT]);
  await server.open(page);
  await expect(page.getByRole("heading", { name: "2 requests need your approval" })).toBeVisible();
  const submit = page.getByRole("button", { name: "Submit Decisions" });
  await approve(page).tap();
  await expect(submit).toBeDisabled();
  await page.getByRole("button", { name: /Text to \(412\) 555-0123/ }).tap();
  await expect(page.getByText("The plumber comes at two.", { exact: true })).toBeVisible();
  await deny(page).tap();
  expect(server.posts).toEqual([]);
  expect(await fits(page)).toBe(true);
  await submit.tap();
  await expect(progress(page)).toContainText("1 approved, 1 denied");
  server.finish();
  await expect(page.getByText("All finished.")).toBeVisible();
  expect(server.posts).toEqual([{ decisions: [
    { tool_call_id: "task-1", approved: true },
    { tool_call_id: "text-1", approved: false, reason: "Denied by user" },
  ] }]);
});
