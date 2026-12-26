export interface PendingRequestMarker {
  requestId?: string;
  fingerprint: string;
  occurrence: number;
  createdAt?: number;
}

export interface ChatRunStatus {
  id: string;
  status: "running" | "completed" | "failed" | "cancelled" | "interrupted";
  started_at: string;
  cancel_requested?: boolean;
  credit_limit?: { daily: boolean; key_id: string | null };
  can_steer?: boolean;
  follow_ups?: { id: string; text: string; included: boolean }[];
}

/**
 * An approval someone submitted, while the approved work is carried out. That
 * can take minutes and goes on without the page. "interrupted" means it
 * stopped before saving its result, so the action may have run. "checking" is
 * the page's own: its request broke, so it does not know yet what arrived.
 */
export interface ChatDecision {
  status: "running" | "interrupted" | "checking";
  call_ids: string[];
  denied_ids: string[];
  started_at: string | null;
}

export function requestHasSettled(
  run: ChatRunStatus | null | undefined,
  marker: PendingRequestMarker,
): boolean {
  return !!run && run.id === marker.requestId && run.status !== "running";
}

// IDs are regenerated when messages are dumped from the DB. Match submitted
// user turns by a digest of stable visible content instead. The digest keeps
// raw prompts and filenames out of sessionStorage while remaining comparable
// to the authoritative DB copy after a remount.
export async function userMessageFingerprint(message: any): Promise<string> {
  if (message?.role !== "user") return "";
  const parts = Array.isArray(message.parts) ? message.parts : [];
  const stableContent = parts
    .map((part: any) => {
      if (part.type === "text") return `text:${part.text ?? ""}`;
      if (part.type === "file") {
        // PydanticAI's Vercel adapter does not round-trip filenames when it
        // dumps URL/BinaryContent parts back to UI messages. Media type is the
        // stable field; occurrence ordering disambiguates repeated uploads.
        return `file:${part.mediaType ?? ""}`;
      }
      return part.type ?? "unknown";
    })
    .join("\u0000");

  const bytes = new TextEncoder().encode(stableContent);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}

export async function serverHasResponseForRequest(
  serverMessages: any[],
  marker: PendingRequestMarker,
): Promise<boolean> {
  let occurrence = 0;
  let submittedUserIndex = -1;

  for (let index = 0; index < serverMessages.length; index += 1) {
    if (
      (await userMessageFingerprint(serverMessages[index])) !==
      marker.fingerprint
    ) {
      continue;
    }
    occurrence += 1;
    if (occurrence === marker.occurrence) {
      submittedUserIndex = index;
      break;
    }
  }

  return (
    submittedUserIndex >= 0 &&
    serverMessages
      .slice(submittedUserIndex + 1)
      .some((message: any) => message.role === "assistant")
  );
}
