// Rental listings as the /api/rental-listings endpoints send and take it, and the
// small pieces of logic the edit screen needs: comparing edits, reading the
// server's reasons for refusing a save, and describing a change in history.
// Shapes mirror api/src/rental_listings/schema.py.

export const WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"] as const;
export type Weekday = (typeof WEEKDAYS)[number];

export const WEEKDAY_LABELS: Record<Weekday, string> = {
  mon: "Mon",
  tue: "Tue",
  wed: "Wed",
  thu: "Thu",
  fri: "Fri",
  sat: "Sat",
  sun: "Sun",
};

export interface PreferredWindow {
  days: Weekday[];
  start: string; // "HH:MM" or "HH:MM:SS"
  end: string;
}

export interface RentalListing {
  unit: string;
  address: string;
  asking_rent: number | null;
  next_lease_start_earliest: string | null; // "YYYY-MM-DD"
  next_lease_start_latest: string | null;
  virtual_tours_allowed: boolean;
  off_market_on: string | null;
  // Hours of notice before a showing of this unit, when its resident needs more
  // than the showing rules give. null uses the rules' notice.
  showing_notice_hours: number | null;
  show_with?: Record<string, { mode: "auto" | "offer"; reciprocal: boolean }>;
  resident_policy?: { mode: "normal" | "vacant" | "paused"; start?: string | null; end?: string | null };
  // The unit's Zillow ad: the page a lead sees, and the Rental Manager editor page.
  // For the team and Sernia AI's ad check; not shown to leads.
  zillow_listing_url_public_view: string;
  zillow_listing_url_internal_editor_view: string;
  preferred_showing_times: PreferredWindow[];
  // The Zillow ad's description as published, several lines. Told to leads.
  listing_description: string;
  public_facts: string[];
  internal_notes: string[];
}

/** The longest listing description the API saves, in characters (checks.py). */
export const MAX_DESCRIPTION_LENGTH = 5000;

/** Characters as the API counts them: an emoji is one, not two. */
export function characterCount(text: string): number {
  return [...text].length;
}

export interface ShowingRules {
  timezone: string;
  earliest_start: string;
  latest_start: string;
  blackout_dates: string[];
  // The least notice before a showing, in hours (24 unless changed).
  showing_notice_hours: number;
}

export interface RentalData {
  listings: RentalListing[];
  showing_rules: ShowingRules;
}

export interface Change {
  subject: string; // a unit's name, or SHOWING_RULES_SUBJECT
  changed_at: string;
  changed_by: string;
  source: string | null;
  snapshot: Record<string, unknown>;
}

export const SHOWING_RULES_SUBJECT = "showing_rules";

export function newListing(name: string): RentalListing {
  return {
    unit: name,
    address: "",
    asking_rent: null,
    next_lease_start_earliest: null,
    next_lease_start_latest: null,
    virtual_tours_allowed: false,
    off_market_on: null,
    showing_notice_hours: null,
    zillow_listing_url_public_view: "",
    zillow_listing_url_internal_editor_view: "",
    preferred_showing_times: [],
    listing_description: "",
    public_facts: [],
    internal_notes: [],
  };
}

/** "15:00:00" and "15:00" are the same time; the form's time inputs use the short form. */
export function shortTime(value: string): string {
  return value.slice(0, 5);
}

function cleanLines(lines: string[]): string[] {
  return lines.map((line) => line.trim()).filter(Boolean);
}

/**
 * The unit as it should be sent: text trimmed, blank lines dropped, days in
 * week order and times in one form. Two edits that differ only in those ways
 * are the same edit.
 */
export function cleanListing(unit: RentalListing): RentalListing {
  return {
    ...unit,
    unit: unit.unit.trim(),
    address: unit.address.trim(),
    zillow_listing_url_public_view: unit.zillow_listing_url_public_view.trim(),
    zillow_listing_url_internal_editor_view: unit.zillow_listing_url_internal_editor_view.trim(),
    next_lease_start_earliest: unit.next_lease_start_earliest || null,
    next_lease_start_latest: unit.next_lease_start_latest || null,
    off_market_on: unit.off_market_on || null,
    listing_description: unit.listing_description.trim(),
    preferred_showing_times: unit.preferred_showing_times.map((window) => ({
      days: WEEKDAYS.filter((day) => window.days.includes(day)),
      start: shortTime(window.start),
      end: shortTime(window.end),
    })),
    public_facts: cleanLines(unit.public_facts),
    internal_notes: cleanLines(unit.internal_notes),
  };
}

export function cleanRules(rules: ShowingRules): ShowingRules {
  return {
    ...rules,
    timezone: rules.timezone.trim(),
    earliest_start: shortTime(rules.earliest_start),
    latest_start: shortTime(rules.latest_start),
    blackout_dates: [...new Set(rules.blackout_dates.filter(Boolean))].sort(),
  };
}

export function sameListing(a: RentalListing, b: RentalListing): boolean {
  return JSON.stringify(cleanListing(a)) === JSON.stringify(cleanListing(b));
}

export function sameRules(a: ShowingRules, b: ShowingRules): boolean {
  return JSON.stringify(cleanRules(a)) === JSON.stringify(cleanRules(b));
}

/**
 * The link to open, when the text is an https zillow.com address; otherwise
 * null, so the screen never links somewhere the server would refuse to save.
 */
export function zillowHref(value: string): string | null {
  let url: URL;
  try {
    url = new URL(value.trim());
  } catch {
    return null;
  }
  const host = url.hostname.toLowerCase();
  const onZillow = host === "zillow.com" || host.endsWith(".zillow.com");
  return url.protocol === "https:" && onZillow && !url.username && !url.port ? url.href : null;
}

/** A unit is no longer on offer from its off-market date on. */
export function isOffMarket(unit: RentalListing, today: string): boolean {
  return unit.off_market_on !== null && unit.off_market_on <= today;
}

/** Switching back before saving restores the original date, including a future cutoff. */
export function offMarketDateForToggle(original: RentalListing, active: boolean, today: string): string | null {
  if (active === !isOffMarket(original, today)) return original.off_market_on;
  return active ? null : today;
}

/** The same calendar day as the lead agent and showing bookings, even when editing from abroad. */
export function localToday(timeZone: string, now: Date = new Date()): string {
  const parts = new Intl.DateTimeFormat("en-US", { timeZone, year: "numeric", month: "2-digit", day: "2-digit" })
    .formatToParts(now);
  const part = (type: string) => parts.find((entry) => entry.type === type)?.value;
  return `${part("year")}-${part("month")}-${part("day")}`;
}

export function marketDateLabel(day: string): string {
  return new Date(day).toLocaleDateString("en-US", { timeZone: "UTC", month: "short", day: "numeric", year: "numeric" });
}

/**
 * Why the server did not save, as lines to show. The rental unit endpoints
 * answer `{detail: {message, problems}}`; FastAPI's own type checks answer
 * `{detail: [{loc, msg}]}`; anything else falls back to the status.
 */
/** What an off-market date would cancel, from the API's 409 `cancels_showings`. */
export type Cancellations = { continuing?: number; showings: number; people: number; people_texted: number };

/** The counts when the save was refused because the person has not confirmed the cancellations, else null. */
export function cancellationsFrom(body: unknown): Cancellations | null {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (!detail || typeof detail !== "object" || (detail as { code?: unknown }).code !== "cancels_showings") return null;
  const { showings, people, people_texted, continuing } = detail as Record<string, unknown>;
  if (typeof showings !== "number" || typeof people_texted !== "number") return null;
  return {
    ...(typeof continuing === "number" ? { continuing } : {}),
    showings,
    people: typeof people === "number" ? people : people_texted,
    people_texted,
  };
}

/**
 * The body of a save. `agreed` is the counts the person was asked about: the
 * API saves only if they still hold, and otherwise asks again with new ones.
 */
export function listingSaveBody(
  listing: RentalListing,
  basedOn: RentalListing | null,
  agreed: Cancellations | null,
  archiveLeads = false,
): Record<string, unknown> {
  return {
    listing,
    ...(basedOn ? { based_on: basedOn } : {}),
    ...(agreed ? { confirm_cancellations: agreed } : {}),
    ...(basedOn && archiveLeads ? { archive_leads: true } : {}),
  };
}

/** "This cancels 2 showings and texts 3 people. Save?" */
export function cancellationQuestion(cancels: Cancellations): string {
  const showings = cancels.showings === 1 ? "1 showing" : `${cancels.showings} showings`;
  const people = cancels.people_texted === 1 ? "1 person" : `${cancels.people_texted} people`;
  if (cancels.continuing)
    return (
      "This removes the unit from " +
      showings +
      " and texts " +
      people +
      ". Shared visits for other apartments will keep their time and meeting place. Save?"
    );
  return `This cancels ${showings} and texts ${people}. Save?`;
}

export function problemsFrom(status: number, body: unknown): { message: string; problems: string[] } {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const { message, problems } = detail as { message?: unknown; problems?: unknown };
    return {
      message: typeof message === "string" ? message : "Not saved.",
      problems: Array.isArray(problems) ? problems.map(String) : [],
    };
  }
  if (Array.isArray(detail)) {
    return {
      message: "Not saved.",
      problems: detail.map((item) => {
        const { loc, msg } = item as { loc?: unknown[]; msg?: string };
        // loc is ["body", "unit", "asking_rent"]; the field name is what a person needs.
        const field = (loc ?? []).filter((part) => part !== "body").slice(1).join(".");
        return field ? `${field}: ${msg}` : String(msg);
      }),
    };
  }
  if (typeof detail === "string") return { message: detail, problems: [] };
  if (status === 401) return { message: "You are signed out. Sign in again.", problems: [] };
  return { message: `Request failed (${status}).`, problems: [] };
}

const UNIT_FIELD_LABELS: Record<string, string> = {
  unit: "Name",
  address: "Address",
  asking_rent: "Asking rent",
  next_lease_start_earliest: "Next lease: earliest start",
  next_lease_start_latest: "Next lease: latest start",
  virtual_tours_allowed: "Virtual tours allowed",
  show_with: "Show together",
  resident_policy: "Resident notices",
  showing_notice_hours: "Notice before a showing (hours)",
  zillow_listing_url_public_view: "Zillow ad (public)",
  zillow_listing_url_internal_editor_view: "Zillow ad (editor)",
  preferred_showing_times: "Preferred showing times",
  listing_description: "Listing description",
  public_facts: "Public facts",
  internal_notes: "Internal notes",
  timezone: "Time zone",
  earliest_start: "Earliest showing start",
  latest_start: "Latest showing start",
  blackout_dates: "Blackout dates",
};

function describeValue(value: unknown): string {
  if (value === null || value === undefined || value === "") return "none";
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (Array.isArray(value)) {
    if (value.length === 0) return "none";
    return value.map((item) => (typeof item === "object" ? describeWindow(item) : String(item))).join(", ");
  }
  if (typeof value === "object") {
    const policy = value as RentalListing["resident_policy"];
    if (policy?.mode === "paused") return "paused " + policy.start + " through " + policy.end;
    if (policy?.mode === "vacant") return "confirmed vacant";
    if (policy?.mode === "normal") return "normal";
    return (
      Object.entries(value)
        .map(
          ([key, rule]) =>
            key + " (" + (rule.mode === "auto" ? "automatic" : "offer") + (rule.reciprocal ? ", both ways" : "") + ")",
        )
        .join(", ") || "none"
    );
  }
  return String(value);
}

export function describeWindow(window: PreferredWindow): string {
  const days = WEEKDAYS.filter((day) => window.days.includes(day)).map((day) => WEEKDAY_LABELS[day]);
  return `${days.join("/")} ${shortTime(window.start)}–${shortTime(window.end)}`;
}

const LINE_FIELDS = new Set(["public_facts", "internal_notes", "blackout_dates"]);
// Text too long to show whole in a history line. A snapshot saved before the
// field existed has none, which reads as empty.
const LONG_TEXT_FIELDS = new Set(["listing_description"]);

function describeLongText(label: string, was: unknown, now: unknown): string | null {
  const before = typeof was === "string" ? was : "";
  const after = typeof now === "string" ? now : "";
  if (before === after) return null;
  const size = (text: string) => characterCount(text).toLocaleString("en-US");
  if (!before) return `${label}: added (${size(after)} characters)`;
  if (!after) return `${label}: removed`;
  return `${label}: changed (${size(before)} → ${size(after)} characters)`;
}

/**
 * What one saved change did, as short lines, by comparing its snapshot with
 * the one before it. With no earlier snapshot, the change created the record.
 */
export function describeChange(
  after: Record<string, unknown>,
  before: Record<string, unknown> | null,
): string[] {
  if (before === null) return ["Created"];
  const lines: string[] = [];
  for (const field of Object.keys({ ...before, ...after })) {
    const was = before[field];
    const now = after[field];
    if (JSON.stringify(was) === JSON.stringify(now)) continue;
    if (field === "off_market_on") {
      if (typeof now === "string") lines.push(`Off market starting ${marketDateLabel(now)}`);
      else if (typeof was === "string") lines.push(`Active (removed off-market date of ${marketDateLabel(was)})`);
      continue;
    }
    const label = UNIT_FIELD_LABELS[field] ?? field;
    if (LONG_TEXT_FIELDS.has(field)) {
      const line = describeLongText(label, was, now);
      if (line) lines.push(line);
      continue;
    }
    if (LINE_FIELDS.has(field) && Array.isArray(was) && Array.isArray(now)) {
      const added = now.filter((line) => !was.includes(line));
      const removed = was.filter((line) => !now.includes(line));
      for (const line of added) lines.push(`${label}: added “${line}”`);
      for (const line of removed) lines.push(`${label}: removed “${line}”`);
      if (!added.length && !removed.length) lines.push(`${label}: reordered`);
      continue;
    }
    lines.push(`${label}: ${describeValue(was)} → ${describeValue(now)}`);
  }
  return lines.length ? lines : ["No change"];
}

/**
 * Each change with what it did. `changes` is newest first, as the history
 * endpoint sends it. `complete` says the list reaches back to the first
 * change; when it does not, the oldest change shown is compared with nothing
 * and is labelled as such rather than as "Created".
 */
export function describeHistory(
  changes: Change[],
  complete: boolean,
): { change: Change; lines: string[] }[] {
  return changes.map((change, index) => {
    // The previous change to the same record is the next older one with its subject.
    const previous = changes
      .slice(index + 1)
      .find((older) => older.subject.toLowerCase() === change.subject.toLowerCase());
    if (previous) return { change, lines: describeChange(change.snapshot, previous.snapshot) };
    if (!complete) return { change, lines: ["Earlier changes not shown"] };
    const first = change.subject === SHOWING_RULES_SUBJECT ? "First saved" : "Created";
    return { change, lines: [first] };
  });
}
