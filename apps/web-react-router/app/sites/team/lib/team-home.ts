import { relayAction, unreadableArgs } from "~/sites/team/lib/approval-edits";
import { LEAD_NEEDS_A_PERSON, LEAD_REPLY } from "~/sites/team/lib/lead-hand-off";
import { leadThreadPath } from "~/sites/team/lib/lead-inbox";
import type { ConversationSummary, PendingCall } from "~/sites/team/lib/sernia-conversations";
import { dueLabel, type TasksView, type TaskSource } from "~/sites/team/lib/team-tasks";

// What the team home and the navigation count: the approvals waiting on a
// person (GET /api/sernia-ai/workflow/pending) and the open tasks
// (GET /api/team-tasks). No React here.

/** How many conversations with an approval waiting the team home lists. */
export const APPROVALS_SHOWN = 5;

export type Approvals = {
  /** Conversations with a step waiting for someone to approve or reject it. */
  count: number;
  /** The most recently updated of them, at most APPROVALS_SHOWN. */
  first: ConversationSummary[];
  /** Every one of them, for the chat's conversation list to mark. */
  ids: string[];
  /** Earlier file-only requests are still readable, but have no executable action. */
  retired?: ConversationSummary[];
  /** Older decisions can predate the searchable sidebar. Keep direct links. */
  remaining?: ConversationSummary[];
};

/**
 * The conversations the pending list returned, most recent first. The list
 * has only conversations with an approval waiting; `has_pending` is checked
 * again in case an older API answers with others.
 */
export function approvalsFrom(conversations: ConversationSummary[], shown = APPROVALS_SHOWN): Approvals {
  const pending = conversations
    .filter((conversation) => conversation.has_pending !== false)
    .sort((a, b) => stamp(b) - stamp(a));
  const retired: ConversationSummary[] = [];
  const waiting: ConversationSummary[] = [];
  for (const conversation of pending) {
    const calls = conversation.pending;
    const fileOnly = calls?.length && calls.every((call) => call.tool_name.startsWith("workspace_"));
    (fileOnly ? retired : waiting).push(conversation);
  }
  return {
    ...(retired.length ? { retired } : {}),
    ...(waiting.length > shown ? { remaining: waiting.slice(shown) } : {}),
    count: waiting.length,
    first: waiting.slice(0, shown),
    ids: waiting.map((conversation) => conversation.conversation_id),
  };
}

function stamp(conversation: ConversationSummary): number {
  const time = Date.parse(conversation.updated_at ?? conversation.created_at ?? "");
  return Number.isNaN(time) ? 0 : time;
}

export type TaskCounts = {
  /** Tasks not yet completed. */
  open: number;
  /** Open tasks whose date has passed, by calendar day in the reader's time zone. */
  overdue: number;
  /** Sources that could not be read, or were cut short: the counts may be low. */
  partial: TaskSource[];
};

export function taskCounts(view: Pick<TasksView, "tasks" | "unavailable" | "incomplete">, now: Date, timeZone?: string): TaskCounts {
  const open = view.tasks.filter((task) => task.mine && !task.completed);
  return {
    open: open.length,
    overdue: open.filter((task) => dueLabel(task.due, now, timeZone).tone === "overdue").length,
    partial: [...new Set([...view.unavailable, ...view.incomplete])],
  };
}

/** "2 to approve" */
export function approvalsText(count: number): string {
  return count === 0 ? "Nothing to approve" : `${count} to approve`;
}

/** "14 open" or "14+ open" where a source was not read whole. */
export function openText(counts: TaskCounts): string {
  if (counts.open === 0) return counts.partial.length ? "Tasks not read" : "No tasks assigned to you";
  return `${counts.open}${counts.partial.length ? "+" : ""} assigned to you`;
}

/** "14 open, 3 overdue" */
export function tasksText(counts: TaskCounts): string {
  return counts.overdue ? `${openText(counts)}, ${counts.overdue} overdue` : openText(counts);
}

/** Where to decide one conversation: a Zillow lead's page, or the chat. */
export function conversationHref(conversationId: string, leadThreadId?: string | null): string {
  if (leadThreadId) return leadThreadPath(leadThreadId);
  return `/team/chat?id=${encodeURIComponent(conversationId)}`;
}

/** Who a conversation is with, when it says. */
export function conversationWith(conversation: ConversationSummary): string | null {
  const who = conversation.trigger_contact_name || conversation.participant || null;
  return who === "Unknown" ? null : who;
}

/** An approval on the team home: what waits, and where it came from. */
export type ApprovalCard = { title: string; detail: string };

/**
 * A lead's run: "Casey Lee · 324-11", then the draft or question and the email
 * it answers. Anything else: the waiting call ("Text to (412) 555-0123"), then
 * what it says, else how the conversation started. A call whose arguments
 * cannot be read comes first, as one that needs inspection.
 */
export function approvalCard(conversation: ConversationSummary): ApprovalCard {
  const calls = conversation.pending ?? [];
  const email = conversation.preview ? `“${conversation.preview}”` : "";
  const unreadable = calls.find((call) => unreadableArgs(call.args) !== null);
  if (conversation.lead_thread_id) {
    const title = conversation.title || conversation.participant || "Zillow lead";
    if (unreadable) return { title, detail: describeCall(unreadable).action };
    const question = calls.find((call) => call.tool_name === LEAD_NEEDS_A_PERSON);
    const draft = calls.some((call) => call.tool_name === LEAD_REPLY);
    return {
      title,
      detail:
        draft || !question
          ? email
            ? `Draft reply to ${email}`
            : "Draft reply"
          : `Needs the team: ${describeCall(question).says || email}`.trim(),
    };
  }
  const who = conversationWith(conversation);
  const from =
    conversation.trigger_source === "scheduled_check"
      ? "Scheduled check"
      : [who, conversation.preview].filter(Boolean).join(": ");
  if (!calls.length) {
    return { title: conversation.preview || "Empty conversation", detail: who ?? "" };
  }
  const first = describeCall(unreadable ?? calls[0]);
  const more = calls.length > 1 ? ` and ${calls.length - 1} more` : "";
  return { title: `${first.action}${more}`, detail: first.says ? `“${first.says}”` : from };
}

/** One waiting call: what it does ("Email to ana@example.com") and what it says ("Lease renewal"). */
export function describeCall(call: PendingCall): { action: string; says: string } {
  const words = call.tool_name.replace(/_/g, " ").trim();
  if (unreadableArgs(call.args) !== null) return { action: `Needs inspection: unreadable ${words || "step"}`, says: "" };
  const args = (call.args ?? {}) as Record<string, unknown>;
  const does = (action: string, says: unknown = "") => ({ action, says: text(says) });
  // The agent's tools carry their product's name: quo_send_sms, google_send_email.
  const name = call.tool_name.replace(/^(quo|google)_/, "");
  switch (name) {
    case "agent_share":
      return does(relayAction(args), args.text);
    case "send_email":
    case "schedule_email":
      return does(
        `${name === "schedule_email" ? "Scheduled email" : "Email"} to ${list(args.to).join(", ")}`.trim(),
        args.subject,
      );
    case "send_sms":
    case "schedule_sms": {
      const to = list(args.to);
      const whom = to.length > 1 ? `${to.length} people` : phoneText(to[0] ?? "");
      return does(`${name === "schedule_sms" ? "Scheduled text" : "Text"} to ${whom}`.trim(), args.message);
    }
    case "mass_text_tenants":
      return does("Text tenants", args.message);
    case "save_email_draft":
      return does("Save an email draft", args.subject);
    case "rental_listing_update":
      return does(`${args.create ? "Add" : "Change"} listing ${text(args.unit)}`.trim());
    case "create_calendar_event":
      return does("Calendar invite", (args.event as { summary?: unknown } | undefined)?.summary);
    case "delete_calendar_event_tool":
      return does("Delete a calendar event");
    case "showing_book":
      return does(`Book a showing of ${text(args.unit)}`.trim(), args.effect);
    case "showing_cancel":
      return does("Cancel a showing", args.effect);
    case "showing_add_unit":
      return does(`Add ${text(args.unit)} to a showing`, args.effect);
    case "create_task":
      return does("New Quo task");
    case "update_task":
      return does("Change a Quo task");
    case "delete_task":
      return does("Delete a Quo task");
    case "clickup_create_task":
      return does("New ClickUp task", args.name);
    case "clickup_update_task":
    case "clickup_set_task_custom_field":
      return does("Change a ClickUp task", args.name);
    case "clickup_delete_task":
      return does("Delete a ClickUp task");
    case "create_contact":
      return does(`New Quo contact ${[args.first_name, args.last_name].map(text).join(" ")}`.trim());
    case "update_contact":
      return does("Change a Quo contact");
    case "deleteContact_v1":
      return does("Delete a Quo contact");
    case LEAD_REPLY:
      return does("Draft reply to a lead");
    case LEAD_NEEDS_A_PERSON:
      return does("Lead needs the team", args.question);
    default:
      return does(words ? words[0].toUpperCase() + words.slice(1) : "Approve a step");
  }
}

/** "+14125550123" as "(412) 555-0123"; any other number as given. */
export function phoneText(value: string): string {
  const us = /^\+1(\d{3})(\d{3})(\d{4})$/.exec(value.trim());
  return us ? `(${us[1]}) ${us[2]}-${us[3]}` : value.trim();
}

function text(value: unknown): string {
  return typeof value === "string" ? value.replace(/\s+/g, " ").trim() : "";
}

function list(value: unknown): string[] {
  return (Array.isArray(value) ? value : [value]).map(text).filter(Boolean);
}
