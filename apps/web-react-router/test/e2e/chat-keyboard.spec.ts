import { expect, test, type Page } from "@playwright/test";
import { previewHtml } from "./staff-preview.ts";

test.use({ isMobile: true, hasTouch: true });

const DRAFT = Array.from({ length: 14 }, (_, i) => `Line ${i + 1}`).join("\n");
const PHOTO = {
  name: "sink.png",
  mimeType: "image/png",
  buffer: Buffer.from(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==",
    "base64",
  ),
};

let html: string;

test.beforeAll(async () => {
  html = await previewHtml("conversations-fixture.tsx", true);
});

/** A new chat on a phone, without the banner about notifications. */
async function openChat(page: Page, size = { width: 402, height: 812 }) {
  await page.setViewportSize(size);
  await page.route("**/team/chat", (r) => r.fulfill({ contentType: "text/html", body: html }));
  await page.route("**/api/**", (r) => {
    const path = new URL(r.request().url()).pathname;
    if (path.endsWith("/conversations/search")) {
      return r.fulfill({ json: { conversations: [{
        conversation_id: "older",
        preview: "Older chat",
        modality: "web_chat",
        updated_at: new Date().toISOString(),
      }] } });
    }
    if (path.endsWith("/older/messages")) {
      return r.fulfill({ json: {
        messages: Array.from({ length: 12 }, (_, i) => ({
          id: `m${i + 1}`,
          role: i % 2 ? "assistant" : "user",
          parts: [{ type: "text", text: `Message ${i + 1}` }],
        })),
        run: null,
        pending: [],
      } });
    }
    return r.fulfill({ json: {} });
  });
  await page.goto("http://localhost/team/chat");
  await page.getByTitle("New conversation").tap();
  await page.getByRole("button", { name: "Not now" }).tap();
  return page.getByPlaceholder("Ask Sernia AI anything...");
}

/** The iPhone keyboard covers the page without resizing it: only visualViewport shrinks. */
async function showAbove(page: Page, visible: number) {
  await page.evaluate((height) => {
    const viewport = window.visualViewport!;
    Object.defineProperty(viewport, "height", { value: height, configurable: true });
    viewport.dispatchEvent(new Event("resize"));
  }, visible);
}

for (const [phone, width, height, visible] of [
  ["an iPhone", 402, 812, 416],
  ["a small iPhone", 375, 597, 293],
] as const) {
  test(`a long message with a photo stays in reach above the keyboard of ${phone}`, async ({ page }) => {
    const box = await openChat(page, { width, height });
    const parts = [
      box,
      page.getByRole("button", { name: "Attach file" }),
      page.getByRole("button", { name: "Send message" }),
    ];
    const suggestion = page.getByText("Browse team knowledge");
    const scroll = () => box.evaluate((el) => ({
      above: Math.round(el.scrollTop),
      // Half a line or less is the box's own padding.
      below: Math.max(0, Math.round(el.scrollHeight - el.clientHeight - el.scrollTop) - 12),
    }));
    await expect(suggestion).toBeVisible();

    await page.locator('input[type="file"]').setInputFiles(PHOTO);
    await box.tap();
    await showAbove(page, visible);
    await page.keyboard.insertText(DRAFT);
    await expect.poll(async () => {
      const places = await Promise.all(parts.map((part) => part.boundingBox()));
      return Math.max(...places.map((place) => place!.y + place!.height));
    }).toBeLessThanOrEqual(visible);
    expect((await box.boundingBox())!.height).toBeGreaterThan(100); // Four lines or more.
    await expect.poll(async () => (await scroll()).below).toBe(0); // The caret is on the last line.
    await expect(suggestion).toBeHidden();

    // The first line is a scroll away. The caret is back in sight as the
    // keyboard closes, and as it opens again.
    await box.hover();
    await page.mouse.wheel(0, -1000);
    await expect.poll(async () => (await scroll()).above).toBe(0);
    for (const next of [height, visible]) {
      await showAbove(page, next);
      await expect.poll(async () => (await scroll()).below).toBe(0);
    }

    await box.fill("");
    await page.getByRole("button", { name: "Remove sink.png" }).tap();
    await expect(suggestion).toBeVisible();
  });
}

test("the conversation keeps its place while a long message is typed", async ({ page }) => {
  const box = await openChat(page);
  await page.getByLabel("Conversations", { exact: true }).tap();
  await page.getByText("Older chat").tap();
  const latest = page.getByText("Message 12", { exact: true });
  await latest.waitFor();
  await box.tap();
  await showAbove(page, 416);
  for (const line of DRAFT.split("\n")) {
    await page.keyboard.insertText(`${line}\n`);
    await expect.poll(async () => {
      const message = (await latest.boundingBox())!;
      return message.y > 0 && message.y + message.height <= (await box.boundingBox())!.y;
    }).toBe(true);
  }
});

test("an attached file shows its remove button without a mouse", async ({ page }) => {
  await openChat(page);
  await page.locator('input[type="file"]').setInputFiles(PHOTO);
  await expect(page.getByRole("button", { name: "Remove sink.png" })).toHaveCSS("opacity", "1");
});
