import assert from "node:assert/strict";
import test from "node:test";
import { approvalEffect, approvalRows } from "~/sites/team/lib/approval-details";
import { describeCall } from "~/sites/team/lib/team-home";

// What an approval card says about a call besides its message.

const rows = (tool: string, args: Record<string, unknown>) =>
  approvalRows(tool, args).map(({ label, value }) => [label, value]);
const title = (tool_name: string, args: Record<string, unknown>) =>
  describeCall({ tool_call_id: "call", tool_name, args }).action;

test("a task change shows its fields and links the task", () => {
  assert.deepEqual(
    approvalRows("clickup_update_task", { task_id: "abc123", due_date: "2026-12-28", add_assignee_ids: [1, 2] }),
    [
      { label: "Task", value: "abc123", href: "https://app.clickup.com/t/abc123" },
      { label: "Due date", value: "Mon, Dec 28, 2026" },
      { label: "Add assignee IDs", value: "1, 2" },
    ],
  );
  // Quo's task IDs are not ClickUp's.
  assert.deepEqual(approvalRows("quo_delete_task", { task_id: "TK1" }), [{ label: "Task ID", value: "TK1" }]);
});

test("an empty value can clear a field, so it is named", () => {
  assert.deepEqual(rows("clickup_update_task", { status: "done", description: "", priority: null, name: [] }), [
    ["Status", "done"],
    ["Left empty", "description, priority, name"],
  ]);
});

test("every recipient shows, in the title or in full below it", () => {
  const message = "Hello";
  assert.equal(title("quo_send_sms", { to: "+14125550123", message }), "Text to (412) 555-0123");
  assert.deepEqual(rows("quo_send_sms", { to: "+14125550123", message }), []);
  const group = { context: "Leak", message, to: ["+14125550123", "+14125550124"], scheduled_item_key: "k" };
  assert.equal(title("quo_send_sms", group), "Text to 2 people");
  assert.deepEqual(rows("quo_send_sms", group), [
    ["To", "+14125550123, +14125550124"],
    ["Context", "Leak"],
  ]);
  // Titles that do not name the recipient leave it to the lines.
  for (const tool of ["google_save_email_draft", "send_lead_reply"])
    assert.deepEqual(rows(tool, { to: ["casey@example.com"], subject: "Tour", body: message, body_html: "<p>Hello</p>" }), [
      ["To", "casey@example.com"],
    ]);
});

test("a calendar event reads as its own fields, with times as written", () => {
  const event = {
    summary: "Walkthrough",
    start: "2026-12-28T14:00:00-05:00",
    end: "2026-12-28T20:30:00Z",
    attendees: [{ email: "casey@example.com", optional: true }, { email: "ana@example.com" }],
    guests_can_see_other_guests: false,
  };
  assert.deepEqual(rows("google_create_calendar_event", { event }), [
    ["Summary", "Walkthrough"],
    ["Start", "Mon, Dec 28, 2026, 2:00 PM (UTC-05:00)"],
    ["End", "Mon, Dec 28, 2026, 8:30 PM (UTC)"],
    ["Attendees", "casey@example.com (Optional: Yes)\nana@example.com"],
    ["Guests can see other guests", "No"],
  ]);
});

test("a contact's other fields show beside its access warning", () => {
  const args = {
    first_name: "Casey",
    last_name: "Example",
    company: "Example Plumbing",
    phone_numbers: [{ value: "+14125550125" }],
    emails: [{ name: "work", value: "casey@example.com" }],
  };
  assert.equal(title("quo_create_contact", args), "New Quo contact Casey Example");
  assert.deepEqual(rows("quo_create_contact", args), [["Emails", "casey@example.com (work)"]]);
  // A renamed contact says so.
  assert.deepEqual(rows("quo_update_contact", { id: "CT1", first_name: "Casey" }), [["First name", "Casey"]]);
});

test("the effect the server worked out stands apart from the fields", () => {
  const effect = "This cancels 2 showings and texts 3 people.";
  const args = { unit: "12-3", off_market_on: "2027-01-15", off_market_effect: effect };
  assert.equal(approvalEffect(args), effect);
  assert.deepEqual(rows("rental_listing_update", args), [
    ["Unit", "12-3"],
    ["Off market on", "Fri, Jan 15, 2027"],
  ]);
  assert.equal(approvalEffect({ showing_id: 1, effect: null }), "");
});
