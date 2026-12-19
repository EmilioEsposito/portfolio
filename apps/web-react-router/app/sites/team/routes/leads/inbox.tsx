import { useCallback, useEffect, useRef, useState } from "react";
import { useAuth } from "@clerk/react-router";
import { Link, useSearchParams } from "react-router";
import { Archive, ArchiveRestore, Inbox, RefreshCw } from "lucide-react";

import { Button } from "~/components/ui/button";
import { Skeleton } from "~/components/ui/skeleton";
import { cn } from "~/lib/utils";
import { ArchiveButton, useLeadArchive } from "~/sites/team/components/lead-archive";
import { OutdatedBadge, ShowingBadge, StatusBadge } from "~/sites/team/components/lead-badges";
import {
  LEADS_API,
  LEADS_PATH,
  swipeDistance,
  type LeadThreadList,
  type LeadThreadRow,
  leadThreadPath,
  listTime,
  refusal,
  waitsOnTeam,
} from "~/sites/team/lib/lead-inbox";
import { teamTitle } from "~/sites/team/lib/team-meta";

export const meta = () => [{ title: teamTitle("Lead inbox") }];

// The leads list (/team/leads): one row per Zillow thread in the shared
// mailbox, laid out like Gmail's list so a row is easy to match to the thread
// there. Threads waiting on the team stand out.

const PAGE = 100;

function ThreadItem({ row, now, busy, onMove }: {
  row: LeadThreadRow;
  now: Date;
  busy: boolean;
  onMove: () => void;
}) {
  const waiting = waitsOnTeam(row.status);
  const start = useRef<{ x: number; y: number } | null>(null);
  const [distance, setDistance] = useState(0);
  function distanceTo(touch: React.Touch) {
    return start.current ? swipeDistance(touch.clientX - start.current.x, touch.clientY - start.current.y) : 0;
  }
  const Icon = row.archived ? ArchiveRestore : Archive;
  return (
    <li className="relative overflow-hidden">
      {distance > 0 && (
        <div aria-hidden className={cn(
          "absolute inset-0 flex items-center justify-end gap-1.5 pr-3 text-sm font-medium text-white",
          distance >= 80 ? "bg-emerald-700" : "bg-zinc-500",
        )}>
          <Icon className="size-4" />
          {row.archived ? "Restore" : "Archive"}
        </div>
      )}
      <div
        className="relative flex touch-pan-y touch-pinch-zoom items-center bg-background"
        style={distance ? { transform: `translateX(-${distance}px)` } : undefined}
        onTouchStart={({ touches }) => {
          start.current = touches.length === 1 ? { x: touches[0].clientX, y: touches[0].clientY } : null;
        }}
        onTouchMove={({ touches }) => setDistance(touches.length === 1 ? distanceTo(touches[0]) : 0)}
        onTouchCancel={() => { start.current = null; setDistance(0); }}
        onTouchEnd={({ changedTouches }) => {
          if (!busy && distanceTo(changedTouches[0]) >= 80) onMove();
          start.current = null;
          setDistance(0);
        }}
      >
        <Link
          to={leadThreadPath(row.thread_id)}
          prefetch="intent"
          className={cn(
            "block min-w-0 flex-1 border-l-4 px-3 py-3 hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring",
            waiting ? "border-l-amber-500 bg-amber-50/60 dark:bg-amber-950/20" : "border-l-transparent",
          )}
        >
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5">
            <span className={cn("text-sm", waiting ? "font-semibold" : "font-medium")}>
              {row.first_name}
              <span className="ml-1.5 font-normal tabular-nums text-muted-foreground" title={`${row.email_count} emails`}>
                {row.email_count}
              </span>
            </span>
            {row.unit && <span className="text-xs text-muted-foreground">{row.unit}</span>}
            <span className="order-last flex basis-full flex-wrap gap-1.5 sm:order-none sm:basis-auto">
              <StatusBadge status={row.status} waitingSince={row.waiting_since} now={now} />
              {row.draft_outdated && <OutdatedBadge />}
              {row.showing && <ShowingBadge showing={row.showing} />}
            </span>
            <time
              dateTime={row.latest_at ?? row.activity_at}
              className={cn("ml-auto shrink-0 text-xs tabular-nums", waiting ? "font-semibold" : "text-muted-foreground")}
            >
              {listTime(row.latest_at ?? row.activity_at, now)}
            </time>
          </div>
          {/* Gmail's app: the subject, then the latest email, a line each. Wider: one line. */}
          <p className="mt-1 truncate text-sm sm:hidden">
            <span className={waiting ? "font-medium" : undefined}>{row.subject || "(no subject)"}</span>
          </p>
          {row.snippet && (
            <p className="truncate text-sm text-muted-foreground sm:hidden">
              {row.latest_from_sernia ? "Sernia: " : ""}
              {row.snippet}
            </p>
          )}
          <p className="mt-1 hidden truncate text-sm sm:block">
            <span className={waiting ? "font-medium" : undefined}>{row.subject || "(no subject)"}</span>
            {row.snippet && (
              <span className="text-muted-foreground">
                {" "}
                - {row.latest_from_sernia ? "Sernia: " : ""}
                {row.snippet}
              </span>
            )}
          </p>
        </Link>
        <ArchiveButton row={row} busy={busy} compact onMove={onMove} />
      </div>
    </li>
  );
}

function LoadingRows() {
  return (
    <ul role="status" aria-label="Loading leads" className="divide-y rounded-lg border">
      {[0, 1, 2, 3].map((index) => (
        <li key={index} className="space-y-2 px-4 py-3">
          <div className="flex items-center gap-2">
            <Skeleton className="h-4 w-24" />
            <Skeleton className="h-5 w-36 rounded-full" />
            <Skeleton className="ml-auto h-3 w-12" />
          </div>
          <Skeleton className="h-4 w-full max-w-xl" />
        </li>
      ))}
    </ul>
  );
}

export default function LeadInbox() {
  const [search] = useSearchParams();
  const archived = search.get("view") === "archived";
  return <InboxFolder key={String(archived)} archived={archived} />;
}

function InboxFolder({ archived }: { archived: boolean }) {
  const { getToken } = useAuth();
  const [list, setList] = useState<LeadThreadList | null>(null);
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [now, setNow] = useState(() => new Date());

  useEffect(() => {
    document.getElementById("leads-heading")?.scrollIntoView({ block: "nearest" });
  }, [offset]);

  const request = useRef(0);
  const load = useCallback(async () => {
    const current = ++request.current;
    setLoading(true);
    setError(null);
    try {
      const token = await getToken();
      const response = await fetch(`${LEADS_API}?limit=${PAGE}&offset=${offset}&archived=${archived}`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const body = await response.json().catch(() => null);
      if (!response.ok) throw new Error(refusal(response.status, body, "Could not load the leads"));
      if (current !== request.current) return;
      if (offset && !body.threads.length) {
        setOffset(Math.max(0, offset - PAGE));
        return;
      }
      setList(body as LeadThreadList);
      setNow(new Date());
    } catch (err) {
      if (current !== request.current) return;
      setError(err instanceof Error ? err.message : "Could not load the leads.");
    } finally {
      if (current === request.current) setLoading(false);
    }
  }, [getToken, offset, archived]);

  useEffect(() => {
    void load();
  }, [load]);

  const { busy, move } = useLeadArchive(load);
  const threads = list?.threads ?? [];
  // Oldest first: the one that has waited longest is answered first.
  const waiting = threads
    .filter((row) => waitsOnTeam(row.status))
    .sort((a, b) => (a.waiting_since ?? "").localeCompare(b.waiting_since ?? ""));
  return (
    <section aria-labelledby="leads-heading" className="space-y-4">
      <div className="flex items-center justify-between gap-3">
        <h1 id="leads-heading" className="text-2xl font-semibold tracking-tight">Lead inbox</h1>
        <Button variant="outline" size="sm" className="gap-1.5" disabled={loading} onClick={() => void load()}>
          <RefreshCw className={cn("size-3.5", loading && "animate-spin")} aria-hidden="true" />
          Refresh
        </Button>
      </div>
      <nav className="flex flex-wrap items-center gap-x-5 gap-y-2 border-b" aria-label="Lead folders">
        {[false, true].map((isArchive) => {
          const active = isArchive === archived;
          const Icon = isArchive ? Archive : Inbox;
          return (
            <Link
              key={String(isArchive)}
              to={isArchive ? `${LEADS_PATH}?view=archived` : LEADS_PATH}
              aria-current={active ? "page" : undefined}
              className={cn(
                "flex min-h-11 items-center gap-1.5 border-b-2 text-sm font-medium",
                active ? "border-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
              )}
            >
              <Icon className="size-4" aria-hidden />
              {isArchive ? "Archived" : "Active"}
              {active && list && <span className="tabular-nums text-muted-foreground">{list.total}</span>}
            </Link>
          );
        })}
      </nav>
      {archived && (
        <p className="text-sm text-muted-foreground">
          Archived for the team. Approvals stay open and new inquiries return to the inbox. Gmail is unchanged.
        </p>
      )}
      {threads.length > 0 && (
        <p className="text-xs text-muted-foreground sm:hidden">
          Swipe left to {archived ? "restore" : "archive"} a lead.
        </p>
      )}

      {!archived && waiting.length > 0 && (
        <p className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-sm">
          <span className="font-medium text-amber-900 dark:text-amber-200">Waiting on the team:</span>
          {waiting.map((row) => (
            <Link
              key={row.thread_id}
              to={leadThreadPath(row.thread_id)}
              className="underline underline-offset-4"
            >
              {row.first_name} ({row.status === "draft_waiting" ? "draft" : "question"})
            </Link>
          ))}
        </p>
      )}

      {error && (
        <div role="alert" className="rounded-lg border border-destructive/50 p-3 text-sm">
          <p>{error}</p>
          <Button variant="outline" size="sm" className="mt-2" disabled={loading} onClick={() => void load()}>
            Try again
          </Button>
        </div>
      )}

      {!list && loading && <LoadingRows />}

      {list && threads.length === 0 && (
        <p className="rounded-lg border p-4 text-sm text-muted-foreground">
          {archived ? "No archived leads." : "No active leads. New Zillow inquiries will appear here."}
        </p>
      )}

      {threads.length > 0 && (
        <ul aria-label="Lead threads" className="divide-y overflow-hidden rounded-lg border">
          {threads.map((row) => (
            <ThreadItem
              key={row.thread_id}
              row={row}
              now={now}
              busy={busy === row.thread_id}
              onMove={() => void move(row)}
            />
          ))}
        </ul>
      )}

      {list && (offset > 0 || list.has_more) && (
        <nav aria-label="Lead pages" className="flex flex-wrap items-center justify-between gap-2 text-sm">
          <Button variant="outline" size="sm" disabled={loading || !offset} onClick={() => setOffset(offset - PAGE)}>
            Newer
          </Button>
          <span>{offset + 1}–{offset + threads.length} of {list.total}</span>
          <Button variant="outline" size="sm" disabled={loading || !list.has_more} onClick={() => setOffset(offset + PAGE)}>
            Older
          </Button>
        </nav>
      )}
    </section>
  );
}
