/**
 * Edits made to a message on an approval card, and what they change in the
 * tool call when it is approved. The API lays these values over the call's
 * own arguments (api/src/agent_conversations/hitl.py).
 */

/** What the person changed on one card. Nothing set means the draft goes as written. */
export interface MessageEdit {
  /** The text, for a text message or a plain email; the plain-text version of an edited HTML email. */
  editedBody?: string;
  /** The edited HTML body of an email that has one. */
  editedHtml?: string;
}

type Args = Record<string, unknown> | null | undefined;

/**
 * The stored text of a call's arguments when they are not a JSON object, or
 * null when they can be read. The pending list has that text as it is. In a
 * chat message PydanticAI wraps it, as `{ INVALID_JSON: text }`.
 */
export function unreadableArgs(args: unknown): string | null {
  if (typeof args === "string") return args;
  if (!args || typeof args !== "object" || Object.keys(args).length !== 1) return null;
  const text = (args as Record<string, unknown>).INVALID_JSON;
  return typeof text === "string" ? text : null;
}

/** Keep the team queue and the final review card explicit about the destination. */
export function relayAction(args: Args): string {
  const recipient = typeof args?.recipient_name === "string" ? args.recipient_name.trim() : "";
  if (!recipient) return "Review Sernia Relay action";
  switch (args?.action) {
    case "send": return `Message to ${recipient}`;
    case "reply": return `Final reply to ${recipient}`;
    case "post": return `Board post with ${recipient}`;
    case "comment": return `Board comment with ${recipient}`;
    case "task": return `Shared task with ${recipient}`;
    default: return `Share with ${recipient}`;
  }
}

/** The message in a tool call's arguments, and which argument holds it. */
export function messageFromArgs(args: Args): { key: string; value: string } {
  if (typeof args?.recipient_name === "string" && typeof args.text === "string")
    return { key: "text", value: args.text };
  if (typeof args?.message === "string") return { key: "message", value: args.message };
  if (typeof args?.body === "string") return { key: "body", value: args.body };
  return { key: "", value: "" };
}

/** An email's HTML body, or "" when the email is plain text or the call is not an email. */
export function htmlFromArgs(args: Args): string {
  const html = args?.body_html;
  return typeof html === "string" && html.trim() !== "" ? html : "";
}

/**
 * The arguments to replace when the call is approved, or undefined to send
 * the draft as written. An HTML email's recipients read the HTML, so its
 * edit replaces both bodies; changing the text alone would send the old email.
 */
export function overrideArgs(args: Args, edit: MessageEdit): Record<string, string> | undefined {
  const { key, value } = messageFromArgs(args);
  if (htmlFromArgs(args) !== "") {
    if (edit.editedHtml === undefined) return undefined;
    return { body_html: edit.editedHtml, body: edit.editedBody ?? value };
  }
  if (key === "" || !edit.editedBody || edit.editedBody === value) return undefined;
  return { [key]: edit.editedBody };
}
