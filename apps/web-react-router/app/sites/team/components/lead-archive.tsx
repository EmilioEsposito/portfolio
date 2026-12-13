import { useEffect, useState } from "react";
import { useAuth } from "@clerk/react-router";
import { Archive, ArchiveRestore, Loader2 } from "lucide-react";

import { Button } from "~/components/ui/button";
import { ToastAction } from "~/components/ui/toast";
import { toast } from "~/components/ui/use-toast";
import { LEADS_API, type LeadThreadRow, refusal } from "~/sites/team/lib/lead-inbox";

// Undo can outlive the page that showed the toast. Refresh whichever view is now open.
const ARCHIVE_CHANGED = "lead-archive-changed";

export function useLeadArchive(refresh: () => void) {
  const { getToken } = useAuth();
  const [busy, setBusy] = useState<string | null>(null);

  useEffect(() => {
    const visible = () => {
      if (document.visibilityState === "visible") refresh();
    };
    window.addEventListener(ARCHIVE_CHANGED, refresh);
    document.addEventListener("visibilitychange", visible);
    return () => {
      window.removeEventListener(ARCHIVE_CHANGED, refresh);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [refresh]);

  async function move(row: LeadThreadRow, archived = !row.archived, undo = false) {
    setBusy(row.thread_id);
    try {
      const token = await getToken();
      const response = await fetch(`${LEADS_API}/${encodeURIComponent(row.thread_id)}/archive`, {
        method: "PUT",
        headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
        body: JSON.stringify({ archived, latest_conversation_id: row.latest_conversation_id }),
      });
      if (!response.ok) {
        throw new Error(refusal(response.status, await response.json().catch(() => null), "Could not move this lead"));
      }
      window.dispatchEvent(new Event(ARCHIVE_CHANGED));
      if (!undo) {
        toast({
          title: archived ? `${row.first_name} archived` : `${row.first_name} restored to the inbox`,
          action: <ToastAction altText="Undo move" onClick={() => void move(row, !archived, true)}>Undo</ToastAction>,
        });
      }
    } catch (error) {
      toast({ title: error instanceof Error ? error.message : "Could not move this lead.", variant: "destructive" });
    } finally {
      setBusy(null);
    }
  }
  return { busy, move };
}

export function ArchiveButton({
  row, busy, onMove, compact = false,
}: {
  row: LeadThreadRow;
  busy: boolean;
  onMove: () => void;
  compact?: boolean;
}) {
  const label = row.archived ? "Restore" : "Archive";
  const Icon = row.archived ? ArchiveRestore : Archive;
  return (
    <Button
      size={compact ? "icon" : "sm"}
      variant={compact ? "ghost" : "outline"}
      className={compact ? "mr-1 size-11 shrink-0 text-muted-foreground" : "gap-1.5"}
      title={label}
      aria-label={`${label} ${row.name}`}
      disabled={busy}
      onClick={onMove}
    >
      {busy ? <Loader2 className="size-4 animate-spin" /> : <Icon className="size-4" aria-hidden />}
      {!compact && label}
    </Button>
  );
}
