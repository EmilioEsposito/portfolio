import { privateChatInput } from "~/sites/team/lib/private-chat-input";
import type { Route } from "./+types/chat";
import { useState, useRef, useEffect, useCallback } from "react";
import { Link, useLocation, useSearchParams, useNavigate } from "react-router";
import { useChat } from "@ai-sdk/react";
import { DefaultChatTransport } from "ai";
import { useAuth } from "@clerk/react-router";
import { Button } from "~/components/ui/button";
import { useIsMobile } from "~/hooks/use-mobile";
import { useScrollToBottom } from "~/sites/team/hooks/use-scroll-to-bottom";
import { NotificationsButton, TeamDeviceBanner } from "~/sites/team/components/team-device";
import { ChatRunNotice } from "~/sites/team/components/chat-run-notice";
import { TeamHomeButton } from "~/sites/team/components/team-nav";
import { useVisualViewportHeight } from "~/sites/team/hooks/use-visual-viewport-height";
import { useConversationPresence } from "~/sites/team/hooks/use-conversation-presence";
import {
  usePullToRefresh,
  useIsStandalonePwa,
} from "~/sites/team/hooks/use-pull-to-refresh";
import { cn } from "~/lib/utils";
import {
  serverHasResponseForRequest,
  userMessageFingerprint,
  type PendingRequestMarker,
} from "~/sites/team/lib/sernia-chat-recovery";
import { Markdown } from "~/components/markdown";
import {
  AlertCircle,
  Building,
  StopCircle,
  Send,
  Loader2,
  Plus,
  RefreshCw,
  Phone,
  Upload,
  Menu,
} from "lucide-react";
import {
  ApprovalError,
  ToolApprovalCard,
  ToolResultCard,
  convertAllPendingFromApi,
  submitApprovalDecisions,
  type ApprovalDecisionPayload,
  type PendingApproval,
} from "~/sites/team/components/chat/tool-cards";
import { processMessage } from "~/sites/team/components/chat/process-message";
import { handOffFromState, splitHandOff, withHandOff } from "~/sites/team/lib/lead-hand-off";
import { leadThreadPath } from "~/sites/team/lib/lead-inbox";
import { useFileAttachments } from "~/sites/team/hooks/use-file-attachments";
import {
  FileAttachmentButton,
  FilePreviewStrip,
} from "~/sites/team/components/chat/file-attachment-area";
import { FileMessageDisplay } from "~/sites/team/components/chat/file-message-display";
import {
  AboveMessageBox,
  MessageBox,
} from "~/sites/team/components/chat/message-box";
import {
  SidebarProvider,
  SidebarInset,
  useSidebar,
} from "~/components/ui/sidebar";
import { ConversationSidebar } from "~/sites/team/components/conversation-sidebar";
import { teamTitle } from "~/sites/team/lib/team-meta";
import type { TeamPageHandle } from "./layout";

import {
  conversationStarted,
  conversationSettled,
  refreshConversations,
} from "~/sites/team/lib/sernia-conversations";
import {
  type ChatDecision,
  type ChatRunStatus,
  requestHasSettled,
} from "~/sites/team/lib/sernia-chat-recovery";

const API_BASE = "/api/sernia-ai";
const PENDING_REQUEST_STORAGE_PREFIX = "sernia-pending-request-";
/** How long to wait between looks at a decision being carried out. */
const DECISION_CHECK_MS = 3000;

function pendingRequestStorageKey(conversationId: string): string {
  return `${PENDING_REQUEST_STORAGE_PREFIX}${conversationId}`;
}

function clearPendingRequestMarkerStorage(conversationId: string): void {
  if (typeof window === "undefined") return;
  try {
    sessionStorage.removeItem(pendingRequestStorageKey(conversationId));
  } catch {
    // In-memory recovery still works if storage is unavailable.
  }
}

function readPendingRequestMarker(
  conversationId: string,
): PendingRequestMarker | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = sessionStorage.getItem(
      pendingRequestStorageKey(conversationId),
    );
    if (!raw) return null;
    const marker = JSON.parse(raw);
    if (
      typeof marker?.fingerprint === "string" &&
      Number.isInteger(marker?.occurrence) &&
      marker.occurrence > 0
    ) {
      return {
        requestId:
          typeof marker.requestId === "string" ? marker.requestId : undefined,
        fingerprint: marker.fingerprint,
        occurrence: marker.occurrence,
        createdAt:
          typeof marker.createdAt === "number" &&
          Number.isFinite(marker.createdAt)
            ? marker.createdAt
            : Date.now(),
      };
    }
    return null;
  } catch {
    return null;
  }
}

// This page brings its own sidebar: the conversations, with the team's navigation.
export const handle: TeamPageHandle = { ownSidebar: true };

export function meta({}: Route.MetaArgs) {
  return [
    { title: teamTitle("Sernia AI") },
    {
      name: "description",
      content:
        "AI assistant for Sernia Capital — manages tasks, searches info, sends messages, and builds knowledge over time.",
    },
  ];
}

const suggestedPrompts = [
  {
    title: "Browse team knowledge",
    prompt: "What documents and playbooks are in our team knowledge?",
  },
  {
    title: "Review recent observations",
    prompt: "Summarize recent observations and include the source of each report.",
  },
  {
    title: "Search for recent property info",
    prompt: "Search for recent property info",
  },
];

// ---------------------------------------------------------------------------
// Thinking state
// ---------------------------------------------------------------------------

function AssistantAvatar({ active = false }: { active?: boolean }) {
  return (
    <div className="relative w-8 h-8 shrink-0" aria-hidden="true">
      {active && (
        <span className="absolute -inset-1 animate-sernia-thinking-orbit">
          <span className="absolute left-1/2 top-0 w-1.5 h-1.5 -translate-x-1/2 rounded-full bg-primary shadow-[0_0_0_3px_hsl(var(--background))]" />
        </span>
      )}
      <div
        className={cn(
          "relative w-8 h-8 rounded-full bg-primary flex items-center justify-center",
          active &&
            "ring-1 ring-primary/25 ring-offset-2 ring-offset-background",
        )}
      >
        <Building className="w-4 h-4 text-primary-foreground" />
      </div>
    </div>
  );
}

function ThinkingBubble({
  label = "Sernia AI is thinking",
}: {
  label?: string;
}) {
  return (
    <div className="bg-muted/50 rounded-2xl px-4 py-2.5 shadow-sm text-sm text-muted-foreground">
      {label}
      <span aria-hidden="true">…</span>
    </div>
  );
}

function ThinkingIndicator({ label }: { label?: string }) {
  return (
    <div
      className="flex gap-3 justify-start"
      role="status"
      aria-live="polite"
      aria-atomic="true"
    >
      <AssistantAvatar active />
      <ThinkingBubble label={label} />
    </div>
  );
}

// Backend error responses are JSON bodies like {"error": "friendly message"}.
// The AI SDK surfaces the raw body as the Error message — unwrap it so users
// see the friendly text instead of JSON.
function formatStreamError(error: Error | undefined): string {
  const fallback = "The response was interrupted.";
  if (!error?.message) return fallback;
  try {
    const parsed = JSON.parse(error.message);
    return parsed.error || fallback;
  } catch {
    return error.message;
  }
}

// Lightweight signature for change detection between the rendered messages
// and the DB copy. Streamed and DB-dumped messages carry different ids for
// the same content, so compare role + visible content (text, tool call ids
// and states) instead of ids.
function messagesSignature(msgs: any[]): string {
  return msgs
    .map((m: any) => {
      const parts = Array.isArray(m.parts) ? m.parts : [];
      const content = parts
        .map((p: any) =>
          p.type === "text"
            ? p.text
            : p.toolCallId
              ? `${p.toolCallId}:${p.state ?? ""}:${p.input?.relay_delivery ?? ""}:${p.input?.relay_review ?? ""}:${p.output?.untrusted_reply?.id ?? ""}`
              : p.type,
        )
        .join("\u0000");
      return `${m.role}:${content}`;
    })
    .join("\u0001");
}

// ---------------------------------------------------------------------------
// Inner chat component — remounts on conversation switch via `key` prop
// ---------------------------------------------------------------------------

/** A message a new chat sends as it opens, and the lead conversation behind it. */
interface FirstSend {
  conversationId: string;
  text: string;
  handOffFrom: string;
}

/** The lead context a hand-off carried, folded away under the person's words. */
function LeadContext({
  context,
  leadConversationId,
}: {
  context: string;
  leadConversationId: string | null;
}) {
  return (
    <details className="max-w-full rounded-lg border bg-muted/40 text-xs text-muted-foreground">
      <summary className="cursor-pointer px-3 py-1.5 select-none">
        Lead context sent with this message
      </summary>
      <div className="border-t px-3 py-2 space-y-2">
        {leadConversationId && (
          <Link
            to={`/team/chat?id=${encodeURIComponent(leadConversationId)}`}
            className="underline underline-offset-2"
          >
            Open the lead agent's conversation
          </Link>
        )}
        <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">
          {context}
        </p>
      </div>
    </details>
  );
}

function ChatView({
  conversationId,
  initialMessages,
  initialDraft = "",
  initialRun,
  initialPending,
  initialAllPending,
  initialDecision,
  getToken,
  readOnly = false,
  onMountedChange,
  lead = false,
  handOffTo = null,
  handOffFrom = null,
  leadThreadId = null,
  onHandOff,
  firstSend = null,
  onFirstSendTaken,
}: {
  conversationId: string;
  initialMessages: any[];
  initialDraft?: string;
  initialRun: ChatRunStatus | null;
  initialPending: PendingApproval | null;
  initialAllPending?: PendingApproval[];
  initialDecision: ChatDecision | null;
  getToken: () => Promise<string | null>;
  readOnly?: boolean;
  onMountedChange?: (mounted: boolean) => void;
  /** A Zillow lead conversation: a message here hands the lead to Sernia AI. */
  lead?: boolean;
  /** The chat this lead conversation was handed to, if it was. */
  handOffTo?: string | null;
  /** A lead conversation's thread, linked as "Open lead". */
  leadThreadId?: string | null;
  /** The lead conversation this chat was started from, if it was. */
  handOffFrom?: string | null;
  onHandOff?: (words: string) => Promise<void>;
  /** A message to send as soon as this new chat opens (a hand-off's first). */
  firstSend?: FirstSend | null;
  onFirstSendTaken?: () => void;
}) {
  const [pendingApproval, setPendingApproval] =
    useState<PendingApproval | null>(initialPending);
  const [allPendingApprovals, setAllPendingApprovals] = useState<
    PendingApproval[]
  >(initialAllPending || (initialPending ? [initialPending] : []));
  const [isProcessingApproval, setIsProcessingApproval] = useState(false);
  // An answer already given to those approvals. Its work goes on without this
  // page, for minutes at times, so the page follows it until it is saved.
  const [decision, setDecision] = useState<ChatDecision | null>(initialDecision);
  const decisionUnderWay = !!decision && decision.status !== "interrupted";
  const approvalRequest = useRef<AbortController | null>(null);
  const [approvalError, setApprovalError] = useState<{
    text: string;
    /** The card says it too, for as long as it is there. */
    onCard: boolean;
  } | null>(null);
  // Typed feedback whose request broke, kept until it is known to have arrived.
  const [unconfirmedFeedback, setUnconfirmedFeedback] = useState<{
    text: string;
    callId: string;
  } | null>(null);
  const unconfirmedFeedbackRef = useRef(unconfirmedFeedback);
  unconfirmedFeedbackRef.current = unconfirmedFeedback;
  const [recoveryState, setRecoveryState] = useState<
    "idle" | "checking" | "failed"
  >("idle");
  const [recoveryCycle, setRecoveryCycle] = useState(0);
  const [isPreparingRequest, setIsPreparingRequest] = useState(false);
  const [pendingRequestMarker, setPendingRequestMarker] =
    useState<PendingRequestMarker | null>(
      () =>
        readPendingRequestMarker(conversationId) ??
        (initialRun?.status === "running"
          ? {
              requestId: initialRun.id,
              fingerprint: "",
              occurrence: 1,
              createdAt: Date.parse(initialRun.started_at),
            }
          : null),
    );
  const [serverRun, setServerRun] = useState<ChatRunStatus | null>(initialRun);
  const serverRunRef = useRef(serverRun);
  serverRunRef.current = serverRun;
  const [isCancelling, setIsCancelling] = useState(false);
  const [cancelError, setCancelError] = useState<string | null>(null);
  const draftKey = `sernia-draft-${conversationId}`;
  const [input, setInput] = useState(
    () =>
      (typeof window !== "undefined" && sessionStorage.getItem(draftKey)) || initialDraft,
  );
  const [sendingFollowUp, setSendingFollowUp] = useState(false);
  const [followUpError, setFollowUpError] = useState<string | null>(null);
  const [handOffError, setHandOffError] = useState<string | null>(null);
  const [handingOff, setHandingOff] = useState(false);
  // A chat that opens with a message to send never shows the empty welcome.
  const [openedWithSend] = useState(() => firstSend !== null);
  const followUpRequest = useRef<AbortController | null>(null);
  const followUpKey = `sernia-follow-up-${conversationId}`;
  // Reuse the input ID after an ambiguous HTTP response, including after reload.
  const [attempt, setAttempt] = useState<{
    runId: string;
    text: string;
    id: string;
  } | null>(() => {
    try {
      return JSON.parse(sessionStorage.getItem(followUpKey) ?? "null");
    } catch {
      return null;
    }
  });
  useEffect(() => {
    if (
      !attempt ||
      serverRun?.id !== attempt.runId ||
      !serverRun.follow_ups?.some((entry) => entry.id === attempt.id)
    )
      return;
    setInput((current) => (current.trim() === attempt.text ? "" : current));
    setAttempt(null);
    setFollowUpError(null);
    sessionStorage.removeItem(followUpKey);
  }, [attempt, followUpKey, serverRun]);

  // Persist draft to sessionStorage so it survives component remounts
  useEffect(() => {
    if (input) {
      sessionStorage.setItem(draftKey, input);
    } else {
      sessionStorage.removeItem(draftKey);
    }
  }, [input, draftKey]);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const [messagesContainerRef, messagesEndRef] =
    useScrollToBottom<HTMLDivElement>();
  const attachment = useFileAttachments();
  const lastChatHttpStatusRef = useRef<number | null>(null);

  useEffect(() => {
    onMountedChange?.(true);
    return () => onMountedChange?.(false);
  }, [onMountedChange]);

  const isStandalonePwa = useIsStandalonePwa();
  const pullDistance = usePullToRefresh({
    scrollContainerRef: messagesContainerRef,
    enabled: isStandalonePwa,
    threshold: 80,
    onRefresh: () => window.location.reload(),
  });
  const pullProgress = Math.min(pullDistance / 80, 1);

  // Transport is created once per mount (conversationId is stable for this instance)
  const transport = useRef(
    new DefaultChatTransport({
      api: `${API_BASE}/chat`,
      fetch: async (input, init) => {
        // A non-2xx response is a terminal server rejection, while a fetch
        // failure or a broken 2xx stream may still finish and persist in the
        // backend. Recovery polling is limited to the latter cases.
        lastChatHttpStatusRef.current = null;
        const response = await fetch(input, init);
        lastChatHttpStatusRef.current = response.status;
        if (!response.ok)
          conversationSettled(
            conversationId,
            pendingRequestRef.current?.requestId,
          );
        const marker = pendingRequestRef.current;
        if (
          response.ok &&
          marker?.requestId &&
          response.headers.get("X-Sernia-Steering") === "1"
        ) {
          setServerRun({
            id: marker.requestId,
            status: "running",
            can_steer: true,
            started_at: new Date(marker.createdAt ?? Date.now()).toISOString(),
          });
        }
        refreshConversations();
        return response;
      },
      headers: async () => {
        const token = await getToken();
        return { Authorization: `Bearer ${token}` };
      },
      prepareSendMessagesRequest: ({ messages, body, trigger }) => {
        const transformedMessages = privateChatInput(messages).map(
          (msg: any) => {
            if (msg.parts) {
              return {
                id: msg.id || crypto.randomUUID(),
                role: msg.role,
                parts: msg.parts,
              };
            }
            return {
              id: msg.id || crypto.randomUUID(),
              role: msg.role,
              parts: [{ type: "text", text: msg.content || "" }],
            };
          },
        );
        return {
          body: {
            trigger,
            id: conversationId,
            request_id: pendingRequestRef.current?.requestId,
            messages: transformedMessages,
            ...body,
          },
        };
      },
    }),
  ).current;

  const {
    messages,
    sendMessage,
    status,
    stop,
    setMessages,
    error,
    clearError,
  } = useChat({
    id: conversationId,
    messages: initialMessages,
    transport,
  });

  // Refs so async callbacks can read the latest values without re-subscribing
  const statusRef = useRef(status);
  statusRef.current = status;
  const isProcessingApprovalRef = useRef(isProcessingApproval);
  isProcessingApprovalRef.current = isProcessingApproval;
  const messagesRef = useRef(messages);
  messagesRef.current = messages;
  const authoritativeMessagesRef = useRef(initialMessages);
  const pendingRequestRef = useRef<PendingRequestMarker | null>(
    pendingRequestMarker,
  );
  const syncGenerationRef = useRef(0);
  const syncAbortControllerRef = useRef<AbortController | null>(null);
  const isPreparingRequestRef = useRef(false);

  const invalidateServerSync = useCallback(() => {
    syncGenerationRef.current += 1;
    syncAbortControllerRef.current?.abort();
    syncAbortControllerRef.current = null;
  }, []);

  const handleApprovalProcessingChange = useCallback(
    (processing: boolean) => {
      isProcessingApprovalRef.current = processing;
      if (processing) invalidateServerSync();
      else approvalRequest.current = null;
      setIsProcessingApproval(processing);
    },
    [invalidateServerSync],
  );

  /** A decision is on its way: show it as given, until the server says what became of it. */
  const handleApprovalSubmit = useCallback(
    (decisions: ApprovalDecisionPayload[]) => {
      const controller = new AbortController();
      setApprovalError(null);
      // The lead agent's approvals are saved at once, on the card itself.
      if (!lead) {
        approvalRequest.current = controller;
        setDecision({
          status: "running",
          call_ids: decisions.map((d) => d.tool_call_id),
          denied_ids: decisions.filter((d) => !d.approved).map((d) => d.tool_call_id),
          started_at: new Date().toISOString(),
        });
      }
      return controller.signal;
    },
    [lead],
  );

  /** Only the server knows whether the decision was taken: the sync that follows asks it. */
  const handleApprovalError = useCallback((error: ApprovalError, onCard = true) => {
    setDecision((current) => current && { ...current, status: "checking" });
    if (error.answered) setApprovalError({ text: error.message, onCard });
  }, []);

  const storePendingRequest = useCallback(
    (marker: PendingRequestMarker | null) => {
      pendingRequestRef.current = marker;
      setPendingRequestMarker(marker);
      if (marker) {
        try {
          sessionStorage.setItem(
            pendingRequestStorageKey(conversationId),
            JSON.stringify(marker),
          );
        } catch {
          // Keep the in-memory marker if browser storage is unavailable.
        }
      } else {
        clearPendingRequestMarkerStorage(conversationId);
      }
    },
    [conversationId],
  );

  const relayDraftId =
    allPendingApprovals.length === 1 &&
    allPendingApprovals[0].toolName === "agent_share" &&
    allPendingApprovals[0].toolCallId.startsWith("am_")
      ? allPendingApprovals[0].toolCallId
      : null;

  const rememberPendingRequest = useCallback(
    async (parts: any[]) => {
      invalidateServerSync();
      isPreparingRequestRef.current = true;
      setIsPreparingRequest(true);
      try {
        const fingerprint = await userMessageFingerprint({
          role: "user",
          parts,
        });
        let occurrence = 1;
        for (const message of authoritativeMessagesRef.current) {
          if ((await userMessageFingerprint(message)) === fingerprint) {
            occurrence += 1;
          }
        }
        const requestId = crypto.randomUUID();
        storePendingRequest({
          requestId,
          fingerprint,
          occurrence,
          createdAt: Date.now(),
        });
        setServerRun(null);
        setApprovalError(null);
        setCancelError(null);
        setFollowUpError(null);
        setAttempt(null);
        sessionStorage.removeItem(followUpKey);
        conversationStarted(
          conversationId,
          requestId,
          parts
            .filter((part) => part.type === "text")
            .map((part) => part.text)
            .join(" "),
        );
      } finally {
        isPreparingRequestRef.current = false;
        setIsPreparingRequest(false);
      }
    },
    [conversationId, followUpKey, invalidateServerSync, storePendingRequest],
  );

  // Re-sync the chat from the DB (the authoritative source). useChat only
  // reads its `messages` option at mount, so without this any response that
  // finishes after the stream dies client-side (mobile tab suspension,
  // network blip, provider error) stays invisible until a full page reload.
  const syncFromServer = useCallback(
    async (allowWhileActive = false) => {
      const chatActive = () =>
        statusRef.current === "submitted" || statusRef.current === "streaming";
      const busy = () => chatActive() || isProcessingApprovalRef.current;
      if (isProcessingApprovalRef.current || (!allowWhileActive && busy())) {
        return false;
      }
      const generation = syncGenerationRef.current + 1;
      syncGenerationRef.current = generation;
      syncAbortControllerRef.current?.abort();
      const controller = new AbortController();
      syncAbortControllerRef.current = controller;
      const pendingRequestAtStart = pendingRequestRef.current;
      try {
        const token = await getToken();
        const res = await fetch(
          `${API_BASE}/conversation/${conversationId}/messages`,
          {
            headers: { Authorization: `Bearer ${token}` },
            signal: controller.signal,
          },
        );
        if (!res.ok) return false;
        const data = await res.json();
        // Re-check after the awaits — the user may have hit send meanwhile.
        if (
          controller.signal.aborted ||
          generation !== syncGenerationRef.current ||
          isProcessingApprovalRef.current ||
          (!allowWhileActive && busy())
        ) {
          return false;
        }
        const serverMessages: any[] = data.messages || [];
        // Empty server copy = nothing persisted yet; keep local state.
        if (serverMessages.length === 0) return false;

        const pendingRequest =
          pendingRequestRef.current ?? pendingRequestAtStart;
        const run: ChatRunStatus | null = data.run ?? null;
        // A previous turn's snapshot must never replace a just-submitted turn.
        if (
          pendingRequest?.requestId &&
          run &&
          run.id !== pendingRequest.requestId
        )
          return false;
        if (run?.status === "running") {
          setServerRun(run);
          serverRunRef.current = run;
          if (!pendingRequest) {
            storePendingRequest({
              requestId: run.id,
              fingerprint: "",
              occurrence: 1,
              createdAt: Date.parse(run.started_at),
            });
          }
          if (!chatActive()) setMessages(serverMessages);
          setPendingApproval(null);
          setAllPendingApprovals([]);
          setDecision(null);
          return false;
        }
        if (
          pendingRequest &&
          !requestHasSettled(run, pendingRequest) &&
          !(await serverHasResponseForRequest(serverMessages, pendingRequest))
        )
          return false;
        // Digest comparison is asynchronous; a new request may have started
        // while it was running even though the fetch itself had completed.
        if (
          controller.signal.aborted ||
          generation !== syncGenerationRef.current ||
          (pendingRequestAtStart !== null &&
            pendingRequestRef.current !== pendingRequestAtStart)
        ) {
          return false;
        }

        if (allowWhileActive && chatActive()) {
          stop();
        }

        setServerRun(run);
        serverRunRef.current = run;
        const serverDecision: ChatDecision | null = data.decision ?? null;
        const underWay = serverDecision?.status === "running";
        setDecision(serverDecision);
        if (underWay) setApprovalError(null);
        if (
          messagesSignature(serverMessages) !==
            messagesSignature(messagesRef.current) &&
          // The feedback being acted on is saved with the result, so it is
          // only on this page until then.
          !(underWay && unconfirmedFeedbackRef.current)
        ) {
          setMessages(serverMessages);
          const allPending =
            run && run.status !== "completed"
              ? []
              : convertAllPendingFromApi(data.pending);
          setPendingApproval(allPending[0] ?? null);
          setAllPendingApprovals(allPending);
        }
        authoritativeMessagesRef.current = serverMessages;
        storePendingRequest(null);
        if (statusRef.current === "error") {
          clearError();
        }
        setRecoveryState("idle");
        // The lists read the conversation again once there is something new.
        if (!underWay) conversationSettled(conversationId, pendingRequest?.requestId);
        return true;
      } catch {
        // Network failure — keep whatever we have.
        return false;
      } finally {
        if (syncAbortControllerRef.current === controller) {
          syncAbortControllerRef.current = null;
        }
      }
    },
    [
      clearError,
      conversationId,
      getToken,
      setMessages,
      stop,
      storePendingRequest,
    ],
  );

  const handleStop = useCallback(async () => {
    const requestId =
      pendingRequestRef.current?.requestId ?? serverRunRef.current?.id;
    if (!requestId || isCancelling) return;
    setIsCancelling(true);
    setCancelError(null);
    try {
      const token = await getToken();
      const response = await fetch(
        `${API_BASE}/conversation/${conversationId}/cancel`,
        {
          method: "POST",
          headers: {
            Authorization: `Bearer ${token}`,
            "Content-Type": "application/json",
          },
          body: JSON.stringify({ request_id: requestId }),
        },
      );
      if (!response.ok)
        throw new Error("Couldn't cancel the response. Please try again.");
      const data = await response.json();
      setServerRun(data.run ?? null);
      serverRunRef.current = data.run ?? null;
      stop();
      setRecoveryCycle((cycle) => cycle + 1);
      void syncFromServer(true);
      refreshConversations();
    } catch (error) {
      setCancelError(
        error instanceof Error
          ? error.message
          : "Couldn't cancel the response.",
      );
    } finally {
      setIsCancelling(false);
    }
  }, [conversationId, getToken, isCancelling, stop, syncFromServer]);

  // A push completion signal can arrive in the narrow window before an
  // approval request leaves its processing state. Reconcile once processing
  // ends so that signal cannot be lost if the HTTP response itself broke.
  const wasProcessingApprovalRef = useRef(false);
  useEffect(() => {
    const wasProcessing = wasProcessingApprovalRef.current;
    wasProcessingApprovalRef.current = isProcessingApproval;
    if (wasProcessing && !isProcessingApproval) {
      void syncFromServer(true);
    }
  }, [isProcessingApproval, syncFromServer]);

  // Follow a decision until its work is saved. Each check waits for the one before.
  useEffect(() => {
    if (!decisionUnderWay || isProcessingApproval) return;
    let timer: ReturnType<typeof setTimeout>;
    let stopped = false;
    const check = async () => {
      if (document.visibilityState === "visible") await syncFromServer(true);
      if (!stopped) timer = setTimeout(check, DECISION_CHECK_MS);
    };
    timer = setTimeout(check, DECISION_CHECK_MS);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [decisionUnderWay, isProcessingApproval, syncFromServer]);

  // Feedback that never arrived, or was not acted on, goes back into the message box.
  useEffect(() => {
    if (!unconfirmedFeedback || isProcessingApproval || decisionUnderWay) return;
    setUnconfirmedFeedback(null);
    if (allPendingApprovals[0]?.toolCallId !== unconfirmedFeedback.callId) return;
    setInput((current) => current || unconfirmedFeedback.text);
    if (decision) return; // Interrupted: the card says so.
    setApprovalError({
      text: "Your message didn't reach Sernia AI. Check your connection and send it again.",
      onCard: false,
    });
  }, [allPendingApprovals, decision, decisionUnderWay, isProcessingApproval, unconfirmedFeedback]);

  useEffect(
    () => () => {
      syncGenerationRef.current += 1;
      syncAbortControllerRef.current?.abort();
      followUpRequest.current?.abort();
    },
    [],
  );

  // Sync when the tab regains visibility or the network comes back. Allow an
  // authoritative completed response to replace a locally stuck stream — a
  // suspended mobile tab can retain "submitted"/"streaming" indefinitely.
  useEffect(() => {
    const handleVisibility = () => {
      if (document.visibilityState !== "visible") return;
      // A phone can leave a request it suspended hanging for good. The work
      // goes on without it, so stop waiting for it and follow the server.
      if (approvalRequest.current) approvalRequest.current.abort();
      else syncFromServer(true);
    };
    const handleOnline = () => syncFromServer(true);
    document.addEventListener("visibilitychange", handleVisibility);
    window.addEventListener("online", handleOnline);
    return () => {
      document.removeEventListener("visibilitychange", handleVisibility);
      window.removeEventListener("online", handleOnline);
    };
  }, [syncFromServer]);

  // No push about this conversation while it is in front of its reader.
  useConversationPresence(conversationId, getToken, syncFromServer);

  // When this view is mounted, apply focused completion signals in place so
  // attachments, drafts, scroll state, and the selected admin tab are kept.
  useEffect(() => {
    const handleServiceWorkerMessage = (event: MessageEvent) => {
      const isCompletionSignal =
        event.data?.type === "response-ready" ||
        event.data?.type === "notification-click";
      if (
        isCompletionSignal &&
        event.data.data?.conversation_id === conversationId
      ) {
        void syncFromServer(true);
      }
    };

    navigator.serviceWorker?.addEventListener(
      "message",
      handleServiceWorkerMessage,
    );
    return () =>
      navigator.serviceWorker?.removeEventListener(
        "message",
        handleServiceWorkerMessage,
      );
  }, [conversationId, syncFromServer]);

  // A suspended browser can keep a dead stream marked as active indefinitely.
  useEffect(() => {
    if (
      !pendingRequestMarker ||
      (status !== "submitted" && status !== "streaming")
    )
      return;
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") void syncFromServer(true);
    }, 3000);
    return () => clearInterval(timer);
  }, [pendingRequestMarker, status, syncFromServer]);

  // Confirm every submitted turn against the authoritative DB copy. The
  // marker survives remounts, so switching tabs/conversations or reloading
  // cannot unlock a conversation while its backend run is still active.
  useEffect(() => {
    const isRecoverableInterruption =
      lastChatHttpStatusRef.current === null ||
      (lastChatHttpStatusRef.current >= 200 &&
        lastChatHttpStatusRef.current < 300);

    if (status === "submitted" || status === "streaming") {
      setRecoveryState("idle");
      return;
    }

    if (status === "error" && !isRecoverableInterruption) {
      // A non-2xx response means the server rejected the request before a run
      // began, so there is no background work to protect from overlap.
      storePendingRequest(null);
      setRecoveryState("failed");
      if (lastChatHttpStatusRef.current === 409)
        lastChatHttpStatusRef.current = null;
      void syncFromServer(true);
      return;
    }

    if (status !== "ready" && status !== "error") {
      setRecoveryState("idle");
      return;
    }

    if (!pendingRequestMarker) {
      setRecoveryState(status === "error" ? "failed" : "idle");
      return;
    }

    let cancelled = false;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    // Long tool-heavy runs regularly take close to a minute. Keep checking
    // for ~85 seconds before asking the user to intervene.
    const retryDelays = [
      0, 1000, 2000, 4000, 8000, 10000, 10000, 10000, 10000, 10000, 10000,
      10000,
    ];

    const wait = (delay: number) =>
      new Promise<void>((resolve) => {
        retryTimer = setTimeout(resolve, delay);
      });

    const recover = async () => {
      setRecoveryState("checking");

      let attempt = 0;
      while (
        attempt < retryDelays.length ||
        serverRunRef.current?.status === "running"
      ) {
        const delay =
          serverRunRef.current?.status === "running"
            ? 2000
            : retryDelays[attempt];
        attempt += 1;
        if (delay > 0) await wait(delay);
        const currentStatus = statusRef.current;
        if (
          cancelled ||
          pendingRequestRef.current === null ||
          (currentStatus !== "ready" && currentStatus !== "error")
        ) {
          return;
        }

        const recovered = await syncFromServer();
        if (recovered) {
          return;
        }
      }

      if (!cancelled) setRecoveryState("failed");
    };

    void recover();

    return () => {
      cancelled = true;
      if (retryTimer) clearTimeout(retryTimer);
    };
  }, [
    pendingRequestMarker,
    recoveryCycle,
    status,
    storePendingRequest,
    syncFromServer,
  ]);

  // Extract ALL pending approvals from latest assistant message
  // PydanticAI requires results for all deferred tool calls, so we need to track all of them
  useEffect(() => {
    if (status !== "ready") return;
    if (
      pendingRequestMarker ||
      (serverRun && serverRun.status !== "completed")
    ) {
      setPendingApproval(null);
      setAllPendingApprovals([]);
      return;
    }

    const lastAssistantMsg = [...messages]
      .reverse()
      .find((m) => m.role === "assistant");
    if (!lastAssistantMsg) {
      setPendingApproval(null);
      setAllPendingApprovals([]);
      return;
    }

    const parts = (lastAssistantMsg as any).parts || [];
    const allPending: PendingApproval[] = [];

    for (const part of parts) {
      if (!part.type?.startsWith("tool-")) continue;
      const toolName = part.type.replace("tool-", "");
      const isPending =
        part.state === "input-available" && part.output === undefined;

      if (isPending && part.toolCallId && part.input) {
        allPending.push({
          toolCallId: part.toolCallId,
          toolName,
          args: part.input,
        });
      }
    }

    if (allPending.length > 0) {
      setPendingApproval(allPending[0]); // Display the first one
      setAllPendingApprovals(allPending); // Track all for API call
    } else {
      setPendingApproval(null);
      setAllPendingApprovals([]);
    }
  }, [messages, status, pendingRequestMarker, serverRun]);

  const isRecoverableStreamError =
    status === "error" &&
    (lastChatHttpStatusRef.current === null ||
      (lastChatHttpStatusRef.current >= 200 &&
        lastChatHttpStatusRef.current < 300));
  const canRecoverResponse =
    pendingRequestMarker !== null || isRecoverableStreamError;
  const isRecoveringResponse =
    canRecoverResponse &&
    (status === "ready" || status === "error") &&
    recoveryState !== "failed";
  // A recoverable disconnect means the backend may still be executing. Keep
  // this conversation locked even after automatic polling pauses so a second
  // run cannot race and overwrite the first run's persisted history. The user
  // can keep checking or start a separate conversation from the header.
  const hasUnresolvedResponse =
    canRecoverResponse || isPreparingRequest || decisionUnderWay;

  const canSteer =
    !readOnly &&
    serverRun?.status === "running" &&
    serverRun.can_steer &&
    !serverRun.cancel_requested &&
    !isCancelling &&
    !isProcessingApproval &&
    (!pendingRequestMarker?.requestId ||
      pendingRequestMarker.requestId === serverRun.id);

  async function sendFollowUp(runId: string) {
    const text = input.trim();
    if (!text || attachment.hasFiles || followUpRequest.current) return;
    const controller = new AbortController();
    followUpRequest.current = controller;
    setSendingFollowUp(true);
    setFollowUpError(null);
    const next =
      attempt?.runId === runId && attempt.text === text
        ? attempt
        : { runId, text, id: crypto.randomUUID() };
    try {
      sessionStorage.setItem(followUpKey, JSON.stringify(next));
      setAttempt(next);
      const token = await getToken();
      const response = await fetch(
        `${API_BASE}/conversation/${conversationId}/follow-ups`,
        {
          method: "POST",
          headers: {
            Authorization: `Bearer ${token}`,
            "Content-Type": "application/json",
          },
          signal: controller.signal,
          body: JSON.stringify({ request_id: runId, input_id: next.id, text }),
        },
      );
      if (!response.ok) {
        const detail = (await response.json().catch(() => ({}))).detail;
        throw new Error(
          typeof detail === "string" ? detail : "Couldn't send the follow-up.",
        );
      }
      const entry = await response.json();
      if (controller.signal.aborted) return;
      setServerRun((current) => {
        if (
          !current ||
          current.id !== runId ||
          current.follow_ups?.some((item) => item.id === entry.id)
        )
          return current;
        return {
          ...current,
          follow_ups: [...(current.follow_ups ?? []), entry],
        };
      });
      setInput((current) => (current.trim() === text ? "" : current));
      setAttempt(null);
      sessionStorage.removeItem(followUpKey);
    } catch (error) {
      if (controller.signal.aborted) return;
      setFollowUpError(
        error instanceof Error
          ? error.message
          : "Couldn't confirm the follow-up. Try again.",
      );
    } finally {
      followUpRequest.current = null;
      if (!controller.signal.aborted) {
        setSendingFollowUp(false);
        void syncFromServer(true);
      }
    }
  }

  const composerLocked =
    status === "submitted" ||
    status === "streaming" ||
    isProcessingApproval ||
    hasUnresolvedResponse;
  const composerDisabled = sendingFollowUp || (composerLocked && !canSteer);
  const sendDisabled =
    composerDisabled ||
    (canSteer
      ? !input.trim() || attachment.hasFiles
      : !input.trim() && (!attachment.hasFiles || !!pendingApproval || lead));

  // On a phone the suggestions step aside for a message being written, which
  // needs the room; tapping one would send it and leave that message behind.
  const isMobile = useIsMobile();
  const hasDraft = input !== "" || attachment.hasFiles;

  const handleSubmit = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (followUpRequest.current) return;
    if (canSteer && serverRun) {
      await sendFollowUp(serverRun.id);
      return;
    }
    if (
      status === "submitted" ||
      status === "streaming" ||
      isProcessingApproval ||
      hasUnresolvedResponse ||
      pendingRequestRef.current !== null ||
      isPreparingRequestRef.current
    ) {
      return;
    }

    const text = input.trim();
    const hasContent = text || attachment.hasFiles;
    if (!hasContent) return;

    // A lead conversation cannot be continued. What is typed here opens a new
    // chat where Sernia AI takes the lead on (the page does that), and the
    // card left waiting here is closed once that chat has started.
    if (lead) {
      if (!text || !onHandOff) return;
      setHandOffError(null);
      setHandingOff(true);
      handleApprovalProcessingChange(true);
      try {
        await onHandOff(text);
        sessionStorage.removeItem(draftKey);
      } catch (err) {
        setHandOffError(
          err instanceof Error && err.message
            ? err.message
            : "Couldn't hand this lead to Sernia AI. Try again.",
        );
      } finally {
        setHandingOff(false);
        handleApprovalProcessingChange(false);
      }
      return;
    }

    // Deny-with-feedback path: when a HITL approval is pending and the user
    // types a message, submit implicitly denies every pending tool call and
    // attaches the typed text as a real user turn. The backend passes the
    // text to PydanticAI's agent.run(user_prompt=...), which bundles it with
    // the ToolReturnParts into a single ModelRequest (UserPromptPart). So it
    // lives in the DB as a normal chat turn, not just a tool-denial reason.
    // This also collapses the old two-round-trip flow (deny → wait → type
    // feedback) into one LLM call.
    if (allPendingApprovals.length > 0 && text && !relayDraftId) {
      handleApprovalProcessingChange(true);
      // Render the user's message optimistically so the chat feels responsive.
      // On refresh, the same text will load from the DB as a UserPromptPart;
      // IDs differ but the visible bubble is identical so there is no dupe.
      const optimisticUserMsg = {
        id: crypto.randomUUID(),
        role: "user" as const,
        parts: [{ type: "text", text }],
      };
      setMessages((prev: any[]) => [...prev, optimisticUserMsg]);
      setInput("");
      const decisions = allPendingApprovals.map((p) => ({
        tool_call_id: p.toolCallId,
        approved: false,
        reason: text,
      }));
      try {
        const result = await submitApprovalDecisions({
          apiBase: API_BASE,
          conversationId,
          getToken,
          decisions,
          userMessage: text,
          signal: handleApprovalSubmit(decisions),
        });
        handleApprovalComplete(result);
      } catch (err) {
        console.error("Deny-with-feedback error:", err);
        if (err instanceof ApprovalError && !err.refused) {
          setUnconfirmedFeedback({ text, callId: decisions[0].tool_call_id });
        } else {
          setInput(text);
          setMessages((prev: any[]) =>
            prev.filter((m) => m.id !== optimisticUserMsg.id),
          );
        }
        handleApprovalError(
          err instanceof ApprovalError
            ? err
            : new ApprovalError("Failed to submit feedback", true, true),
          false,
        );
      } finally {
        handleApprovalProcessingChange(false);
      }
      return;
    }

    const parts: any[] = [
      ...attachment.files.map((f) => ({
        type: "file",
        mediaType: f.mediaType,
        url: f.url,
        filename: f.filename,
      })),
    ];
    if (text) {
      parts.push({ type: "text", text });
    }
    setPendingApproval(null);
    setAllPendingApprovals([]);
    await rememberPendingRequest(parts);
    if (relayDraftId) {
      sendMessage({ role: "user", parts }, { body: { decline_relay_draft: relayDraftId } });
    } else {
      sendMessage({ role: "user", parts });
    }
    setInput("");
    attachment.clearFiles();
  };

  const handleSuggestedPrompt = async (prompt: string) => {
    if (
      status === "submitted" ||
      status === "streaming" ||
      isProcessingApproval ||
      hasUnresolvedResponse ||
      pendingRequestRef.current !== null ||
      isPreparingRequestRef.current
    ) {
      return;
    }
    const parts: any[] = [{ type: "text", text: prompt }];
    setPendingApproval(null);
    setAllPendingApprovals([]);
    await rememberPendingRequest(parts);
    sendMessage({ role: "user", parts });
  };

  // A hand-off opens this chat with its first message ready: send it once, as
  // a typed message would be sent, naming the lead conversation it came from.
  const firstSendTakenRef = useRef(false);
  useEffect(() => {
    if (!firstSend || firstSendTakenRef.current) return;
    firstSendTakenRef.current = true;
    onFirstSendTaken?.();
    const parts: any[] = [{ type: "text", text: firstSend.text }];
    void (async () => {
      await rememberPendingRequest(parts);
      sendMessage(
        { role: "user", parts },
        { body: { handoff_from: firstSend.handOffFrom } },
      );
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [firstSend]);

  const handleApprovalComplete = useCallback(
    (result: any) => {
      setPendingApproval(null);
      setAllPendingApprovals([]);
      setDecision(null);
      // The conversation list and the navigation's approvals badge read it again.
      refreshConversations();

      const decisionMap = new Map<string, boolean>();
      if (result.decisions) {
        for (const d of result.decisions) {
          decisionMap.set(d.tool_call_id, d.approved);
        }
      }

      // Backend returns actual tool results keyed by tool_call_id
      const toolResults: Record<string, string> = result.tool_results || {};

      // If the backend surfaced a new round of pending approvals (because the
      // resumed agent called more deferred tools), we need to render a fresh
      // approval card. Build assistant-message parts that mirror what the
      // streaming chat would have produced (state: "input-available", no output).
      const newPendingParts =
        Array.isArray(result.pending) && result.pending.length > 0
          ? result.pending.map((p: any) => ({
              type: `tool-${p.tool_name}`,
              toolCallId: p.tool_call_id,
              input: p.args || {},
              state: "input-available",
            }))
          : [];

      setMessages((prev: any[]) => {
        const updated = [...prev];
        let lastAssistantIdx = -1;
        for (let index = updated.length - 1; index >= 0; index -= 1) {
          if (updated[index].role === "assistant") {
            lastAssistantIdx = index;
            break;
          }
        }
        if (lastAssistantIdx >= 0) {
          const lastMsg = updated[lastAssistantIdx];
          if (lastMsg.parts) {
            lastMsg.parts = lastMsg.parts.map((part: any) => {
              if (
                part.type?.startsWith("tool-") &&
                part.state === "input-available"
              ) {
                const wasApproved = part.toolCallId
                  ? (decisionMap.get(part.toolCallId) ?? true)
                  : true;
                const realResult = part.toolCallId
                  ? toolResults[part.toolCallId]
                  : undefined;
                const relayText = part.type === "tool-agent_share" && wasApproved
                  ? result.approvedText?.[part.toolCallId]
                  : undefined;
                // Match the Vercel AI SDK / PydanticAI adapter's on-refresh
                // encoding: denied returns use state "output-denied" so the
                // renderer doesn't have to sniff the output string.
                return {
                  ...part,
                  ...(typeof relayText === "string" && realResult
                    ? { input: { ...part.input, text: relayText } }
                    : {}),
                  state: wasApproved ? "output-available" : "output-denied",
                  output:
                    realResult ||
                    (wasApproved ? "Completed" : "Denied by user"),
                };
              }
              return part;
            });
          }
          updated[lastAssistantIdx] = { ...lastMsg };
        }

        const followUpParts: any[] = [];
        if (result.output) {
          followUpParts.push({ type: "text", text: result.output });
        }
        followUpParts.push(...newPendingParts);

        if (followUpParts.length > 0) {
          updated.push({
            id: crypto.randomUUID(),
            role: "assistant" as const,
            parts: followUpParts,
          });
        }

        authoritativeMessagesRef.current = updated;
        return updated;
      });

      // If there are new pending approvals, immediately reflect them in state
      // so the approval card shows without waiting for the messages-watcher
      // useEffect to tick.
      if (newPendingParts.length > 0) {
        const asPendingApprovals: PendingApproval[] = newPendingParts.map(
          (p: any) => ({
            toolCallId: p.toolCallId,
            toolName: p.type.replace("tool-", ""),
            args: p.input,
          }),
        );
        setPendingApproval(asPendingApprovals[0]);
        setAllPendingApprovals(asPendingApprovals);
      }
    },
    [setMessages],
  );

  const isAiThinking =
    status === "submitted" ||
    status === "streaming" ||
    isPreparingRequest ||
    isProcessingApproval ||
    decisionUnderWay ||
    isRecoveringResponse;
  const lastMessageIsAssistant =
    messages[messages.length - 1]?.role === "assistant";
  const lastAssistantHasVisibleContent =
    lastMessageIsAssistant &&
    processMessage(messages[messages.length - 1]).segments.length > 0;
  const activityLabel = serverRun?.cancel_requested
    ? "Cancelling response"
    : serverRun?.status === "running" &&
        (status === "ready" || status === "error")
      ? "Sernia AI is working in the background"
      : isRecoveringResponse
        ? status === "ready"
          ? "Confirming your response"
          : "Reconnecting to your response"
        : isProcessingApproval && lead
          ? handingOff
            ? "Handing this lead to Sernia AI"
            : "Saving"
          : "Sernia AI is thinking";
  const showStreamError =
    (status === "error" && !isRecoverableStreamError) ||
    (canRecoverResponse && recoveryState === "failed");

  return (
    <>
      {/* Messages */}
      <div
        ref={messagesContainerRef}
        className="flex flex-col min-w-0 gap-6 flex-1 overflow-y-scroll overflow-x-hidden overscroll-none pt-4 relative"
        {...(composerLocked
          ? {
              onDragOver: (e) => e.preventDefault(),
              onDrop: (e) => e.preventDefault(),
            }
          : attachment.dropTargetProps)}
      >
        {isStandalonePwa && pullDistance > 0 && (
          <div
            className="absolute inset-x-0 top-0 flex justify-center pointer-events-none z-10"
            style={{
              transform: `translateY(${pullDistance - 32}px)`,
              opacity: pullProgress,
            }}
          >
            <div className="rounded-full bg-background/90 border shadow-sm p-2">
              <RefreshCw
                className={cn(
                  "w-4 h-4 text-muted-foreground",
                  pullProgress >= 1 && "text-primary",
                )}
                style={{ transform: `rotate(${pullProgress * 360}deg)` }}
              />
            </div>
          </div>
        )}
        {attachment.isDragging && (
          <div className="absolute inset-0 z-10 flex items-center justify-center bg-background/80 border-2 border-dashed border-primary rounded-lg m-2">
            <div className="flex flex-col items-center gap-2 text-primary">
              <Upload className="w-8 h-8" />
              <p className="text-sm font-medium">Drop files here</p>
            </div>
          </div>
        )}
        {messages.length === 0 && !openedWithSend ? (
          <div className="mx-auto w-full max-w-3xl px-4">
            <div className="flex flex-col items-center gap-4 py-8">
              <div className="w-16 h-16 rounded-full bg-primary/10 flex items-center justify-center">
                <Building className="w-8 h-8 text-primary" />
              </div>
              <h2 className="text-2xl font-bold">Sernia AI</h2>
              <p className="text-sm text-muted-foreground text-center max-w-md">
                Your AI assistant for Sernia Capital. Manages tasks, searches
                info, sends messages, and builds knowledge over time.
              </p>
            </div>
          </div>
        ) : (
          <div className="mx-auto w-full max-w-3xl px-4 space-y-6">
            {messages.map((message, index) => {
              const { segments } = processMessage(message);
              const isLastAssistant =
                message.role === "assistant" && index === messages.length - 1;
              // A user turn can hold only bookkeeping (the tools a loaded
              // skill made available): nothing to show, so no empty row.
              if (message.role === "user" && segments.length === 0) return null;

              return (
                <div
                  key={message.id || index}
                  className={cn(
                    "flex gap-3",
                    message.role === "user" ? "justify-end" : "justify-start",
                  )}
                >
                  {message.role === "assistant" && (
                    <AssistantAvatar active={isLastAssistant && isAiThinking} />
                  )}

                  <div
                    className={cn(
                      "flex flex-col gap-2 max-w-[85%] min-w-0",
                      message.role === "user" && "items-end",
                    )}
                  >
                    {message.role === "user" ? (
                      <>
                        <FileMessageDisplay
                          files={
                            segments.filter((s) => s.type === "file") as any
                          }
                        />
                        {segments.some((s) => s.type === "text") &&
                          (() => {
                            // A hand-off's first message carries the lead
                            // context after the person's words: show their
                            // words, and keep the context folded away.
                            const { words, context } = splitHandOff(
                              (segments.find((s) => s.type === "text") as any)
                                .content,
                            );
                            return (
                              <>
                                <div className="bg-primary text-primary-foreground rounded-2xl px-4 py-2.5 shadow-sm overflow-hidden max-w-full">
                                  <p className="text-sm whitespace-pre-wrap [overflow-wrap:anywhere]">
                                    {words}
                                  </p>
                                </div>
                                {context !== null && (
                                  <LeadContext
                                    context={context}
                                    leadConversationId={handOffFrom}
                                  />
                                )}
                              </>
                            );
                          })()}
                      </>
                    ) : (
                      <>
                        {segments.map((seg, i) =>
                          seg.type === "text" ? (
                            <div
                              key={i}
                              className="bg-muted/50 rounded-2xl px-4 py-2.5 shadow-sm overflow-hidden min-w-0"
                            >
                              <div className="text-sm prose prose-sm dark:prose-invert max-w-none [overflow-wrap:anywhere]">
                                <Markdown>{seg.content}</Markdown>
                              </div>
                            </div>
                          ) : seg.type === "tool" ? (
                            <ToolResultCard
                              key={seg.toolCallId}
                              toolName={seg.toolName}
                              args={seg.args}
                              result={
                                typeof seg.result === "string"
                                  ? seg.result
                                  : JSON.stringify(seg.result)
                              }
                              denied={seg.denied}
                              failed={seg.failed}
                            />
                          ) : null,
                        )}

                        {isLastAssistant &&
                          isAiThinking &&
                          !(decisionUnderWay && pendingApproval) &&
                          (segments.length === 0 ||
                            decisionUnderWay ||
                            isRecoveringResponse) && (
                            <div
                              role="status"
                              aria-live="polite"
                              aria-atomic="true"
                            >
                              <ThinkingBubble label={activityLabel} />
                            </div>
                          )}

                        {isLastAssistant && pendingApproval && (
                          <ToolApprovalCard
                            // Another request is another card.
                            key={allPendingApprovals.map((p) => p.toolCallId).join()}
                            pending={pendingApproval}
                            allPending={allPendingApprovals}
                            conversationId={conversationId}
                            decision={decision}
                            onSubmit={handleApprovalSubmit}
                            onSubmitError={handleApprovalError}
                            onApprovalComplete={handleApprovalComplete}
                            onProcessingChange={handleApprovalProcessingChange}
                            isProcessing={isProcessingApproval}
                            getToken={getToken}
                            apiBase={API_BASE}
                          />
                        )}
                      </>
                    )}
                  </div>

                  {message.role === "user" && (
                    <div className="shrink-0">
                      <div className="w-8 h-8 rounded-full bg-muted flex items-center justify-center text-sm font-medium">
                        U
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
        <div className="mx-auto w-full max-w-3xl px-4 space-y-6">
          {isAiThinking && !lastMessageIsAssistant && (
            <ThinkingIndicator label={activityLabel} />
          )}
          {isAiThinking &&
            lastMessageIsAssistant &&
            lastAssistantHasVisibleContent &&
            !decisionUnderWay &&
            !isRecoveringResponse && (
              <span className="sr-only" role="status" aria-live="polite">
                {activityLabel}
              </span>
            )}
          {serverRun && <ChatRunNotice run={serverRun} />}
          {serverRun?.follow_ups
            ?.filter(
              (entry) =>
                !entry.included ||
                status === "streaming" ||
                status === "submitted",
            )
            .map((entry) => (
              <div
                key={entry.id}
                role="status"
                className="ml-auto w-fit max-w-full rounded-lg bg-muted px-3 py-2"
              >
                <p className="whitespace-pre-wrap break-words">{entry.text}</p>
                <small className="text-muted-foreground">
                  {entry.included
                    ? "Included in this response"
                    : serverRun.status === "running"
                      ? "Queued for the next model request"
                      : "Response ended before this follow-up was used"}
                </small>
                {!entry.included &&
                  serverRun.status !== "running" &&
                  !input &&
                  !readOnly && (
                    <Button
                      type="button"
                      variant="link"
                      size="sm"
                      onClick={() => {
                        setInput(entry.text);
                        textareaRef.current?.focus();
                      }}
                    >
                      Use as draft
                    </Button>
                  )}
              </div>
            ))}
          {followUpError && (
            <p role="alert" className="text-sm text-destructive">
              {followUpError}
            </p>
          )}
          {cancelError && (
            <p role="alert" className="text-sm text-destructive">
              {cancelError}
            </p>
          )}
          {approvalError &&
            !decisionUnderWay &&
            !(approvalError.onCard && pendingApproval) && (
              <p role="alert" className="text-sm text-destructive">
                {approvalError.text}
              </p>
            )}
          {showStreamError && (
            <div className="flex items-start gap-3 rounded-lg border border-red-300 bg-red-50 dark:bg-red-950/20 px-4 py-3 text-sm text-red-700 dark:text-red-400">
              <AlertCircle className="w-4 h-4 mt-0.5 shrink-0" />
              <div className="flex-1 min-w-0">
                <p>{formatStreamError(error)}</p>
                {canRecoverResponse && (
                  <p className="text-xs opacity-80 mt-1">
                    {pendingRequestMarker?.createdAt
                      ? `Request started at ${new Date(
                          pendingRequestMarker.createdAt,
                        ).toLocaleTimeString()}. `
                      : ""}
                    The response may still finish in the background. This
                    conversation stays locked to prevent overlapping runs; check
                    again, start a new conversation, or cancel the response.
                  </p>
                )}
              </div>
              {canRecoverResponse && (
                <div className="flex shrink-0 flex-col gap-1">
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      setRecoveryState("checking");
                      setRecoveryCycle((cycle) => cycle + 1);
                    }}
                  >
                    Check again
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={handleStop}
                    disabled={isCancelling}
                  >
                    Cancel response
                  </Button>
                </div>
              )}
            </div>
          )}
          <div
            ref={messagesEndRef}
            className="shrink-0 min-w-[24px] min-h-[24px]"
          />
        </div>
      </div>

      {/* Hidden file input */}
      <input
        ref={attachment.fileInputRef}
        type="file"
        accept={attachment.acceptString}
        multiple
        className="hidden"
        onChange={attachment.handleFileInputChange}
      />

      {/* Input Area — hidden for read-only SMS conversations. It sits at the
          bottom of the chat, which on a phone covers exactly the visible
          screen (.chat-shell), so it stays directly above the iOS keyboard. */}
      {readOnly ? (
        <div className="chat-composer shrink-0 flex items-center justify-center px-4 pt-3 pb-[calc(0.75rem+env(safe-area-inset-bottom))] border-t text-sm text-muted-foreground bg-background">
          <Phone className="w-4 h-4 mr-2" />
          SMS conversation — reply via text message
        </div>
      ) : (
        <div className="chat-composer min-h-0 flex mx-auto px-4 bg-background pt-3 md:pt-4 pb-[calc(0.75rem+env(safe-area-inset-bottom))] md:pb-[calc(1rem+env(safe-area-inset-bottom))] gap-2 w-full md:max-w-3xl border-t">
          {messages.length === 0 && !openedWithSend ? (
            <div className="flex flex-col gap-4 w-full">
              <AboveMessageBox className="gap-4">
                {!(isMobile && hasDraft) && (
                  <>
                    <p className="text-sm text-muted-foreground text-center">
                      Try a suggestion or type your own request
                    </p>
                    <div className="grid sm:grid-cols-3 gap-2">
                      {suggestedPrompts.map((suggestion, idx) => (
                        <Button
                          key={idx}
                          variant="ghost"
                          type="button"
                          onClick={() =>
                            handleSuggestedPrompt(suggestion.prompt)
                          }
                          disabled={
                            status === "submitted" ||
                            status === "streaming" ||
                            isProcessingApproval ||
                            hasUnresolvedResponse
                          }
                          className="text-left border rounded-xl px-4 py-3.5 text-sm h-auto justify-start"
                        >
                          {suggestion.title}
                        </Button>
                      ))}
                    </div>
                  </>
                )}
                <FilePreviewStrip
                  files={attachment.files}
                  onRemove={attachment.removeFile}
                />
              </AboveMessageBox>
              <div className="flex min-h-0 gap-2 items-end">
                <FileAttachmentButton
                  onClick={attachment.openFilePicker}
                  disabled={
                    status === "submitted" ||
                    status === "streaming" ||
                    isProcessingApproval ||
                    hasUnresolvedResponse
                  }
                />
                <MessageBox
                  ref={textareaRef}
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey) {
                      e.preventDefault();
                      handleSubmit();
                    }
                  }}
                  onPaste={attachment.handlePaste}
                  placeholder="Ask Sernia AI anything..."
                  disabled={
                    status === "submitted" ||
                    status === "streaming" ||
                    isProcessingApproval ||
                    hasUnresolvedResponse
                  }
                />
                <Button
                  type="button"
                  onClick={() => handleSubmit()}
                  size="icon"
                  aria-label="Send message"
                  title="Send message"
                  disabled={
                    (!input.trim() && !attachment.hasFiles) ||
                    status === "submitted" ||
                    status === "streaming" ||
                    isProcessingApproval ||
                    hasUnresolvedResponse
                  }
                  className="h-9 w-9 shrink-0 rounded-lg"
                >
                  <Send className="w-4 h-4" />
                </Button>
              </div>
            </div>
          ) : (
            <div className="flex flex-col gap-2 w-full">
              <AboveMessageBox className="gap-2">
                {lead ? (
                  <>
                    {leadThreadId && (
                      <p className="text-xs px-1">
                        <Link
                          to={leadThreadPath(leadThreadId)}
                          className="font-medium underline underline-offset-2"
                        >
                          Open lead
                        </Link>
                        <span className="text-muted-foreground">
                          : their emails, showings, booking link and every run of
                          the lead agent.
                        </span>
                      </p>
                    )}
                    {handOffTo && (
                      <p className="text-xs text-muted-foreground px-1">
                        This lead was handed to Sernia AI.{" "}
                        <Link
                          to={`/team/chat?id=${encodeURIComponent(handOffTo)}`}
                          className="underline underline-offset-2"
                        >
                          Open that chat
                        </Link>
                      </p>
                    )}
                    <p className="text-xs text-muted-foreground px-1">
                      A message here opens a new chat where Sernia AI takes this
                      lead on.
                    </p>
                    {handOffError && (
                      <p role="alert" className="text-sm text-destructive px-1">
                        {handOffError}
                      </p>
                    )}
                  </>
                ) : (
                  pendingApproval && !decisionUnderWay && (
                    <p className="text-xs text-amber-700 dark:text-amber-400 px-1">
                      {relayDraftId
                        ? "Sending here declines this draft. Only the team sees your message. Ask for a new draft at any time."
                        : `A message here denies the request${allPendingApprovals.length > 1 ? "s" : ""} above.`}
                    </p>
                  )
                )}
                <FilePreviewStrip
                  files={attachment.files}
                  onRemove={attachment.removeFile}
                />
              </AboveMessageBox>
              <div className="flex min-h-0 gap-2 items-end">
                <FileAttachmentButton
                  onClick={attachment.openFilePicker}
                  disabled={
                    status === "submitted" ||
                    status === "streaming" ||
                    !!pendingApproval ||
                    lead ||
                    isProcessingApproval ||
                    hasUnresolvedResponse
                  }
                />
                <MessageBox
                  ref={textareaRef}
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey) {
                      e.preventDefault();
                      handleSubmit();
                    }
                  }}
                  onPaste={
                    hasUnresolvedResponse ? undefined : attachment.handlePaste
                  }
                  maxLength={canSteer ? 16000 : undefined}
                  placeholder={
                    canSteer
                      ? "Add a follow-up while Sernia AI works…"
                      : lead
                        ? "Tell Sernia AI what to do with this lead…"
                        : decisionUnderWay
                          ? "Sernia AI is working…"
                        : relayDraftId
                          ? "Ask privately or request a new draft…"
                        : pendingApproval
                          ? "Say what to do instead…"
                          : "Ask Sernia AI anything..."
                  }
                  disabled={composerDisabled}
                />
                {pendingRequestMarker || serverRun?.status === "running" ? (
                  <Button
                    type="button"
                    onClick={handleStop}
                    disabled={isCancelling || serverRun?.cancel_requested}
                    aria-label="Cancel response"
                    title="Cancel response"
                    size="icon"
                    variant="outline"
                    className="h-9 w-9 shrink-0 rounded-lg"
                  >
                    <StopCircle className="w-4 h-4" />
                  </Button>
                ) : null}
                {(canSteer ||
                  (!pendingRequestMarker &&
                    serverRun?.status !== "running")) && (
                  <Button
                    type="button"
                    onClick={() => handleSubmit()}
                    size="icon"
                    aria-label={
                      canSteer
                        ? "Send follow-up"
                        : lead
                          ? "Hand to Sernia AI"
                          : "Send message"
                    }
                    title={
                      canSteer
                        ? "Send follow-up"
                        : lead
                          ? "Hand to Sernia AI"
                          : "Send message"
                    }
                    disabled={sendDisabled}
                    className="h-9 w-9 shrink-0 rounded-lg"
                  >
                    {isProcessingApproval ? (
                      <Loader2 className="w-4 h-4 animate-spin" />
                    ) : (
                      <Send className="w-4 h-4" />
                    )}
                  </Button>
                )}
              </div>
            </div>
          )}
        </div>
      )}
    </>
  );
}

// ---------------------------------------------------------------------------
// Chat header: sidebar toggle, team home (phone), notifications
// (only when they need attention), new conversation
// ---------------------------------------------------------------------------

function ChatHeader({
  onNewConversation,
}: {
  onNewConversation: () => void;
}) {
  const { toggleSidebar } = useSidebar();

  return (
    <div className="flex items-center justify-between px-2 sm:px-4 py-2 border-b min-w-0">
      <div className="flex items-center gap-1 min-w-0">
        {/* Mobile sidebar toggle */}
        <Button
          variant="ghost"
          size="icon"
          className="h-8 w-8 shrink-0 md:hidden"
          onClick={toggleSidebar}
          aria-label="Conversations"
        >
          <Menu className="w-4 h-4" />
        </Button>
        <TeamHomeButton />
      </div>
      <div className="flex items-center gap-0.5 shrink-0">
        <NotificationsButton />
        <Button
          variant="ghost"
          size="icon"
          className="h-8 w-8"
          onClick={onNewConversation}
          title="New conversation"
        >
          <Plus className="w-4 h-4" />
        </Button>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Outer page component — manages conversation selection & sidebar layout
// ---------------------------------------------------------------------------

interface LeadLinks {
  lead: boolean;
  /** A lead conversation's thread: its page is linked as "Open lead". */
  leadThreadId: string | null;
  handOffTo: string | null;
  handOffFrom: string | null;
}

const NO_LEAD_LINKS: LeadLinks = {
  lead: false,
  leadThreadId: null,
  handOffTo: null,
  handOffFrom: null,
};

export default function SerniaChatPage() {
  useVisualViewportHeight();
  const { isSignedIn, getToken } = useAuth();
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const location = useLocation();

  const urlConversationId = searchParams.get("id");
  const [conversationId, setConversationId] = useState<string>(
    () => urlConversationId || crypto.randomUUID(),
  );
  // A hand-off started on a lead's page arrives as router state on a new
  // chat (~/sites/team/lib/lead-hand-off.ts). Read once, at the first render.
  const [arrivingHandOff] = useState(() =>
    urlConversationId ? null : handOffFromState(location.state),
  );

  // An editable suggestion only. Unlike a lead hand-off, opening this
  // link never sends a prompt, proposes an edit or publishes anything.
  const [knowledgeDraft] = useState(() => {
    const slug = location.state?.knowledgeSlug;
    if (urlConversationId || arrivingHandOff || typeof slug !== "string" || !slug || slug.length > 300)
      return null;
    return {
      conversationId,
      text: `Propose a draft update to the Knowledge document "${slug}". Here’s what I want to change: `,
    };
  });

  // Loaded messages for the current conversation (null = new conversation)
  const [loadedMessages, setLoadedMessages] = useState<any[] | null>(
    urlConversationId ? null : [],
  );
  const [conversationLoadError, setConversationLoadError] = useState<
    string | null
  >(null);
  const [loadedRun, setLoadedRun] = useState<ChatRunStatus | null>(null);
  const [loadedPending, setLoadedPending] = useState<PendingApproval | null>(
    null,
  );
  const [loadedAllPending, setLoadedAllPending] = useState<PendingApproval[]>(
    [],
  );
  const [loadedDecision, setLoadedDecision] = useState<ChatDecision | null>(null);
  const [conversationModality, setConversationModality] =
    useState<string>("web_chat");
  // Zillow lead conversations and the chats they were handed to name each other.
  const [leadLinks, setLeadLinks] = useState<LeadLinks>(() =>
    arrivingHandOff
      ? { ...NO_LEAD_LINKS, handOffFrom: arrivingHandOff.from }
      : NO_LEAD_LINKS,
  );
  const [firstSend, setFirstSend] = useState<FirstSend | null>(() =>
    arrivingHandOff
      ? {
          conversationId,
          text: arrivingHandOff.text,
          handOffFrom: arrivingHandOff.from,
        }
      : null,
  );
  const intendedConversationIdRef = useRef(conversationId);
  const conversationLoadGenerationRef = useRef(0);
  const conversationLoadAbortRef = useRef<AbortController | null>(null);
  const chatViewMountedRef = useRef(false);
  const handleChatViewMountedChange = useCallback((mounted: boolean) => {
    chatViewMountedRef.current = mounted;
  }, []);

  // Track IDs created locally so the URL-change effect skips the API call
  const newConversationIds = useRef<Set<string>>(new Set());
  // If the initial load has no URL id, it's a new conversation — register it
  if (!urlConversationId) {
    newConversationIds.current.add(conversationId);
  }

  // Load conversation messages from API
  const loadConversation = useCallback(
    async (
      convId: string,
      opts?: {
        updateUrl?: boolean;
        modality?: string;
        silent?: boolean;
        clearPendingMarkerOnSuccess?: boolean;
      },
    ) => {
      if (!isSignedIn) return false;
      intendedConversationIdRef.current = convId;
      const generation = conversationLoadGenerationRef.current + 1;
      conversationLoadGenerationRef.current = generation;
      conversationLoadAbortRef.current?.abort();
      const controller = new AbortController();
      conversationLoadAbortRef.current = controller;
      if (!opts?.silent) {
        setLoadedMessages(null);
        setConversationLoadError(null);
      }

      try {
        const token = await getToken();
        if (generation !== conversationLoadGenerationRef.current) return false;
        const res = await fetch(`${API_BASE}/conversation/${convId}/messages`, {
          headers: { Authorization: `Bearer ${token}` },
          signal: controller.signal,
        });

        if (generation !== conversationLoadGenerationRef.current) return false;
        if (!res.ok) {
          console.error("Failed to load conversation");
          if (!opts?.silent) {
            setConversationLoadError(
              "Couldn't load this conversation. Your saved messages are still available; try again.",
            );
          }
          return false;
        }

        const data = await res.json();
        if (
          controller.signal.aborted ||
          generation !== conversationLoadGenerationRef.current ||
          intendedConversationIdRef.current !== convId
        ) {
          return false;
        }
        const allPending = convertAllPendingFromApi(data.pending);
        setLoadedPending(allPending.length > 0 ? allPending[0] : null);
        setLoadedAllPending(allPending);
        setLoadedDecision(data.decision ?? null);
        setConversationId(convId);
        setLoadedMessages(data.messages || []);
        setLoadedRun(data.run ?? null);
        setLeadLinks({
          lead: data.lead_conversation === true,
          leadThreadId: data.lead_thread_id ?? null,
          handOffTo: data.hand_off_to ?? null,
          handOffFrom: data.hand_off_from ?? null,
        });
        setConversationModality(
          opts?.modality ||
            // ai_sms_from_* = 1:1 AI SMS threads; ai_sms_group_* = group
            // SMS threads. Both are read-only SMS conversations here.
            (convId.startsWith("ai_sms_") ? "sms" : "web_chat"),
        );

        if (opts?.updateUrl !== false) {
          navigate(`/team/chat?id=${convId}`, { replace: true });
        }
        if (opts?.clearPendingMarkerOnSuccess) {
          clearPendingRequestMarkerStorage(convId);
        }
        return true;
      } catch (err) {
        if (
          controller.signal.aborted ||
          generation !== conversationLoadGenerationRef.current
        ) {
          return false;
        }
        console.error("Failed to load conversation:", err);
        if (!opts?.silent) {
          setConversationLoadError(
            "Couldn't load this conversation. Check your connection and try again.",
          );
        }
        return false;
      } finally {
        if (conversationLoadAbortRef.current === controller) {
          conversationLoadAbortRef.current = null;
        }
      }
    },
    [isSignedIn, getToken, navigate],
  );

  useEffect(
    () => () => {
      conversationLoadGenerationRef.current += 1;
      conversationLoadAbortRef.current?.abort();
    },
    [],
  );

  // Load from URL on mount or when URL conversation ID changes
  useEffect(() => {
    if (urlConversationId && isSignedIn) {
      // Skip API call for conversations we just created locally
      if (newConversationIds.current.has(urlConversationId)) {
        newConversationIds.current.delete(urlConversationId);
        return;
      }
      loadConversation(urlConversationId, { updateUrl: false });
    } else if (!urlConversationId && isSignedIn) {
      navigate(`/team/chat?id=${conversationId}`, { replace: true });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isSignedIn, urlConversationId]);

  // NOTE: re-syncing the open conversation on visibility regain lives inside
  // ChatView (which owns the useChat state) — useChat only reads its
  // `messages` option at mount, so updating loadedMessages here wouldn't
  // reach the rendered chat.

  // Listen for service worker completion signals and notification clicks.
  useEffect(() => {
    const handler = (event: MessageEvent) => {
      if (!isSignedIn) return;
      const convId = event.data?.data?.conversation_id;
      if (!convId) return;

      if (event.data?.type === "notification-click") {
        if (
          convId !== intendedConversationIdRef.current ||
          !chatViewMountedRef.current
        ) {
          loadConversation(convId, { updateUrl: true });
        }
      } else if (
        event.data?.type === "response-ready" &&
        convId === intendedConversationIdRef.current &&
        !chatViewMountedRef.current
      ) {
        // Refresh the snapshot if the conversation is still loading.
        loadConversation(convId, {
          updateUrl: false,
          silent: true,
          clearPendingMarkerOnSuccess: true,
        });
      }
    };
    navigator.serviceWorker?.addEventListener("message", handler);
    return () =>
      navigator.serviceWorker?.removeEventListener("message", handler);
  }, [isSignedIn, loadConversation]);

  const startNewConversation = useCallback(
    (opts?: { handOff?: { from: string; text: string } }) => {
      const newId = crypto.randomUUID();
      conversationLoadGenerationRef.current += 1;
      conversationLoadAbortRef.current?.abort();
      intendedConversationIdRef.current = newId;
      newConversationIds.current.add(newId);
      setConversationId(newId);
      setLoadedMessages([]);
      setLoadedRun(null);
      setConversationLoadError(null);
      setLoadedPending(null);
      setLoadedAllPending([]);
      setLoadedDecision(null);
      setConversationModality("web_chat");
      setLeadLinks({
        ...NO_LEAD_LINKS,
        handOffFrom: opts?.handOff?.from ?? null,
      });
      setFirstSend(
        opts?.handOff
          ? {
              conversationId: newId,
              text: opts.handOff.text,
              handOffFrom: opts.handOff.from,
            }
          : null,
      );
      // A hand-off keeps the lead conversation one step back in history.
      navigate(`/team/chat?id=${newId}`, { replace: !opts?.handOff });
    },
    [navigate],
  );

  // A message typed in a lead conversation: fetch the lead context the API
  // writes, then open a new chat whose first message is the person's words
  // followed by that context. Nothing has changed if the fetch fails.
  const handOffLead = useCallback(
    async (words: string) => {
      const leadConversationId = conversationId;
      const token = await getToken();
      const res = await fetch(
        `${API_BASE}/conversation/${encodeURIComponent(leadConversationId)}/hand-off`,
        { headers: { Authorization: `Bearer ${token}` } },
      );
      if (!res.ok) {
        const error = await res.json().catch(() => ({}));
        throw new Error(
          typeof error.detail === "string"
            ? error.detail
            : "Couldn't hand this lead to Sernia AI. Try again.",
        );
      }
      const { block } = await res.json();
      startNewConversation({
        handOff: { from: leadConversationId, text: withHandOff(block, words) },
      });
    },
    [conversationId, getToken, startNewConversation],
  );

  const handleSelectConversation = useCallback(
    (convId: string, modality?: string) => {
      if (convId === conversationId) return;
      navigate(`/team/chat?id=${convId}`);
    },
    [conversationId, navigate],
  );

  const handleDeleteConversation = useCallback(
    (convId: string) => {
      if (convId === conversationId) {
        startNewConversation();
      }
    },
    [conversationId, startNewConversation],
  );

  // Loading state (waiting for messages to load from API)
  const isLoading = loadedMessages === null;

  return (
    <SidebarProvider>
      <ConversationSidebar
        activeConversationId={conversationId}
        onSelectConversation={handleSelectConversation}
        onNewConversation={() => startNewConversation()}
        onDeleteConversation={handleDeleteConversation}
      />
      <SidebarInset className="min-w-0 overflow-x-hidden">
        {isLoading ? (
          <div className="flex flex-col items-center justify-center gap-4 h-chat-viewport chat-shell">
            {conversationLoadError ? (
              <>
                <p role="alert" className="text-muted-foreground">
                  {conversationLoadError}
                </p>
                <Button
                  onClick={() =>
                    loadConversation(intendedConversationIdRef.current, {
                      updateUrl: false,
                    })
                  }
                >
                  Try again
                </Button>
              </>
            ) : (
              <>
                <Loader2 className="w-8 h-8 animate-spin text-muted-foreground" />
                <p className="text-muted-foreground">
                  Loading conversation...
                </p>
              </>
            )}
          </div>
        ) : (
          <div className="flex flex-col min-w-0 bg-background h-chat-viewport chat-shell">
            <ChatHeader onNewConversation={() => startNewConversation()} />
            <TeamDeviceBanner />
            <div className="flex-1 flex flex-col min-h-0">
              <ChatView
                key={conversationId}
                conversationId={conversationId}
                initialMessages={loadedMessages}
                initialDraft={
                  knowledgeDraft?.conversationId === conversationId
                    ? knowledgeDraft.text
                    : undefined
                }
                initialRun={loadedRun}
                initialPending={loadedPending}
                initialAllPending={loadedAllPending}
                initialDecision={loadedDecision}
                getToken={getToken}
                readOnly={conversationModality === "sms"}
                onMountedChange={handleChatViewMountedChange}
                lead={leadLinks.lead}
                leadThreadId={leadLinks.leadThreadId}
                handOffTo={leadLinks.handOffTo}
                handOffFrom={leadLinks.handOffFrom}
                onHandOff={handOffLead}
                firstSend={
                  firstSend?.conversationId === conversationId
                    ? firstSend
                    : null
                }
                onFirstSendTaken={() => setFirstSend(null)}
              />
            </div>
          </div>
        )}
      </SidebarInset>
    </SidebarProvider>
  );
}
