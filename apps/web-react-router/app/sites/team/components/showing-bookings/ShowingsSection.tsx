import { useCallback, useEffect, useState } from "react";
import { Link, useLocation } from "react-router";
import { CircleAlert, FlaskConical, Loader2, RefreshCw } from "lucide-react";
import { Badge } from "~/components/ui/badge";
import { Button } from "~/components/ui/button";
import {
  type AgentCalendar,
  type BookedPerson,
  type BookedShowing,
  type CalendarStatus,
  type SettingsView,
  type ShowingsView,
  type UnitOffers,
  CALENDAR_STATUS_LABELS,
  OFFERS_SHOWN,
  describeAttention,
  describeOffer,
  describeRemoval,
  describeResidentAttention,
  describeShowingCancel,
  formatWhen,
  heldBackNote,
  leadAgentLine,
  linkedShowingId,
} from "~/sites/team/lib/showing-bookings";
import {
  type Attendance,
  type HostChangeResult,
  describeAttendance,
  describeHostChange,
} from "~/sites/team/lib/showing-team-actions";
import { cn } from "~/lib/utils";
import { AddBooking, AttendanceMarks, HostPicker } from "./TeamActions";
import { useShowingBookingsApi } from "./use-showing-bookings-api";

const STATUS_STYLES: Record<CalendarStatus, string> = {
  read: "border-green-300 text-green-800 dark:border-green-900 dark:text-green-400",
  sample: "border-amber-300 text-amber-800 dark:border-amber-900 dark:text-amber-300",
  unreadable: "border-red-300 text-red-700 dark:border-red-900 dark:text-red-400",
  inactive: "border-muted-foreground/40 text-muted-foreground",
};

function UnitItem({ unit }: { unit: UnitOffers }) {
  const [all, setAll] = useState(false);
  const shown = all ? unit.offers : unit.offers.slice(0, OFFERS_SHOWN);
  return (
    <li className="rounded-lg border p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="font-medium">
          {unit.unit}
          {unit.address && <span className="font-normal text-muted-foreground"> · {unit.address}</span>}
        </p>
        <p className="text-xs text-muted-foreground">
          {unit.offers.length} {unit.offers.length === 1 ? "time" : "times"} · {unit.notice_hours} hours&rsquo; notice
        </p>
      </div>
      {unit.offers.length === 0 ? (
        <p className="mt-2 flex items-start gap-2 rounded-md bg-amber-50 p-2 text-sm text-amber-950">
          <CircleAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          <span>
            <span className="font-medium">No open time.</span> {unit.why_none}
          </span>
        </p>
      ) : (
        <>
          <ol className="mt-2 divide-y text-sm" aria-label={`Times ${unit.unit} offers, in the order they are offered`}>
            {shown.map((offer) => (
              <li key={offer.start} className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 py-1.5">
                <span className="tabular-nums">{formatWhen(offer.start)}</span>
                <span className="flex items-center gap-2 text-muted-foreground">
                  <Badge
                    variant="outline"
                    className={cn(
                      "font-normal",
                      offer.kind === "join" && "border-sky-300 text-sky-800 dark:border-sky-900 dark:text-sky-300",
                      offer.kind === "new" && offer.preferred && "border-violet-300 text-violet-800 dark:border-violet-900 dark:text-violet-300",
                    )}
                  >
                    {describeOffer(offer)}
                  </Badge>
                  {offer.host_name}
                </span>
              </li>
            ))}
          </ol>
          {unit.offers.length > OFFERS_SHOWN && (
            <Button variant="link" size="sm" className="mt-1 h-auto px-0" onClick={() => setAll(!all)}>
              {all ? "Show fewer" : `Show all ${unit.offers.length}`}
            </Button>
          )}
        </>
      )}
    </li>
  );
}

type CancelResult = { showing_id: number; showing_status: string; attendees_cancelled: number; texts_queued: number };

const noticeStatus: Record<string, string> = {
  pending: "Notice queued",
  held: "Waiting for confirmation",
  sent: "Notice sent",
  captured: "Captured · not sent",
  vacant: "Confirmed vacant",
  paused: "Notices paused",
  no_lease: "No current lease",
  resolved: "Checked by team",
  attention: "Notice needs review",
  normal: "Verify notice",
};

type UnitChange = "add" | "remove" | "resolve" | "request";

function Itinerary({
  showing,
  choices,
  busy,
  change,
}: {
  showing: BookedShowing;
  choices: UnitOffers[];
  busy: boolean;
  change: (unit: string, action: UnitChange, attendee_id?: number) => void;
}) {
  const [adding, setAdding] = useState(false);
  const [unit, setUnit] = useState("");
  const stops = Object.entries(showing.units ?? {});
  const available = choices.filter((other) => !showing.units?.[other.unit]);
  if (!stops.length) return null;
  return (
    <section aria-label="Apartments on this visit" className="space-y-2 rounded-lg border bg-muted/20 p-3">
      <p className="text-sm">
        Meet outside <strong>{showing.meeting}</strong>
      </p>
      <div className="divide-y">
        {stops.map(([key, state]) => {
          const requested = showing.people.filter((person) =>
            (person.requested_units?.length ? person.requested_units : [showing.unit]).includes(key),
          );
          const alert = state === "attention" || state === "normal";
          return (
            <div key={key} className="flex flex-wrap items-center gap-x-2 gap-y-1 py-2">
              <strong className="tabular-nums">{key}</strong>
              <span
                className={cn(
                  "rounded-md px-2 py-0.5 text-xs",
                  requested.length
                    ? "bg-sky-100 text-sky-900 dark:bg-sky-950 dark:text-sky-200"
                    : "bg-muted text-muted-foreground",
                )}
              >
                {requested.length ? "Requested · " + requested.length : "Optional"}
              </span>
              <span
                role={alert ? "alert" : undefined}
                className={cn(
                  "text-xs",
                  alert
                    ? "rounded bg-red-100 px-1.5 py-0.5 font-semibold text-red-900"
                    : state === "sent"
                      ? "rounded bg-emerald-50 px-1.5 py-0.5 text-emerald-900"
                      : "text-muted-foreground",
                )}
              >
                {noticeStatus[state] ?? state}
              </span>
              {!showing.started && (
                <div className="ml-auto flex flex-wrap gap-2 text-xs">
                  {alert && (
                    <button
                      disabled={busy}
                      type="button"
                      className="min-h-9 rounded border bg-background px-2"
                      onClick={() => change(key, "resolve")}
                    >
                      Mark checked
                    </button>
                  )}
                  {!requested.length && (
                    <button
                      disabled={busy}
                      className="min-h-9 rounded border bg-background px-2"
                      type="button"
                      onClick={() => change(key, "remove")}
                    >
                      Remove unit
                    </button>
                  )}
                </div>
              )}
              {alert && (
                <p className="w-full rounded-md bg-red-50 p-2 text-xs font-medium text-red-900">
                  {showing.resident_issues?.[key]
                    ? describeResidentAttention(showing.resident_issues[key])
                    : "Verify resident notice before entry."}{" "}
                  Skip this unit if unresolved.
                </p>
              )}
            </div>
          );
        })}
      </div>
      {!showing.started &&
        (adding ? (
          <div className="space-y-2 border-t pt-3">
            <label className="block text-xs font-medium">
              Add an optional apartment to this visit
              <select
                className="mt-1 block h-10 w-full rounded-md border bg-background px-2 text-sm"
                value={unit}
                onChange={(e) => setUnit(e.target.value)}
              >
                <option value="">Choose a nearby apartment</option>
                {available.map((u) => (
                  <option key={u.unit} value={u.unit}>
                    {u.unit} · {u.address}
                  </option>
                ))}
              </select>
            </label>
            <p className="text-xs text-muted-foreground">
              Uses this time and meeting place. A resident notice will be queued unless notices are off for this visit.
            </p>
            <div className="flex gap-2">
              <Button
                type="button"
                size="sm"
                disabled={!unit || busy}
                onClick={() => {
                  change(unit, "add");
                  setAdding(false);
                  setUnit("");
                }}
              >
                Add to visit
              </Button>
              <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={() => setAdding(false)}>
                Cancel
              </Button>
            </div>
          </div>
        ) : (
          !!available.length && (
            <Button size="sm" variant="outline" type="button" disabled={busy} onClick={() => setAdding(true)}>
              + Add unit
            </Button>
          )
        ))}
    </section>
  );
}

function BookedItem({
  choices,
  change,
  showing,
  linked,
  busy,
  onCancel,
  onRemove,
  agents,
  onMove,
  onMark,
}: {
  showing: BookedShowing;
  choices: UnitOffers[];
  change: (unit: string, action: UnitChange, attendee_id?: number) => void;
  /** Opened from a link to this showing: brought into view and marked. */
  linked: boolean;
  busy: boolean;
  onCancel: () => void;
  onRemove: (person: BookedPerson) => void;
  agents: AgentCalendar[];
  onMove: (agentId: number) => void;
  onMark: (person: BookedPerson, attendance: Attendance) => void;
}) {
  const label = `${showing.unit} ${formatWhen(showing.starts_at)}`;
  return (
    <li
      id={`showing-${showing.id}`}
      aria-current={linked ? "true" : undefined}
      className={cn(
        "scroll-mt-6 space-y-2 px-3 py-2.5",
        linked && "rounded-lg bg-amber-50 ring-2 ring-amber-300 dark:bg-amber-950/30 dark:ring-amber-800",
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span>
          <span className="font-medium">{Object.keys(showing.units ?? {}).join(" + ") || showing.unit}</span>{" "}
          <span className="tabular-nums text-muted-foreground"> · {formatWhen(showing.starts_at)}</span>
          {showing.started && <span className="text-muted-foreground"> · started</span>}
        </span>
        <span className="flex flex-wrap items-center gap-2 text-muted-foreground">
          {showing.host_name} · {showing.attendees} of {showing.capacity} {showing.capacity === 1 ? "place" : "places"}{" "}
          taken
          {!showing.started && <HostPicker showing={showing} agents={agents} busy={busy} onMove={onMove} />}
          {!showing.started && (
            <Button
              variant="outline"
              size="sm"
              className="h-7"
              disabled={busy}
              aria-label={`Cancel the showing of ${label}`}
              onClick={onCancel}
            >
              Cancel showing
            </Button>
          )}
        </span>
      </div>
      <Itinerary showing={showing} choices={choices} change={change} busy={busy} />
      {showing.resident_attention && !showing.units && (
        <p className="flex items-center gap-1.5 text-amber-800 dark:text-amber-300">
          <CircleAlert className="size-3.5 shrink-0" aria-hidden="true" />
          {describeResidentAttention(showing.resident_attention)}
        </p>
      )}
      {showing.people.length > 0 && (
        <ul className="space-y-1.5" aria-label={`People booked for ${label}`}>
          {showing.people.map((person) => (
            <li
              key={person.id}
              className="flex flex-wrap items-start justify-between gap-x-3 gap-y-1 rounded-md bg-muted/40 px-2.5 py-1.5"
            >
              <span className="min-w-0">
                <span className="font-medium">{person.name}</span>{" "}
                <span className="tabular-nums text-muted-foreground">{person.mobile}</span>
                {person.email && <span className="block break-words text-muted-foreground">{person.email}</span>}
                {!person.texts_accepted && <span className="text-muted-foreground"> · no texts</span>}
                {Object.keys(showing.units ?? {}).length > 1 && (
                  <span className="mt-1 flex flex-wrap items-center gap-2 text-xs">
                    Viewing {person.requested_units?.join(", ") || showing.unit}
                    {!showing.started &&
                      Object.keys(showing.units ?? {}).some(
                        (u) => !(person.requested_units ?? [showing.unit]).includes(u),
                      ) && (
                        <select
                          aria-label={"Also requested by " + person.name}
                          className="max-w-full rounded border bg-background px-2 py-1.5"
                          disabled={busy}
                          value=""
                          onChange={(e) => {
                            if (e.target.value) change(e.target.value, "request", person.id);
                          }}
                        >
                          <option value="">+ Also requested</option>
                          {Object.keys(showing.units ?? {})
                            .filter((key) => !(person.requested_units ?? [showing.unit]).includes(key))
                            .map((key) => (
                              <option key={key}>{key}</option>
                            ))}
                        </select>
                      )}
                  </span>
                )}
                {leadAgentLine(person) && (
                  <span className="mt-0.5 block text-muted-foreground">
                    {leadAgentLine(person)}
                    {person.lead_conversation_id && (
                      <>
                        {" · "}
                        <a
                          href={`/team/chat?id=${encodeURIComponent(person.lead_conversation_id)}`}
                          className="underline underline-offset-4"
                        >
                          conversation
                        </a>
                      </>
                    )}
                  </span>
                )}
                {person.attention_reason && (
                  <span className="mt-0.5 flex items-center gap-1.5 text-amber-800 dark:text-amber-300">
                    <CircleAlert className="size-3.5 shrink-0" aria-hidden="true" />
                    {describeAttention(person.attention_reason)}
                  </span>
                )}
              </span>
              {showing.started ? (
                <AttendanceMarks
                  person={person}
                  label={label}
                  busy={busy}
                  onMark={(attendance) => onMark(person, attendance)}
                />
              ) : (
                <Button
                  variant="ghost"
                  size="sm"
                  className="h-7"
                  disabled={busy}
                  aria-label={`Remove ${person.name} from ${label}`}
                  onClick={() => onRemove(person)}
                >
                  Remove guest
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

export function ShowingsSection({
  settings,
  onChanged,
}: {
  /** The saved settings, so a confirmation can say what is not really sent; null until they are read. */
  settings: SettingsView | null;
  /** Something here queued messages, so the lists of messages are out of date. */
  onChanged: () => void;
}) {
  const api = useShowingBookingsApi();
  const [view, setView] = useState<ShowingsView | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [acting, setActing] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionDone, setActionDone] = useState<string | null>(null);
  const linked = linkedShowingId(useLocation().hash);

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    const result = await api<ShowingsView>("/showings", {}, "Could not load the showings");
    if (result.ok) setView(result.body);
    else setLoadError(result.problems.length ? `${result.message} ${result.problems.join("; ")}` : result.message);
    setLoading(false);
  }, [api]);

  useEffect(() => {
    void load();
  }, [load]);

  // The list arrives after the page, so the browser cannot scroll to the showing a link
  // names by itself: do it once the list is in.
  const linkedListed = linked !== null && !!view?.booked.some((showing) => showing.id === linked);
  useEffect(() => {
    if (linkedListed) document.getElementById(`showing-${linked}`)?.scrollIntoView({ block: "start" });
  }, [linked, linkedListed]);

  const note = (unit: string) =>
    settings ? heldBackNote(settings.settings, settings.is_production, unit) : "";

  async function act(path: string, done: string) {
    setActing(path);
    setActionError(null);
    setActionDone(null);
    const result = await api<CancelResult>(path, { method: "POST" }, "Could not cancel");
    if (result.ok) {
      setActionDone(done);
      onChanged();
      await load();
    } else {
      setActionError(result.message);
    }
    setActing(null);
  }

  async function cancelShowing(showing: BookedShowing) {
    const units=Object.keys(showing.units ?? {});
    const visit=units.length ? {...showing,unit:units.join(", ")} : showing;
    if (!view || !window.confirm(describeShowingCancel(visit, note(showing.unit)))) return;
    await act(`/showings/${showing.id}/cancel`, `Cancelled the showing of ${showing.unit} on ${formatWhen(showing.starts_at)}.`);
  }

  async function removePerson(showing: BookedShowing, person: BookedPerson) {
    if (!view || !window.confirm(describeRemoval(showing, person, note(showing.unit)))) return;
    await act(
      `/showings/${showing.id}/attendees/${person.id}/remove`,
      `Removed ${person.name} from the showing of ${showing.unit}.`,
    );
  }

  async function run<T>(key: string, path: string, init: RequestInit, fallback: string, done: (body: T) => string) {
    setActing(key);
    setActionError(null);
    setActionDone(null);
    const result = await api<T>(path, init, fallback);
    if (result.ok) {
      setActionDone(done(result.body));
      onChanged();
      await load();
    } else {
      setActionError(result.message);
    }
    setActing(null);
  }

  async function moveHost(showing: BookedShowing, agentId: number) {
    // Hosts are the team: nothing reaches a prospect, so no confirmation.
    await run<HostChangeResult>(
      `host-${showing.id}`,
      `/showings/${showing.id}/host`,
      { method: "POST", body: JSON.stringify({ agent_id: agentId }) },
      "Could not change the host",
      describeHostChange,
    );
  }

  async function markAttendance(showing: BookedShowing, person: BookedPerson, attendance: Attendance) {
    await run(
      `attendance-${person.id}`,
      `/showings/${showing.id}/attendees/${person.id}/attendance`,
      { method: "PUT", body: JSON.stringify({ attendance }) },
      "Could not mark who came",
      () => describeAttendance(person, attendance),
    );
  }

  async function booked(message: string) {
    setActionError(null);
    setActionDone(message);
    onChanged();
    await load();
  }

  const times = view?.open_times;
  return (
    <section aria-labelledby="showings-heading" className="rounded-xl border p-5 sm:p-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <h3 id="showings-heading" className="text-xl font-semibold">
          Showings
        </h3>
        <Button variant="outline" size="sm" className="gap-1.5" disabled={loading} onClick={() => void load()}>
          <RefreshCw className={cn("size-3.5", loading && "animate-spin")} aria-hidden="true" />
          Refresh
        </Button>
      </div>

      {loading && !view && (
        <p role="status" className="mt-5 flex items-center gap-2 text-sm">
          <Loader2 className="size-4 animate-spin" aria-hidden="true" />
          Working out open times…
        </p>
      )}
      {loadError && (
        <div role="alert" className="mt-4 rounded-lg border border-destructive/50 p-3 text-sm">
          <p>{loadError}</p>
          <Button variant="outline" size="sm" className="mt-2" disabled={loading} onClick={() => void load()}>
            Try again
          </Button>
        </div>
      )}

      {view && times && (
        <>
          {times.sample_calendar_in_use && (
            <p className="mt-4 flex items-start gap-2 rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm leading-6 text-amber-900 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-200">
              <FlaskConical className="mt-1 size-4 shrink-0" aria-hidden="true" />
              <span>
                <strong className="font-medium">Sample calendar in use.</strong> No usable calendar connection reads
                some agents here, so their busy times come from a made-up week. Their times below are not real. This
                never happens in production.
              </span>
            </p>
          )}

          <h4 className="mt-5 text-sm font-semibold">Booked showings</h4>
          <p className="mt-1 text-sm text-muted-foreground">From 3 days ago through the next 14 days.</p>
          {linked !== null && !linkedListed && (
            <p role="status" className="mt-1 text-sm text-muted-foreground">
              The showing the link names is not booked in this window: it was cancelled, or is more than 3 days past.
            </p>
          )}
          <AddBooking units={times.units} note={note} api={api} onBooked={booked} />
          {view.booked.length === 0 ? (
            <p className="mt-1 text-sm text-muted-foreground">No showings are booked.</p>
          ) : (
            <ul className="mt-2 divide-y rounded-lg border text-sm">
              {view.booked.map((showing) => (
                <BookedItem
                  key={showing.id}
                  showing={showing}
                  choices={times.units}
                  change={(unit, action, attendee_id) => {
                    if (
                      action === "remove" &&
                      !window.confirm(
                        "Remove " + unit + " from this visit? Residents who received a notice will get a cancellation.",
                      )
                    )
                      return;
                    if (
                      action === "resolve" &&
                      !window.confirm(
                        "Have you verified notice for " +
                          unit +
                          "? This records a manual check without sending a text.",
                      )
                    )
                      return;
                    void run<{ message: string }>(
                      "unit",
                      "/showings/" + showing.id + "/units",
                      { method: "POST", body: JSON.stringify({ unit, action, attendee_id }) },
                      "Could not update visit",
                      (result) => result.message,
                    );
                  }}
                  linked={showing.id === linked}
                  busy={acting !== null}
                  onCancel={() => void cancelShowing(showing)}
                  onRemove={(person) => void removePerson(showing, person)}
                  agents={times.agents}
                  onMove={(agentId) => void moveHost(showing, agentId)}
                  onMark={(person, attendance) => void markAttendance(showing, person, attendance)}
                />
              ))}
            </ul>
          )}
          <p role="status" className="mt-2 text-sm font-medium">
            {actionError ? <span className="text-destructive">{actionError}</span> : actionDone}
          </p>

          <h4 className="mt-5 text-sm font-semibold">Open times by unit</h4>
          {times.units.length === 0 ? (
            <p className="mt-1 text-sm text-muted-foreground">
              No active listings. Activate a unit in{" "}
              <Link to="/team/leads/listings" className="underline underline-offset-4">
                Rental units
              </Link>
              .
            </p>
          ) : (
            <ul className="mt-2 space-y-3">
              {times.units.map((unit) => (
                <UnitItem key={unit.unit} unit={unit} />
              ))}
            </ul>
          )}

          <h4 className="mt-5 text-sm font-semibold">Agents&rsquo; calendars</h4>
          {times.agents.length === 0 ? (
            <p className="mt-1 text-sm text-muted-foreground">
              No showing agents.{" "}
              <Link to="?view=team" className="underline underline-offset-4">
                Add a team member
              </Link>
              .
            </p>
          ) : (
            <ul className="mt-2 space-y-1.5 text-sm">
              {times.agents.map((agent) => (
                <li key={agent.agent_id} className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{agent.name}</span>
                  <Badge variant="outline" className={cn("font-normal", STATUS_STYLES[agent.status])}>
                    {CALENDAR_STATUS_LABELS[agent.status]}
                  </Badge>
                  {agent.connection_email && agent.status === "read" && (
                    <span className="break-all text-muted-foreground">through {agent.connection_email}</span>
                  )}
                  {agent.problem && <span className="text-red-700 dark:text-red-400">{agent.problem}</span>}
                </li>
              ))}
            </ul>
          )}

          <p className="mt-4 text-xs text-muted-foreground">Times are Eastern. Worked out {formatWhen(times.now)}.</p>
        </>
      )}
    </section>
  );
}
