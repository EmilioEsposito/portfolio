import type { Route } from "./+types/listings";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useBlocker, useSearchParams } from "react-router";
import { useAuth } from "@clerk/react-router";
import {
  ChevronDown,
  ExternalLink,
  Globe,
  History,
  Loader2,
  Lock,
  Plus,
  RotateCcw,
  Save,
  X,
} from "lucide-react";
import { ShowTogether } from "~/sites/team/components/show-together";
import { teamTitle } from "~/sites/team/lib/team-meta";
import { Badge } from "~/components/ui/badge";
import { Button } from "~/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "~/components/ui/card";
import { Input } from "~/components/ui/input";
import { Label } from "~/components/ui/label";
import { Switch } from "~/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "~/components/ui/tabs";
import { Textarea } from "~/components/ui/textarea";
import {
  type Cancellations,
  type Change,
  type PreferredWindow,
  type RentalData,
  type RentalListing,
  type ShowingRules,
  MAX_DESCRIPTION_LENGTH,
  SHOWING_RULES_SUBJECT,
  WEEKDAY_LABELS,
  WEEKDAYS,
  cancellationQuestion,
  cancellationsFrom,
  characterCount,
  cleanRules,
  listingSaveBody,
  cleanListing,
  describeHistory,
  isOffMarket,
  localToday,
  marketDateLabel,
  newListing,
  offMarketDateForToggle,
  problemsFrom,
  sameRules,
  sameListing,
  shortTime,
  zillowHref,
} from "~/sites/team/lib/rental-listings";
import { cn } from "~/lib/utils";

const API_BASE = "/api/rental-listings";
const HISTORY_LIMIT = 50;

export function meta({}: Route.MetaArgs) {
  return [
    { title: teamTitle("Rental units") },
    {
      name: "description",
      content: "Edit each unit's listing and the showing rules.",
    },
  ];
}

// ---------------------------------------------------------------------------
// Talking to the API
// ---------------------------------------------------------------------------

type Refusal = { message: string; problems: string[] };
type Result<T> =
  | { ok: true; body: T }
  | { ok: false; refusal: Refusal; status: number; cancels?: Cancellations | null };

function useApi() {
  const { getToken } = useAuth();
  return useCallback(
    async <T,>(path: string, init: RequestInit = {}): Promise<Result<T>> => {
      try {
        const token = await getToken();
        const response = await fetch(`${API_BASE}${path}`, {
          ...init,
          headers: {
            Authorization: `Bearer ${token}`,
            ...(init.body ? { "Content-Type": "application/json" } : {}),
          },
        });
        const body = await response.json().catch(() => null);
        if (response.ok) return { ok: true, body: body as T };
        return {
          ok: false,
          status: response.status,
          refusal: problemsFrom(response.status, body),
          cancels: cancellationsFrom(body),
        };
      } catch (error) {
        const message = error instanceof Error ? error.message : "Network error";
        return { ok: false, status: 0, refusal: { message, problems: [] } };
      }
    },
    [getToken],
  );
}

// ---------------------------------------------------------------------------
// Small pieces
// ---------------------------------------------------------------------------

function RefusalBox({ refusal, onReload }: { refusal: Refusal; onReload?: () => void }) {
  return (
    <div
      role="alert"
      className="rounded-lg border border-red-300 bg-red-50 p-3 text-sm text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-400"
    >
      <p className="font-medium">{refusal.message}</p>
      {refusal.problems.length > 0 && (
        <ul className="mt-1 list-disc space-y-0.5 pl-5">
          {refusal.problems.map((problem) => (
            <li key={problem}>{problem}</li>
          ))}
        </ul>
      )}
      {onReload && (
        <Button variant="outline" size="sm" className="mt-2" onClick={onReload}>
          Load what is on file
        </Button>
      )}
    </div>
  );
}

function Field({
  id,
  label,
  hint,
  children,
  className,
}: {
  id: string;
  label: string;
  hint?: string;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("space-y-1.5", className)}>
      <Label htmlFor={id}>{label}</Label>
      {children}
      {hint && (
        <p id={`${id}-hint`} className="break-words text-xs text-muted-foreground">
          {hint}
        </p>
      )}
    </div>
  );
}

function ZillowLinkField({
  id,
  label,
  hint,
  value,
  onChange,
}: {
  id: string;
  label: string;
  hint: string;
  value: string;
  onChange: (value: string) => void;
}) {
  const href = zillowHref(value);
  return (
    <Field id={id} label={label} hint={hint}>
      <div className="flex gap-2">
        <Input
          id={id}
          type="url"
          inputMode="url"
          placeholder="https://www.zillow.com/…"
          aria-describedby={`${id}-hint`}
          value={value}
          onChange={(event) => onChange(event.target.value)}
        />
        {href && (
          <Button asChild variant="outline" size="sm" className="h-9 shrink-0 gap-1.5">
            <a href={href} target="_blank" rel="noopener noreferrer" aria-label={`Open ${label.toLowerCase()} on Zillow`}>
              <ExternalLink className="h-4 w-4" aria-hidden />
              Open
            </a>
          </Button>
        )}
      </div>
    </Field>
  );
}

function useSavedNotice() {
  const [justSaved, setJustSaved] = useState(false);
  useEffect(() => {
    if (!justSaved) return;
    const timeout = window.setTimeout(() => setJustSaved(false), 3000);
    return () => window.clearTimeout(timeout);
  }, [justSaved]);
  return [justSaved, setJustSaved] as const;
}

/**
 * Kept at the bottom of the screen while there is something to save or say,
 * so Save and the reasons for a refusal are in reach wherever the person is
 * editing.
 */
function SaveBar({
  dirty,
  saving,
  onSave,
  onReset,
  refusal,
  justSaved,
  onReload,
  saveLabel = "Save",
  resetLabel = "Undo edits",
}: {
  dirty: boolean;
  saving: boolean;
  onSave: () => void;
  onReset: () => void;
  refusal: { refusal: Refusal; stale: boolean } | null;
  justSaved: boolean;
  onReload: () => void;
  saveLabel?: string;
  resetLabel?: string;
}) {
  if (!dirty && !refusal && !justSaved) return null;
  return (
    <div className="@container sticky bottom-2 z-10 space-y-2 rounded-lg border bg-background/95 p-3 shadow-md backdrop-blur">
      {refusal && (
        <RefusalBox
          refusal={refusal.refusal}
          onReload={refusal.stale ? onReload : undefined}
        />
      )}
      <div className="flex flex-wrap items-center justify-end gap-2">
        <p role="status" className="mr-auto w-full text-sm @lg:w-auto">
          {dirty ? "Unsaved changes" : justSaved && <span className="font-medium text-emerald-700">Saved.</span>}
        </p>
        {dirty && (
          <Button variant="outline" size="sm" className="gap-1.5 px-2 @xs:px-3" onClick={onReset} disabled={saving}>
            <RotateCcw className="hidden size-3.5 @xs:block" />
            {resetLabel}
          </Button>
        )}
        {dirty && (
          <Button size="sm" className="gap-1.5 px-2 @xs:px-3" onClick={onSave} disabled={saving}>
            {saving ? <Loader2 className="size-3.5 animate-spin" /> : <Save className="hidden size-3.5 @xs:block" />}
            {saveLabel}
          </Button>
        )}
      </div>
    </div>
  );
}

/** One line per fact or note, each its own input. Blank lines are dropped on save. */
function LinesEditor({
  id,
  lines,
  onChange,
  addLabel,
  placeholder,
}: {
  id: string;
  lines: string[];
  onChange: (lines: string[]) => void;
  addLabel: string;
  placeholder: string;
}) {
  const setLine = (index: number, value: string) =>
    onChange(lines.map((line, at) => (at === index ? value : line)));
  const kind = addLabel.replace(/^Add /, "");
  const lineLabel = kind.charAt(0).toUpperCase() + kind.slice(1);
  return (
    <div className="space-y-2">
      {lines.length === 0 && <p className="text-sm text-muted-foreground">None yet.</p>}
      {lines.map((line, index) => (
        <div key={index} className="flex items-center gap-2">
          <Input
            id={`${id}-${index}`}
            aria-label={`${lineLabel} ${index + 1}`}
            value={line}
            maxLength={300}
            placeholder={placeholder}
            onChange={(event) => setLine(index, event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                onChange([...lines.slice(0, index + 1), "", ...lines.slice(index + 1)]);
                requestAnimationFrame(() => document.getElementById(`${id}-${index + 1}`)?.focus());
              }
            }}
          />
          <Button
            variant="ghost"
            size="icon"
            className="h-9 w-9 shrink-0"
            aria-label={`Remove “${line || "blank line"}”`}
            onClick={() => onChange(lines.filter((_, at) => at !== index))}
          >
            <X className="h-4 w-4" />
          </Button>
        </div>
      ))}
      <Button
        variant="outline"
        size="sm"
        className="gap-1.5"
        onClick={() => {
          onChange([...lines, ""]);
          requestAnimationFrame(() => document.getElementById(`${id}-${lines.length}`)?.focus());
        }}
      >
        <Plus className="h-3.5 w-3.5" />
        {addLabel}
      </Button>
    </div>
  );
}

/** The ad's description: several lines, with a count against the cap the API enforces. */
function DescriptionEditor({
  id,
  value,
  onChange,
}: {
  id: string;
  value: string;
  onChange: (value: string) => void;
}) {
  const count = characterCount(value);
  const over = count - MAX_DESCRIPTION_LENGTH;
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>Listing description</Label>
      <p id={`${id}-hint`} className="text-xs text-muted-foreground">
        The ad&rsquo;s description as published on Zillow, pasted as it is. To correct something in it, add a
        public fact.
      </p>
      <Textarea
        id={id}
        rows={8}
        className="min-h-[160px] resize-y bg-background"
        aria-describedby={`${id}-hint ${id}-count`}
        aria-invalid={over > 0 ? true : undefined}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
      <p
        id={`${id}-count`}
        aria-live="polite"
        className={cn("text-xs", over > 0 ? "font-medium text-red-700 dark:text-red-400" : "text-muted-foreground")}
      >
        {count.toLocaleString("en-US")} of {MAX_DESCRIPTION_LENGTH.toLocaleString("en-US")} characters
        {over > 0 && `. Shorten it by ${over.toLocaleString("en-US")} to save.`}
      </p>
    </div>
  );
}

function DayToggles({
  days,
  onChange,
  label,
}: {
  days: string[];
  onChange: (days: (typeof WEEKDAYS)[number][]) => void;
  label: string;
}) {
  return (
    <div role="group" aria-label={label} className="flex flex-wrap gap-1">
      {WEEKDAYS.map((day) => {
        const on = days.includes(day);
        return (
          <button
            key={day}
            type="button"
            aria-pressed={on}
            onClick={() =>
              onChange(WEEKDAYS.filter((d) => (d === day ? !on : days.includes(d))))
            }
            className={cn(
              "min-w-[44px] rounded-md border px-2 py-1 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
              on
                ? "border-primary bg-primary text-primary-foreground"
                : "border-input bg-background text-muted-foreground hover:bg-accent hover:text-accent-foreground",
            )}
          >
            {WEEKDAY_LABELS[day]}
          </button>
        );
      })}
    </div>
  );
}

function WindowsEditor({
  windows,
  onChange,
}: {
  windows: PreferredWindow[];
  onChange: (windows: PreferredWindow[]) => void;
}) {
  const setWindow = (index: number, patch: Partial<PreferredWindow>) =>
    onChange(windows.map((window, at) => (at === index ? { ...window, ...patch } : window)));
  return (
    <div className="space-y-3">
      {windows.length === 0 && (
        <p className="text-sm text-muted-foreground">No preference: any time in the showing window.</p>
      )}
      {windows.map((window, index) => (
        <div key={index} className="space-y-2 rounded-md border p-3">
          <div className="flex items-start justify-between gap-2">
            <DayToggles
              label={`Days for preferred time ${index + 1}`}
              days={window.days}
              onChange={(days) => setWindow(index, { days })}
            />
            <Button
              variant="ghost"
              size="icon"
              className="h-8 w-8 shrink-0"
              aria-label={`Remove preferred time ${index + 1}`}
              onClick={() => onChange(windows.filter((_, at) => at !== index))}
            >
              <X className="h-4 w-4" />
            </Button>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <Label htmlFor={`window-${index}-start`} className="sr-only">
              Preferred time {index + 1} from
            </Label>
            <Input
              id={`window-${index}-start`}
              type="time"
              className="w-32"
              value={shortTime(window.start)}
              onChange={(event) => setWindow(index, { start: event.target.value })}
            />
            <span className="text-muted-foreground">to</span>
            <Label htmlFor={`window-${index}-end`} className="sr-only">
              Preferred time {index + 1} last start
            </Label>
            <Input
              id={`window-${index}-end`}
              type="time"
              className="w-32"
              value={shortTime(window.end)}
              onChange={(event) => setWindow(index, { end: event.target.value })}
            />
          </div>
        </div>
      ))}
      <Button
        variant="outline"
        size="sm"
        className="gap-1.5"
        onClick={() => onChange([...windows, { days: ["mon", "tue", "wed", "thu", "fri"], start: "16:00", end: "18:00" }])}
      >
        <Plus className="h-3.5 w-3.5" />
        Add preferred time
      </Button>
    </div>
  );
}

function formatWhen(iso: string): string {
  return new Date(iso).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function subjectLabel(subject: string): string {
  return subject === SHOWING_RULES_SUBJECT ? "Showing rules" : subject;
}

function HistoryList({
  changes,
  loading,
  showSubject = false,
}: {
  changes: Change[] | null;
  loading: boolean;
  showSubject?: boolean;
}) {
  if (loading && changes === null) {
    return <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" aria-label="Loading history" />;
  }
  if (!changes?.length) return <p className="text-sm text-muted-foreground">No saved changes yet.</p>;
  const described = describeHistory(changes, changes.length < HISTORY_LIMIT);
  return (
    <ol className="space-y-3">
      {described.map(({ change, lines }, index) => (
        <li key={`${change.changed_at}-${index}`} className="border-l-2 pl-3 text-sm">
          <p className="text-xs text-muted-foreground">
            {showSubject && <span className="font-medium text-foreground">{subjectLabel(change.subject)} · </span>}
            {formatWhen(change.changed_at)} · {change.changed_by}
            {change.source ? ` · ${change.source}` : ""}
          </p>
          <ul className="mt-0.5 space-y-0.5">
            {lines.map((line, at) => (
              <li key={at} className="break-words">
                {line}
              </li>
            ))}
          </ul>
        </li>
      ))}
    </ol>
  );
}

function AuditHistory({ subject, saved }: { subject: string; saved: RentalListing | ShowingRules }) {
  const api = useApi();
  const [open, setOpen] = useState(false);
  const [all, setAll] = useState(false);
  const [result, setResult] = useState<Result<Change[]> | null>(null);
  useEffect(() => {
    if (!open) return;
    let current = true;
    setResult(null);
    const query = new URLSearchParams({ limit: String(HISTORY_LIMIT) });
    if (!all) query.set("subject", subject);
    api<Change[]>(`/history?${query}`).then((response) => {
      if (current) setResult(response);
    });
    return () => {
      current = false;
    };
  }, [api, subject, saved, open, all]);

  return (
    <details
      className="group border-t text-sm"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary className="flex min-h-11 cursor-pointer list-none items-center gap-2 font-medium text-muted-foreground hover:text-foreground [&::-webkit-details-marker]:hidden">
        <History className="size-4" aria-hidden />
        Audit history
        <ChevronDown className="ml-auto size-4 group-open:rotate-180" aria-hidden />
      </summary>
      {open && (
        <div className="space-y-4 py-2">
          <label className="flex min-h-9 items-center gap-2">
            <input type="checkbox" checked={all} onChange={(event) => setAll(event.target.checked)} className="size-4 accent-foreground" />
            Include all units and showing rules
          </label>
          {result && !result.ok ? (
            <RefusalBox refusal={result.refusal} />
          ) : (
            <HistoryList changes={result?.body ?? null} loading={!result} showSubject={all} />
          )}
        </div>
      )}
    </details>
  );
}

// ---------------------------------------------------------------------------
// A unit
// ---------------------------------------------------------------------------

function UnitEditor({
  listings,
  original,
  isNew,
  rules,
  onSaved,
  onCancel,
  onReload,
  onDirtyChange,
  onSavingChange,
}: {
  listings: RentalListing[];
  original: RentalListing;
  isNew: boolean;
  rules: ShowingRules;
  onSaved: (unit: RentalListing) => void;
  onCancel: () => void;
  onReload: () => void;
  onDirtyChange: (dirty: boolean) => void;
  onSavingChange: (saving: boolean) => void;
}) {
  const api = useApi();
  const [draft, setDraft] = useState<RentalListing>(original);
  const [saving, setSaving] = useState(false);
  const [refusal, setRefusal] = useState<{ refusal: Refusal; stale: boolean } | null>(null);
  const [justSaved, setJustSaved] = useSavedNotice();
  const [archiveLeads, setArchiveLeads] = useState(true);

  const today = localToday(rules.timezone);
  const active = !isOffMarket(draft, today);
  const statusChanged = draft.off_market_on !== original.off_market_on;
  const takingOffMarket = !isNew && !active && !isOffMarket(original, today);
  const archiveOption = useRef<HTMLLabelElement>(null);
  useEffect(() => {
    // Keep the default choice visible above the sticky save bar on short screens.
    if (takingOffMarket) archiveOption.current?.scrollIntoView({ block: "nearest" });
  }, [takingOffMarket]);
  const scheduled = active && draft.off_market_on;
  let statusHint = "The lead agent can offer this unit.";
  let saveLabel = "Save";
  if (isNew) {
    saveLabel = "Add unit";
    statusHint = active ? "This unit will be active when added." : "This unit will start off market.";
  } else if (statusChanged && active && !isOffMarket(original, today)) {
    statusHint = "Save to keep this listing active and remove the scheduled change.";
    saveLabel = "Save & keep active";
  } else if (statusChanged) {
    saveLabel = active ? "Save & activate" : "Save & take off market";
    statusHint = active
      ? "Save to let the lead agent offer this unit."
      : "Save to stop offers and showings. You’ll confirm any cancellations first.";
  } else if (!active && draft.off_market_on) {
    statusHint = `Off market since ${marketDateLabel(draft.off_market_on)}. The lead agent won’t offer this unit.`;
  }
  const dirty = isNew || !sameListing(draft, original);
  useEffect(() => onDirtyChange(dirty), [dirty, onDirtyChange]);
  // Nothing can be edited while a save is on its way: the saved result
  // replaces the draft, so an edit made meanwhile would be lost unseen.
  useEffect(() => onSavingChange(saving), [saving, onSavingChange]);

  const set = <K extends keyof RentalListing>(field: K, value: RentalListing[K]) => {
    setDraft((unit) => ({ ...unit, [field]: value }));
    setJustSaved(false);
  };
  const slug = original.unit.replace(/\W+/g, "-");
  const id = (field: string) => `unit-${slug}-${field}`;

  const save = async () => {
    setSaving(true);
    setRefusal(null);
    const listing = cleanListing(draft);
    const send = (agreed: Cancellations | null) =>
      isNew
        ? api<RentalListing>("/listings", {
            method: "POST",
            body: JSON.stringify(listingSaveBody(listing, null, agreed)),
          })
        : api<RentalListing>(`/listings/${encodeURIComponent(original.unit)}`, {
            method: "PUT",
            body: JSON.stringify(listingSaveBody(listing, original, agreed, takingOffMarket && archiveLeads)),
          });
    let result = await send(null);
    // An off-market date that cancels booked showings is saved only with the counts
    // the person agreed to; if bookings changed meanwhile, the API asks again.
    while (!result.ok && result.cancels) {
      if (!window.confirm(cancellationQuestion(result.cancels))) {
        setSaving(false);
        return;
      }
      result = await send(result.cancels);
    }
    setSaving(false);
    if (!result.ok) {
      setRefusal({ refusal: result.refusal, stale: result.status === 409 && !isNew && !result.cancels });
      return;
    }
    setDraft(result.body);
    setJustSaved(true);
    onSaved(result.body);
  };

  return (
    <div className="@container space-y-4">
      <fieldset disabled={saving} aria-busy={saving} className="m-0 min-w-0 space-y-4 border-0 p-0">
      <Card>
        <CardHeader className="border-b p-4 @lg:px-6">
          <div className="flex flex-wrap items-center justify-between gap-x-4">
            <CardTitle className="min-w-0 text-xl [overflow-wrap:anywhere]">
              {isNew ? `New unit ${original.unit}` : original.unit}
            </CardTitle>
            <Label htmlFor={id("active")} className="flex min-h-11 cursor-pointer items-center gap-2.5">
              <span className="font-semibold">{active ? "Active" : "Off market"}</span>
              <Switch
                id={id("active")}
                aria-label={`Listing active for ${original.unit}`}
                aria-describedby={id("status-hint")}
                className="data-[state=checked]:bg-emerald-700 data-[state=unchecked]:bg-zinc-500"
                checked={active}
                onCheckedChange={(checked) => {
                  setArchiveLeads(true);
                  set("off_market_on", offMarketDateForToggle(original, checked, localToday(rules.timezone)));
                }}
              />
            </Label>
          </div>
          <CardDescription id={id("status-hint")} aria-live="polite">
            {statusHint}
          </CardDescription>
          {takingOffMarket && (
            <label ref={archiveOption} className="mt-2 flex scroll-mb-32 cursor-pointer items-start gap-2.5 rounded-md bg-muted/60 p-3 text-sm">
              <input
                type="checkbox"
                checked={archiveLeads}
                onChange={(event) => setArchiveLeads(event.target.checked)}
                className="mt-0.5 size-4 shrink-0 accent-foreground"
              />
              <span>
                <span className="block font-medium">Archive all active leads for <span className="inline-block max-w-full [overflow-wrap:anywhere]">{original.unit}</span></span>
                <span className="text-muted-foreground">Uncheck for a temporary pause. Pending approvals stay open.</span>
              </span>
            </label>
          )}
          {scheduled && (
            <p className="text-sm">
              Goes off market on {marketDateLabel(scheduled)}.{" "}
              <button
                type="button"
                className="cursor-pointer font-medium underline underline-offset-4"
                onClick={() => set("off_market_on", null)}
              >
                Keep active
              </button>
            </p>
          )}
        </CardHeader>
        <CardContent className="space-y-6 p-4 @lg:p-6">
          <section aria-labelledby={id("offer-heading")} className="space-y-4">
            <h3 id={id("offer-heading")} className="text-sm font-semibold">
              Lease details
            </h3>
            <div className="grid gap-4 @lg:grid-cols-2">
              <Field id={id("address")} label="Address" className="@lg:col-span-2">
                <Input
                  id={id("address")}
                  value={draft.address}
                  maxLength={120}
                  onChange={(event) => set("address", event.target.value)}
                />
              </Field>
              <Field id={id("asking_rent")} label="Monthly asking rent ($)">
                <Input
                  id={id("asking_rent")}
                  type="number"
                  inputMode="numeric"
                  min={1}
                  step={1}
                  value={draft.asking_rent ?? ""}
                  onChange={(event) =>
                    set("asking_rent", event.target.value === "" ? null : Math.round(Number(event.target.value)))
                  }
                />
              </Field>
              <Field
                id={id("notice")}
                label="Showing notice (hours)"
                hint={`Leave blank for the ${rules.showing_notice_hours}-hour minimum. Only longer notice applies.`}
              >
                <Input
                  id={id("notice")}
                  aria-describedby={id("notice-hint")}
                  type="number"
                  inputMode="numeric"
                  min={1}
                  max={336}
                  step={1}
                  placeholder={String(rules.showing_notice_hours)}
                  value={draft.showing_notice_hours ?? ""}
                  onChange={(event) =>
                    set("showing_notice_hours", event.target.value === "" ? null : Math.round(Number(event.target.value)))
                  }
                />
              </Field>
              <Field id={id("lease-earliest")} label="Earliest lease start">
                <Input
                  id={id("lease-earliest")}
                  type="date"
                  value={draft.next_lease_start_earliest ?? ""}
                  max={draft.next_lease_start_latest ?? undefined}
                  onChange={(event) => set("next_lease_start_earliest", event.target.value || null)}
                />
              </Field>
              <Field id={id("lease-latest")} label="Latest lease start">
                <Input
                  id={id("lease-latest")}
                  type="date"
                  value={draft.next_lease_start_latest ?? ""}
                  min={draft.next_lease_start_earliest ?? undefined}
                  onChange={(event) => set("next_lease_start_latest", event.target.value || null)}
                />
              </Field>
              <div className="flex items-center gap-3">
                <Switch
                  id={id("virtual")}
                  checked={draft.virtual_tours_allowed}
                  onCheckedChange={(checked) => set("virtual_tours_allowed", checked)}
                />
                <Label htmlFor={id("virtual")}>Virtual tours allowed</Label>
              </div>
            </div>
          </section>

          {active && !draft.off_market_on && (
            <ShowTogether draft={draft} listings={listings} set={set} today={today} />
          )}
          {takingOffMarket &&
            (!!Object.keys(original.show_with ?? {}).length || original.resident_policy?.mode !== "normal") && (
              <p className="text-sm text-muted-foreground">
                Taking this unit off market also clears its showing links and resets resident notices.
              </p>
            )}

          <section aria-labelledby={id("zillow-heading")} className="space-y-4">
            <div className="space-y-1">
              <h3 id={id("zillow-heading")} className="text-sm font-semibold">
                Zillow ad
              </h3>
              <p className="text-xs text-muted-foreground">
                The unit&rsquo;s ad keeps these links from season to season. They are for the team and for Sernia AI
                to check this listing against the ad; leads are not given them.
              </p>
            </div>
            <div className="grid gap-4">
              <ZillowLinkField
                id={id("zillow-public")}
                label="Public ad"
                hint="The ad as a lead sees it, e.g. a zillow.com/homedetails/… page."
                value={draft.zillow_listing_url_public_view}
                onChange={(value) => set("zillow_listing_url_public_view", value)}
              />
              <ZillowLinkField
                id={id("zillow-editor")}
                label="Editor (Rental Manager)"
                hint="Where the team edits the ad on Zillow."
                value={draft.zillow_listing_url_internal_editor_view}
                onChange={(value) => set("zillow_listing_url_internal_editor_view", value)}
              />
            </div>
          </section>

          <section aria-labelledby={id("times-heading")} className="space-y-2">
            <h3 id={id("times-heading")} className="text-sm font-semibold">
              Preferred showing times
            </h3>
            <p className="text-xs text-muted-foreground">
              Start times we would like showings to land on. A nudge, never a limit: leads may still book any
              time in the showing window. The second time is the last preferred start.
            </p>
            <WindowsEditor windows={draft.preferred_showing_times} onChange={(windows) => set("preferred_showing_times", windows)} />
          </section>
        </CardContent>
      </Card>

      <p className="text-sm">
        <span className="font-medium">
          The listing description and public facts are told to leads. Internal notes are not.
        </span>{" "}
        <span className="text-muted-foreground">
          The lead agent reads all three, so none may hold a phone number, an email address, a link or an access
          code; a save with one is refused. Where they differ, the terms on offer above win, then the public
          facts, then the description.
        </span>
      </p>

      <div className="grid min-w-0 gap-4 @2xl:grid-cols-2">
        <section
          aria-labelledby={id("public-heading")}
          className="space-y-4 rounded-xl border-2 border-sky-300 bg-sky-50/60 p-4 dark:border-sky-800 dark:bg-sky-950/20"
        >
          <div className="flex flex-wrap items-center gap-2">
            <Globe className="h-4 w-4 text-sky-700 dark:text-sky-400" aria-hidden />
            <h3 id={id("public-heading")} className="text-sm font-semibold">
              Listing description and public facts
            </h3>
            <Badge variant="outline" className="border-sky-400 text-sky-800 dark:text-sky-300">
              Told to leads
            </Badge>
          </div>
          <DescriptionEditor
            id={id("description")}
            value={draft.listing_description}
            onChange={(value) => set("listing_description", value)}
          />
          <div className="space-y-2">
            <h4 id={id("facts-heading")} className="text-sm font-medium">
              Public facts
            </h4>
            <p className="text-xs text-muted-foreground">
              What the ad does not say, or a correction to it. One fact per line.
            </p>
            <LinesEditor
              id={id("fact")}
              lines={draft.public_facts}
              onChange={(lines) => set("public_facts", lines)}
              addLabel="Add public fact"
              placeholder="Dishwasher"
            />
          </div>
        </section>
        <section
          aria-labelledby={id("notes-heading")}
          className="space-y-3 rounded-xl border-2 border-amber-300 bg-amber-50/60 p-4 dark:border-amber-800 dark:bg-amber-950/20"
        >
          <div className="flex items-center gap-2">
            <Lock className="h-4 w-4 text-amber-700 dark:text-amber-400" aria-hidden />
            <h3 id={id("notes-heading")} className="text-sm font-semibold">
              Internal notes
            </h3>
            <Badge variant="outline" className="border-amber-400 text-amber-800 dark:text-amber-300">
              Not told to leads
            </Badge>
          </div>
          <p className="text-xs text-muted-foreground">
            Helps decide, kept from leads. Low-stakes only: nothing that would matter if it slipped out.
          </p>
          <LinesEditor
            id={id("note")}
            lines={draft.internal_notes}
            onChange={(lines) => set("internal_notes", lines)}
            addLabel="Add internal note"
            placeholder="Resident wants 48 hours' notice"
          />
        </section>
      </div>

      </fieldset>

      <SaveBar
        dirty={dirty}
        saving={saving}
        onSave={save}
        refusal={refusal}
        justSaved={justSaved}
        onReload={onReload}
        onReset={() => {
          if (isNew) return onCancel();
          setDraft(original);
          setRefusal(null);
        }}
        saveLabel={saveLabel}
        resetLabel={isNew ? "Cancel" : "Undo"}
      />

      {!isNew && <AuditHistory subject={original.unit} saved={original} />}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Showing rules
// ---------------------------------------------------------------------------

const TIMEZONES = ["America/New_York", "America/Chicago", "America/Denver", "America/Los_Angeles"];

function RulesEditor({
  original,
  onSaved,
  onReload,
  onDirtyChange,
  onSavingChange,
}: {
  original: ShowingRules;
  onSaved: (rules: ShowingRules) => void;
  onReload: () => void;
  onDirtyChange: (dirty: boolean) => void;
  onSavingChange: (saving: boolean) => void;
}) {
  const api = useApi();
  const [draft, setDraft] = useState<ShowingRules>(original);
  const [newBlackout, setNewBlackout] = useState("");
  const [saving, setSaving] = useState(false);
  const [refusal, setRefusal] = useState<{ refusal: Refusal; stale: boolean } | null>(null);
  const [justSaved, setJustSaved] = useSavedNotice();
  const today = localToday(draft.timezone);

  const dirty = !sameRules(draft, original);
  useEffect(() => onDirtyChange(dirty), [dirty, onDirtyChange]);
  // Nothing can be edited while a save is on its way: the saved result
  // replaces the draft, so an edit made meanwhile would be lost unseen.
  useEffect(() => onSavingChange(saving), [saving, onSavingChange]);
  const set = <K extends keyof ShowingRules>(field: K, value: ShowingRules[K]) => {
    setDraft((rules) => ({ ...rules, [field]: value }));
    setJustSaved(false);
  };
  const addBlackout = () => {
    if (!newBlackout) return;
    set("blackout_dates", cleanRules({ ...draft, blackout_dates: [...draft.blackout_dates, newBlackout] }).blackout_dates);
    setNewBlackout("");
  };

  const save = async () => {
    setSaving(true);
    setRefusal(null);
    const result = await api<ShowingRules>("/showing-rules", {
      method: "PUT",
      body: JSON.stringify({ showing_rules: cleanRules(draft), based_on: original }),
    });
    setSaving(false);
    if (!result.ok) {
      setRefusal({ refusal: result.refusal, stale: result.status === 409 });
      return;
    }
    setDraft(result.body);
    setJustSaved(true);
    onSaved(result.body);
  };

  const blackouts = cleanRules(draft).blackout_dates;
  return (
    <div className="space-y-4">
      <fieldset disabled={saving} aria-busy={saving} className="m-0 min-w-0 space-y-4 border-0 p-0">
      <Card>
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div className="min-w-0">
              <CardTitle className="text-base">Showing rules</CardTitle>
              <CardDescription>Apply to every unit.</CardDescription>
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-6">
          <div className="grid gap-4 sm:grid-cols-3">
            <Field id="rules-earliest" label="Earliest showing start">
              <Input
                id="rules-earliest"
                type="time"
                value={shortTime(draft.earliest_start)}
                onChange={(event) => set("earliest_start", event.target.value)}
              />
            </Field>
            <Field id="rules-latest" label="Latest showing start">
              <Input
                id="rules-latest"
                type="time"
                value={shortTime(draft.latest_start)}
                onChange={(event) => set("latest_start", event.target.value)}
              />
            </Field>
            <Field id="rules-timezone" label="Time zone">
              <select
                id="rules-timezone"
                value={draft.timezone}
                onChange={(event) => set("timezone", event.target.value)}
                className="flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
              >
                {[...new Set([draft.timezone, ...TIMEZONES])].map((zone) => (
                  <option key={zone} value={zone}>
                    {zone}
                  </option>
                ))}
              </select>
            </Field>
          </div>

          <Field
            id="rules-notice"
            label="Notice before a showing (hours)"
            hint="Open times start this many hours from now, so residents are told in time. A unit can ask for more. From 1 to 336."
          >
            <Input
              id="rules-notice"
              aria-describedby="rules-notice-hint"
              type="number"
              inputMode="numeric"
              min={1}
              max={336}
              step={1}
              className="sm:w-40"
              value={Number.isFinite(draft.showing_notice_hours) ? draft.showing_notice_hours : ""}
              onChange={(event) => set("showing_notice_hours", Math.round(Number(event.target.value)))}
            />
          </Field>


          <section aria-labelledby="rules-blackout-heading" className="space-y-2">
            <h3 id="rules-blackout-heading" className="text-sm font-semibold">
              Blackout dates
            </h3>
            <p className="text-xs text-muted-foreground">No showings at any unit on these days.</p>
            <div className="flex flex-wrap items-center gap-2">
              <Label htmlFor="rules-blackout-new" className="sr-only">
                Date to add
              </Label>
              <Input
                id="rules-blackout-new"
                type="date"
                className="w-44"
                min={today}
                value={newBlackout}
                onChange={(event) => setNewBlackout(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter") {
                    event.preventDefault();
                    addBlackout();
                  }
                }}
              />
              <Button variant="outline" size="sm" className="gap-1.5" onClick={addBlackout} disabled={!newBlackout}>
                <Plus className="h-3.5 w-3.5" />
                Add date
              </Button>
            </div>
            {blackouts.length === 0 ? (
              <p className="text-sm text-muted-foreground">None.</p>
            ) : (
              <ul className="flex flex-wrap gap-2">
                {blackouts.map((day) => (
                  <li
                    key={day}
                    className={cn(
                      "inline-flex items-center gap-1 rounded-full border py-0.5 pl-3 pr-1 text-sm",
                      day < today && "text-muted-foreground line-through",
                    )}
                  >
                    {new Date(`${day}T12:00:00`).toLocaleDateString(undefined, {
                      weekday: "short",
                      month: "short",
                      day: "numeric",
                      year: "numeric",
                    })}
                    <button
                      type="button"
                      aria-label={`Remove blackout date ${day}`}
                      className="rounded-full p-1 hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                      onClick={() => set("blackout_dates", draft.blackout_dates.filter((other) => other !== day))}
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </CardContent>
      </Card>
      </fieldset>
      <SaveBar
        dirty={dirty}
        saving={saving}
        onSave={save}
        refusal={refusal}
        justSaved={justSaved}
        onReload={onReload}
        onReset={() => {
          setDraft(original);
          setRefusal(null);
        }}
      />
      <AuditHistory subject={SHOWING_RULES_SUBJECT} saved={original} />
    </div>
  );
}

// ---------------------------------------------------------------------------
// The page
// ---------------------------------------------------------------------------

function ListingStatus({ active }: { active: boolean }) {
  return (
    <span
      className={cn(
        "inline-flex w-24 shrink-0 items-center justify-center gap-1.5 rounded-full py-1 text-xs font-semibold",
        active ? "bg-emerald-100 text-emerald-800" : "bg-zinc-100 text-zinc-600",
      )}
    >
      <span aria-hidden className={cn("size-2 rounded-full border border-current", active && "bg-current")} />
      {active ? "Active" : "Off market"}
    </span>
  );
}

const LEAVE_WARNING = "You have edits that are not saved. Leave them?";

function RentalUnitsScreen() {
  const api = useApi();
  const [data, setData] = useState<RentalData | null>(null);
  const [loadRefusal, setLoadRefusal] = useState<Refusal | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [draftNew, setDraftNew] = useState<RentalListing | null>(null);
  const [newName, setNewName] = useState("");
  const [newNameProblem, setNewNameProblem] = useState<string | null>(null);
  const [search, setSearch] = useSearchParams();
  const tab = search.get("view") === "rules" ? "rules" : "units";
  useEffect(() => {
    if (tab === "rules") setDraftNew(null);
  }, [tab]);
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  // Bumped when what is on file is loaded again, so open editors start over from it.
  const [version, setVersion] = useState(0);
  const [adding, setAdding] = useState(false);

  const load = useCallback(async () => {
    const result = await api<RentalData>("");
    if (!result.ok) {
      setLoadRefusal(result.refusal);
      return;
    }
    setData(result.body);
    setSelected((current) => current ?? result.body.listings[0]?.unit ?? null);
    setDirty(false);
    setVersion((value) => value + 1);
  }, [api]);

  useEffect(() => {
    load();
  }, [load]);

  // Leaving for another page inside the app (the architecture link, the sidebar, the
  // browser's back button) does not unload the document, so ask here too.
  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) =>
      dirty && (currentLocation.pathname !== nextLocation.pathname || currentLocation.search !== nextLocation.search),
  );
  useEffect(() => {
    if (blocker.state !== "blocked") return;
    if (window.confirm(LEAVE_WARNING)) blocker.proceed();
    else blocker.reset();
  }, [blocker]);

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const leaveEdits = () => !dirty || window.confirm(LEAVE_WARNING);
  const onDirtyChange = useCallback((value: boolean) => setDirty(value), []);
  const onSavingChange = useCallback((value: boolean) => setSaving(value), []);

  const selectUnit = (name: string) => {
    if (name === selected && !draftNew) return;
    if (!leaveEdits()) return;
    setDraftNew(null);
    setSelected(name);
  };

  const startNew = () => {
    const name = newName.trim();
    if (!name) return;
    if (data?.listings.some((unit) => unit.unit.toLowerCase() === name.toLowerCase())) {
      setNewNameProblem(`Unit “${name}” already has a listing.`);
      return;
    }
    if (!leaveEdits()) return;
    setNewNameProblem(null);
    setDraftNew(newListing(name));
    setNewName("");
    setAdding(false);
  };

  const onUnitSaved = (saved: RentalListing) => {
    setData((current) => {
      if (!current) return current;
      const others = current.listings.filter((unit) => unit.unit.toLowerCase() !== saved.unit.toLowerCase());
      return { ...current, listings: [...others, saved].sort((a, b) => (a.unit < b.unit ? -1 : 1)) };
    });
    setDraftNew(null);
    setSelected(saved.unit);
    // A reciprocal save or takedown can change other listings too.
    void api<RentalData>("").then(result => {
      if(result.ok) setData(result.body);
    });
  };

  const current = useMemo(
    () => data?.listings.find((unit) => unit.unit === selected) ?? null,
    [data, selected],
  );

  if (loadRefusal) {
    return (
      <div className="mx-auto max-w-2xl p-4">
        <RefusalBox refusal={loadRefusal} onReload={() => window.location.reload()} />
      </div>
    );
  }
  if (!data) {
    return (
      <div className="flex justify-center py-16">
        <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" aria-label="Loading" />
      </div>
    );
  }

  const today = localToday(data.showing_rules.timezone);
  const activeCount = data.listings.filter((unit) => !isOffMarket(unit, today)).length;
  return (
    <Tabs
      value={tab}
      onValueChange={(next) => setSearch(next === "rules" ? { view: "rules" } : {}, { preventScrollReset: true })}
      className="@container space-y-4"
    >
      <TabsList aria-label="Rental units" className="max-w-full [&>button]:px-2 @sm:[&>button]:px-3">
        <TabsTrigger value="units" disabled={saving}>Unit details</TabsTrigger>
        <TabsTrigger value="rules" disabled={saving}>Showing rules</TabsTrigger>
      </TabsList>

      <TabsContent value="units" className="mt-0">
        <div className="grid grid-cols-1 gap-4 @3xl:grid-cols-[16rem_minmax(0,1fr)] @3xl:gap-6">
          <nav aria-label="Rental units">
            <fieldset disabled={saving} className="min-w-0 space-y-2">
              <div className="flex items-center justify-between gap-2">
                <p className="text-sm font-medium tabular-nums">
                  {activeCount} of {data.listings.length} active
                </p>
                {!draftNew && (
                  <Button
                    variant="outline"
                    size="sm"
                    className="gap-1.5"
                    aria-expanded={adding}
                    onClick={() => setAdding(!adding)}
                  >
                    {adding ? <X className="size-4" /> : <Plus className="size-4" />}
                    {adding ? "Close" : "Add unit"}
                  </Button>
                )}
              </div>
              {adding && (
                <form
                  className="space-y-1.5 rounded-md border p-3"
                  onSubmit={(event) => {
                    event.preventDefault();
                    startNew();
                  }}
                >
                  <Label htmlFor="new-unit-name">Unit name</Label>
                  <div className="flex gap-2">
                    <Input
                      id="new-unit-name"
                      autoFocus
                      placeholder="e.g. 12-A"
                      maxLength={120}
                      value={newName}
                      aria-invalid={newNameProblem ? true : undefined}
                      aria-describedby={newNameProblem ? "new-unit-problem" : "unit-name-hint"}
                      onChange={(event) => {
                        setNewName(event.target.value);
                        setNewNameProblem(null);
                      }}
                    />
                    <Button type="submit" size="sm" disabled={!newName.trim()}>Next</Button>
                  </div>
                  {newNameProblem && (
                    <p role="alert" id="new-unit-problem" className="text-xs text-red-600 dark:text-red-400">
                      {newNameProblem}
                    </p>
                  )}
                  <p id="unit-name-hint" className="text-xs text-muted-foreground">You can’t rename a unit after saving.</p>
                </form>
              )}
              <ul className="max-h-[min(12.75rem,24svh)] divide-y overflow-y-auto rounded-lg border empty:hidden @3xl:max-h-[65svh]">
                {data.listings.map((unit) => {
                  const current = unit.unit === selected && !draftNew;
                  const active = !isOffMarket(unit, today);
                  return (
                    <li key={unit.unit}>
                      <button
                        type="button"
                        aria-current={current ? "true" : undefined}
                        onClick={() => selectUnit(unit.unit)}
                        className={cn(
                          "flex min-h-11 w-full cursor-pointer items-center justify-between gap-2 border-l-[3px] py-2 pr-3 pl-2.5 text-left text-sm focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset",
                          current ? "border-l-primary bg-accent" : "border-l-transparent hover:bg-accent/60",
                        )}
                      >
                        <span className="flex min-w-0 flex-wrap items-baseline gap-x-2 @3xl:flex-col">
                          <span className="font-semibold [overflow-wrap:anywhere]">{unit.unit}</span>
                          {unit.asking_rent && (
                            <span className="text-xs text-muted-foreground tabular-nums">
                              ${unit.asking_rent.toLocaleString("en-US")}/mo
                            </span>
                          )}
                          {active && Object.keys(unit.show_with ?? {}).length > 0 && (
                            <span className="text-xs text-muted-foreground">
                              Linked · {Object.keys(unit.show_with ?? {}).length}
                            </span>
                          )}
                          {active && unit.resident_policy?.mode === "vacant" && (
                            <span className="rounded bg-amber-100 px-1.5 text-xs text-amber-950">
                              Vacant · notices off
                            </span>
                          )}
                          {active &&
                            unit.resident_policy?.mode === "paused" &&
                            unit.resident_policy.end &&
                            unit.resident_policy.end >= today && (
                              <span className="rounded bg-amber-100 px-1.5 text-xs text-amber-950">
                                Notice pause through {marketDateLabel(unit.resident_policy.end)}
                              </span>
                            )}
                          {active && unit.off_market_on && (
                            <span className="text-xs text-muted-foreground">
                              Ends {marketDateLabel(unit.off_market_on)}
                            </span>
                          )}
                        </span>
                        <ListingStatus active={active} />
                      </button>
                    </li>
                  );
                })}
              </ul>
            </fieldset>
          </nav>

          <div className="min-w-0">
            {draftNew ? (
              <UnitEditor
                listings={data.listings}
                key={`new-${draftNew.unit}`}
                original={draftNew}
                isNew
                rules={data.showing_rules}
                onSaved={onUnitSaved}
                onCancel={() => {
                  setDraftNew(null);
                  setDirty(false);
                }}
                onReload={load}
                onDirtyChange={onDirtyChange}
                onSavingChange={onSavingChange}
              />
            ) : current ? (
              <UnitEditor
                listings={data.listings}
                key={`${current.unit}-${version}`}
                original={current}
                isNew={false}
                rules={data.showing_rules}
                onSaved={onUnitSaved}
                onCancel={() => {}}
                onReload={load}
                onDirtyChange={onDirtyChange}
                onSavingChange={onSavingChange}
              />
            ) : (
              <p className="rounded-lg border border-dashed p-8 text-center text-sm text-muted-foreground">
                No listings yet. Choose “Add unit” to create one.
              </p>
            )}
          </div>
        </div>
      </TabsContent>

      <TabsContent value="rules" className="mt-0">
        <RulesEditor
          key={version}
          original={data.showing_rules}
          onReload={load}
          onSaved={(rules) => setData((current) => (current ? { ...current, showing_rules: rules } : current))}
          onDirtyChange={onDirtyChange}
          onSavingChange={onSavingChange}
        />
      </TabsContent>

    </Tabs>
  );
}

export default function SerniaRentalUnitsPage() {
  return (
    <section>
      <header className="pb-4">
        <h1 className="text-2xl font-semibold tracking-tight">Rental units</h1>
        <p className="mt-2 text-sm text-muted-foreground">
          Set availability for the lead agent and showings. Manage Zillow ads separately.
        </p>
      </header>
      <RentalUnitsScreen />
    </section>
  );
}
