import { htmlFromArgs, messageFromArgs } from "~/sites/team/lib/approval-edits";
import { LEAD_REPLY } from "~/sites/team/lib/lead-hand-off";

// What an approval card says about a waiting call besides its message: the
// other arguments, as labelled lines a person can read. No React here.

export interface DetailRow {
  label: string;
  value: string;
  /** Where to look at the thing itself. */
  href?: string;
}

type Args = Record<string, unknown>;

/** What the server worked out the call would do, which the person approves. */
const EFFECTS = ["effect", "off_market_effect"];
/** Bookkeeping. It stays under Technical details. */
const INTERNAL = ["scheduled_item_key", "reply_to_message_id", "source_message_id"];
/** Said elsewhere on the card or its page. */
const SHOWN: Record<string, string[]> = {
  quo_create_contact: ["first_name", "last_name", "company", "phone_numbers"],
  quo_update_contact: ["id", "company", "phone_numbers"],
  [LEAD_REPLY]: ["why", "team_notes"],
};

export function approvalEffect(args: Args): string {
  const effect = EFFECTS.map((key) => args[key]).find((value) => typeof value === "string");
  return (effect as string | undefined) ?? "";
}

/** Every argument the card does not show another way. None is left out unsaid. */
export function approvalRows(toolName: string, args: Args): DetailRow[] {
  const shown = new Set([...EFFECTS, ...INTERNAL, ...(SHOWN[toolName] ?? [])]);
  const { key } = messageFromArgs(args);
  if (key) shown.add(key).add("subject");
  if (htmlFromArgs(args)) shown.add("body_html");
  // The title of a text or an email names a single recipient in full.
  if (/(send|schedule)_(sms|email)$/.test(toolName) && [args.to].flat().length === 1) shown.add("to");

  let entries = Object.entries(args).filter(([name]) => !shown.has(name));
  // A call with everything inside one object, such as a calendar event.
  if (entries.length === 1 && isObject(entries[0][1])) entries = Object.entries(entries[0][1]);

  // Who it goes to comes first.
  entries.sort(([a], [b]) => Number(b === "to") - Number(a === "to"));

  const rows: DetailRow[] = [];
  const empty: string[] = [];
  for (const [name, value] of entries) {
    const label = labelText(name);
    const words = valueText(value);
    if (!words) empty.push(label.toLowerCase());
    else if (name === "task_id" && toolName.startsWith("clickup_"))
      rows.push({ label: "Task", value: words, href: `https://app.clickup.com/t/${encodeURIComponent(words)}` });
    else rows.push({ label, value: words });
  }
  // An empty value can clear a field, so it is named too.
  if (empty.length) rows.push({ label: "Left empty", value: empty.join(", ") });
  return rows;
}

/** "add_assignee_ids" as "Add assignee IDs" */
function labelText(name: string): string {
  const words = name.replace(/_/g, " ").replace(/\b(id|url)(s?)\b/g, (_, word, s) => word.toUpperCase() + s);
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function valueText(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (Array.isArray(value)) return value.map(valueText).filter(Boolean).join(value.some(isObject) ? "\n" : ", ");
  if (isObject(value)) return objectText(value);
  return dateText(String(value).trim());
}

/** {name: "work", value: "ana@example.com"} as "ana@example.com (work)"; any other as "Days: mon, Start: 10:00". */
function objectText(value: Args): string {
  const parts = Object.entries(value)
    .map(([name, inner]) => ({ name, words: valueText(inner) }))
    .filter(({ words }) => words);
  const says = (part: (typeof parts)[number]) => (part.name === "name" ? part.words : `${labelText(part.name)}: ${part.words}`);
  const main = parts.find(({ name }) => name === "value" || name === "email");
  if (!main) return parts.map(says).join(", ");
  const rest = parts.filter((part) => part !== main).map(says);
  return rest.length ? `${main.words} (${rest.join(", ")})` : main.words;
}

/** "2026-12-28T14:00:00-05:00" as "Mon, Dec 28, 2026, 2:00 PM (UTC-05:00)": the time as written, never converted. */
function dateText(value: string): string {
  const match = /^(\d{4}-\d\d-\d\d)(?:T(\d\d:\d\d)(?::\d\d(?:\.\d+)?)?(Z|[+-]\d\d:\d\d)?)?$/.exec(value);
  const at = match && new Date(`${match[1]}T${match[2] ?? "00:00"}Z`);
  if (!at || Number.isNaN(at.getTime())) return value;
  const words = at.toLocaleString("en-US", {
    timeZone: "UTC",
    weekday: "short",
    month: "short",
    day: "numeric",
    year: "numeric",
    ...(match[2] ? { hour: "numeric", minute: "2-digit" } : {}),
  });
  return match[3] ? `${words} (UTC${match[3] === "Z" ? "" : match[3]})` : words;
}

function isObject(value: unknown): value is Args {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
