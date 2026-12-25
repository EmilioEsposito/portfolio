import { expect, test } from "@playwright/test";
import { previewHtml } from "./staff-preview.ts";

let html: string;

test.beforeAll(async () => {
  html = await previewHtml("knowledge-fixture.tsx");
});

const original = {
  id: "v1", actor: "migration", origin: "import", created_at: "2026-01-14T16:00:00Z",
  published_at: "2026-01-14T16:00:00Z", current_id: "v1", title: "Inspection guide",
  slug: "areas/inspections.md", description: "What to check before a walkthrough.",
  kind: "reference", visibility: "team", content: "# Walkthrough\n\n- Inspect the **locks**.",
};

for (const width of [375, 1280]) {
  test("knowledge revision review and publication at " + width + "px", async ({ page }) => {
    let published = false;
    const edit = "Check the windows.\n\n![Do not load](https://tracking.invalid/image)\n<script>document.title='oops'</script>";
    const draft = { ...original, id: "v2", published_at: null, base_revision_id: "v1", content: edit,
      diff: "-Check the locks.\n+Check the windows.", origin: "editor" };
    const tracking: string[] = [];
    await page.setViewportSize({ width, height: 864 });
    await page.route("https://tracking.invalid/**", (r) => { tracking.push(r.request().url()); return r.abort(); });
    await page.route("**/team/knowledge", (r) => r.fulfill({ contentType: "text/html", body: html }));
    await page.route("**/api/sernia-knowledge/**", (r) => {
      const path = new URL(r.request().url()).pathname;
      if (path.endsWith("/browse")) return r.fulfill({ json: {
        can_edit: true, documents: [original], drafts: published ? [] : [draft],
      } });
      if (path.endsWith("/revisions/v1")) return r.fulfill({ json: { ...original, history: [original] } });
      if (path.endsWith("/revisions/v2")) return r.fulfill({ json: {
        ...draft, history: [original], published_at: published ? original.published_at : null,
        current_id: published ? "v2" : "v1",
      } });
      if (path.endsWith("/drafts")) {
        expect(r.request().postDataJSON()).toMatchObject({
          base_revision_id: "v1", content: edit, slug: original.slug, visibility: "team",
        });
        return r.fulfill({ json: { id: "v2" } });
      }
      if (path.endsWith("/drafts/v2/publish")) {
        expect(r.request().postDataJSON()).toEqual({});
        published = true;
        return r.fulfill({ json: { id: "v2" } });
      }
      return r.abort();
    });
    await page.goto("http://localhost/team/knowledge");
    await page.getByRole("button", { name: /Inspection guide/ }).click();
    await expect(page.getByText("locks", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Edit", exact: true }).click();
    await page.getByLabel("Markdown").fill(edit);
    await page.getByRole("button", { name: "Save draft" }).click();
    await expect(page.getByText("+Check the windows.", { exact: true })).toBeVisible();
    expect(published).toBe(false);
    await page.getByRole("button", { name: "Preview", exact: true }).click();
    await expect(page.getByText("Check the windows.", { exact: true })).toBeVisible();
    expect(await page.title()).not.toEqual("oops");
    expect(tracking).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.getByRole("button", { name: "Publish", exact: true }).click();
    await expect(page.getByText("Document published.")).toBeVisible();
    expect(published).toBe(true);
    await expect(page.getByRole("button", { name: "Publish", exact: true })).toHaveCount(0);
  });
}

test("a staff reader can search but cannot edit or open an unpublished revision", async ({ page }) => {
  await page.route("**/team/knowledge*", (r) => r.fulfill({ contentType: "text/html", body: html }));
  await page.route("**/api/sernia-knowledge/**", (r) => {
    if (r.request().url().endsWith("/browse"))
      return r.fulfill({ json: {
        can_edit: false,
        documents: r.request().postDataJSON().query === "missing" ? [] : [original],
        drafts: [],
      } });
    if (r.request().url().endsWith("/v1")) return r.fulfill({ json: { ...original, history: [] } });
    return r.fulfill({ status: 404, json: { detail: "Document not found." } });
  });
  await page.goto("http://localhost/team/knowledge");
  await expect(page.getByText("locks", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: /Edit|Drafts|New document|History/ })).toHaveCount(0);
  await page.getByRole("searchbox").fill("missing");
  await expect(page.getByText("No documents found.")).toBeVisible();
  await page.goto("http://localhost/team/knowledge?revision=unpublished");
  await expect(page.getByRole("alert")).toHaveText("Document not found.");
});

test("a new instruction starts private and requires an explicit publishing step", async ({ page }) => {
  let draft: Record<string, unknown> | undefined;
  await page.route("**/team/knowledge*", (r) => r.fulfill({ contentType: "text/html", body: html }));
  await page.route("**/api/sernia-knowledge/**", (r) => {
    const url = r.request().url();
    if (url.endsWith("/browse")) return r.fulfill({ json: {
      can_edit: true, documents: [], drafts: draft ? [draft] : [],
    } });
    if (url.endsWith("/drafts")) {
      draft = { ...r.request().postDataJSON(), id: "v3", origin: "editor", current_id: null,
        actor: "admin", created_at: original.created_at, published_at: null, history: [], diff: "+Guide" };
      return r.fulfill({ json: { id: "v3" } });
    }
    if (url.endsWith("/revisions/v3")) return r.fulfill({ json: draft });
    return r.abort();
  });
  await page.goto("http://localhost/team/knowledge");
  await page.getByRole("button", { name: "New document" }).click();
  await page.getByLabel("Title").fill("Winter checklist");
  await page.getByLabel("Type").selectOption("instruction");
  await expect(page.getByLabel("Access")).toHaveValue("private");
  await expect(page.getByLabel("Document path")).toHaveValue("instructions/winter-checklist.md");
  await page.getByLabel("Markdown").fill("Guide");
  await page.getByRole("button", { name: "Save draft" }).click();
  await expect(page.getByText("This will be visible only to the administrator.")).toBeVisible();
  expect(draft).toMatchObject({ base_revision_id: null, kind: "instruction", visibility: "private" });
  await expect(page.getByRole("link", { name: "Ask AI" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Publish", exact: true })).toBeVisible();
});

test("a direct link to a stale draft cannot publish over a newer version", async ({ page }) => {
  const stale = { ...original, id: "old", base_revision_id: "prior", published_at: null, origin: "agent",
    history: [original], diff: "+Check the frames." };
  await page.route("**/team/knowledge*", (r) => r.fulfill({ contentType: "text/html", body: html }));
  await page.route("**/api/sernia-knowledge/**", (r) => {
    if (r.request().url().endsWith("/browse")) return r.fulfill({ json: {
      can_edit: true, documents: [original], drafts: [stale],
    } });
    return r.fulfill({ json: r.request().url().endsWith("/old") ? stale : original });
  });
  await page.goto("http://localhost/team/knowledge?revision=old");
  await expect(page.getByText("A newer version is live")).toBeVisible();
  await expect(page.getByRole("button", { name: /Drafts/ })).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("button", { name: "Publish", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "Open current version" }).click();
  await expect(page.getByText("locks", { exact: true })).toBeVisible();
});

test("a report correction preserves the original source for review", async ({ page }) => {
  const report = { id: "original", content: "December.", subject: "Inspection", category: "Timing",
    actor: "check", source_type: "gmail", source_id: "fixture-id", created_at: original.created_at };
  const correction = { ...report, id: "updated", source_type: "team", supersedes_id: "original", content: "November." };
  let corrected = false;
  await page.route("**/team/knowledge*", (r) => r.fulfill({ contentType: "text/html", body: html }));
  await page.route("**/api/sernia-knowledge/**", (r) => {
    const url = r.request().url();
    if (url.endsWith("/browse")) return r.fulfill({ json: { can_edit: true, documents: [], drafts: [] } });
    if (url.endsWith("/observations/original/correct")) {
      expect(r.request().postDataJSON()).toEqual({ content: correction.content });
      corrected = true;
      return r.fulfill({ json: { id: "updated" } });
    }
    const items = corrected ? r.request().postDataJSON().include_prior ? [correction, report] : [correction] : [report];
    return r.fulfill({ json: { items, has_more: false } });
  });
  await page.goto("http://localhost/team/knowledge");
  await page.getByRole("button", { name: "Reports" }).click();
  await page.getByRole("button", { name: "Correct report" }).click();
  await page.getByLabel("Correction").fill(correction.content);
  await page.getByRole("button", { name: "Save correction" }).click();
  await expect(page.getByText(correction.content)).toBeVisible();
  await expect(page.getByText(report.content)).toHaveCount(0);
  await page.getByLabel("Include earlier reports").check();
  await expect(page.getByText(report.content)).toBeVisible();
});
