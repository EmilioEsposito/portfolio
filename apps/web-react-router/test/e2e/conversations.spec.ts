import { expect, test } from "@playwright/test";
import { previewHtml } from "./staff-preview.ts";

let html: string;

test.beforeAll(async () => {
  html = await previewHtml("conversations-fixture.tsx", true);
});

for (const width of [375, 1280]) {
  test("editable knowledge prompt and searchable chat sidebar at " + width + "px", async ({ page }) => {
    const sent: string[] = [];
    const errors: string[] = [];
    page.on("pageerror", (err) => errors.push(err.message));
    await page.setViewportSize({ width, height: 844 });
    await page.route("**/team/chat", (r) => r.fulfill({ contentType: "text/html", body: html }));
    await page.route("**/api/**", (r) => {
      const req = r.request();
      const url = new URL(req.url());
      if (url.pathname === "/api/sernia-ai/conversations/search") {
        expect(req.method()).toBe("POST");
        expect(url.search).toBe("");
        const { query, modality } = req.postDataJSON();
        const row = {
          conversation_id: query ? "older" : "latest",
          preview: query ? "Found the inspection checklist" : "Recent question",
          modality: "web_chat",
          updated_at: query ? "2023-01-01T15:00:00Z" : new Date().toISOString(),
        };
        return r.fulfill({ json: {
          conversations: modality === "sms" || (query && query !== "inspection") ? [] : [row],
        } });
      }
      if (url.pathname.endsWith("/older/messages")) {
        return r.fulfill({ json: {
          messages: [{ id: "user", role: "user", parts: [{ type: "text", text: "Earlier conversation" }] }],
          run: null,
          pending: [],
        } });
      }
      if (url.pathname.endsWith("/chat")) sent.push(url.pathname);
      return r.fulfill({ json: {} });
    });
    await page.goto("http://localhost/team/chat");
    await expect(page.getByPlaceholder("Ask Sernia AI anything...")).toHaveValue(/areas\/inspections\.md/);
    await page.getByTitle("New conversation").click();
    await expect(page.getByPlaceholder("Ask Sernia AI anything...")).toHaveValue("");
    if (width < 768) await page.getByLabel("Conversations", { exact: true }).click();

    await expect(page.getByText("Recent question")).toBeVisible();
    await page.getByLabel("Search conversations").fill("inspection");
    await expect(page.getByText("Found the inspection checklist")).toBeVisible();
    await page.getByRole("button", { name: "SMS", exact: true }).click();
    await expect(page.getByText("No matching conversations")).toBeVisible();
    await page.getByRole("button", { name: "All", exact: true }).click();
    await page.getByText("Found the inspection checklist").click();
    await expect(page.getByText("Earlier conversation")).toBeVisible();
    expect(sent).toEqual([]);
    expect(errors).toEqual([]);
  });
}
