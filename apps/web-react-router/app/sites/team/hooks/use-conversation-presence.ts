import { useEffect, useRef } from "react";
import {
  watchPresence,
  type PresenceReport,
} from "~/sites/team/lib/conversation-presence";

const PRESENCE_URL = "/api/sernia-ai/push/presence";

/**
 * While this conversation is in front of its reader, the API sends them no
 * pushes about it. See lib/conversation-presence.ts.
 */
export function useConversationPresence(
  conversationId: string,
  getToken: () => Promise<string | null>,
  onChange: () => Promise<boolean>,
): void {
  // Clerk may hand a new getToken on a render; that is no reason to report
  // leaving and coming back.
  const tokenRef = useRef(getToken);
  tokenRef.current = getToken;
  const changeRef = useRef(onChange);
  changeRef.current = onChange;

  useEffect(() => {
    let active = true;
    let seen: string | null = null;
    let latestSeq = 0;
    const send = (report: PresenceReport) => {
      latestSeq = report.seq;
      void (async () => {
        const token = await tokenRef.current();
        if (!token) return;
        const response = await fetch(PRESENCE_URL, {
          method: "POST",
          // A "left" sent as the page is hidden or closed still goes out.
          keepalive: true,
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${token}`,
          },
          body: JSON.stringify(report),
        });
        const change = response.headers.get("X-Conversation-Change");
        if (
          active &&
          response.ok &&
          report.seq === latestSeq &&
          report.conversation_id === conversationId &&
          change && change !== seen &&
          await changeRef.current()
        ) {
          seen = change;
        }
      })().catch(() => {
        // A later heartbeat or foreground refresh can recover a missed update.
      });
    };
    const stop = watchPresence(conversationId, send, document, window);
    return () => {
      active = false;
      stop();
    };
  }, [conversationId]);
}
