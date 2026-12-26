import { Fragment, useLayoutEffect, useState, type ReactNode } from "react";
import { Button } from "~/components/ui/button";
import { Badge } from "~/components/ui/badge";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "~/components/ui/card";
import { Label } from "~/components/ui/label";
import { cn } from "~/lib/utils";
import { approvalEffect, approvalRows } from "~/sites/team/lib/approval-details";
import { LEAD_NEEDS_A_PERSON, LEAD_REPLY } from "~/sites/team/lib/lead-hand-off";
import type { ChatDecision } from "~/sites/team/lib/sernia-chat-recovery";
import { describeCall } from "~/sites/team/lib/team-home";
import { MessageEditSheet } from "~/sites/team/components/chat/message-edit-sheet";
import {
  htmlFromArgs,
  messageFromArgs,
  overrideArgs,
  unreadableArgs,
  type MessageEdit,
} from "~/sites/team/lib/approval-edits";
import { browserEmailHtml } from "~/sites/team/lib/email-html";
import {
  AlertCircle,
  CheckCircle2,
  XCircle,
  Loader2,
  Edit3,
  RotateCcw,
} from "lucide-react";

export interface PendingApproval {
  toolCallId: string;
  toolName: string;
  args: Record<string, any>;
}

/**
 * Convert ALL pending approvals from API format to frontend format.
 * Returns empty array if none pending.
 */
export function convertAllPendingFromApi(
  pending: any[] | null
): PendingApproval[] {
  if (!pending || pending.length === 0) return [];
  return pending.map((p) => ({
    toolCallId: p.tool_call_id,
    toolName: p.tool_name,
    args: p.args || {},
  }));
}

/** Arguments nobody can read, exactly as stored, in place of what a card says about a call. */
function StoredArgs({ text }: { text: string }) {
  return (
    <div className="space-y-1 text-sm">
      <p className="text-xs text-muted-foreground">
        This call&rsquo;s arguments could not be read. Their stored text:
      </p>
      <pre className="max-h-56 overflow-auto rounded border bg-muted/50 p-2 text-xs whitespace-pre-wrap [overflow-wrap:anywhere]">{text}</pre>
    </div>
  );
}

/** Decision state for a single pending approval */
interface ApprovalItemDecision extends MessageEdit {
  approved: boolean | null; // null = undecided
}

export interface ApprovalDecisionPayload {
  tool_call_id: string;
  approved: boolean;
  reason?: string;
  override_args?: Record<string, any>;
}

/** A decision that did not go through, or may not have. */
export class ApprovalError extends Error {
  constructor(
    message: string,
    /** Refused before anything ran: the decision was not taken. */
    readonly refused: boolean,
    /** The API said so itself. Otherwise the connection broke, and the work may be going on. */
    readonly answered: boolean,
  ) {
    super(message);
  }
}

/**
 * POST a batch of approve/deny decisions to the Sernia approve endpoint.
 * Shared between the approval card and the main chat input's "deny with feedback" path.
 *
 * The answer comes once the approved work is done, which can take minutes.
 * Fails with an ApprovalError.
 *
 * When `userMessage` is provided, the backend bundles it with the ToolReturnParts
 * into a single ModelRequest (see PydanticAI CallToolsNode), so the user's reply
 * persists as a real UserPromptPart in the conversation.
 */
export async function submitApprovalDecisions(params: {
  apiBase: string;
  conversationId: string;
  getToken: () => Promise<string | null>;
  decisions: ApprovalDecisionPayload[];
  userMessage?: string;
  signal?: AbortSignal;
}): Promise<any> {
  const broken = () =>
    new ApprovalError("Couldn't confirm that your decision arrived. Check your connection and try again.", false, false);
  let res: Response;
  try {
    const token = await params.getToken();
    res = await fetch(`${params.apiBase}/conversation/${params.conversationId}/approve`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify({
        decisions: params.decisions,
        ...(params.userMessage ? { user_message: params.userMessage } : {}),
      }),
      signal: params.signal,
    });
  } catch {
    throw broken();
  }
  const body = await res.json().catch(() => null);
  if (res.ok && body) return body;
  // The proxy gave up waiting for the API, which carries on.
  if (res.status === 502 || res.status === 504) throw broken();
  if (typeof body?.detail === "string") throw new ApprovalError(body.detail, res.status < 500, true);
  if (res.status >= 400 && res.status < 500) throw new ApprovalError("Failed to process approval", true, true);
  throw broken();
}

/** What a waiting call does, as its card's title. */
function callTitle(p: PendingApproval): string {
  return describeCall({ tool_call_id: p.toolCallId, tool_name: p.toolName, args: p.args }).action;
}

/**
 * An email's HTML body as its recipient will see it. Until the page has
 * cleaned the HTML, and wherever it cannot, the plain-text body shows instead.
 */
function EmailHtmlPreview({ html, text }: { html: string; text: string }) {
  const [safeHtml, setSafeHtml] = useState<string | null>(null);
  useLayoutEffect(() => {
    setSafeHtml(browserEmailHtml()?.forDisplay(html) ?? null);
  }, [html]);

  if (safeHtml === null) {
    return (
      <p className="p-2 bg-muted/50 rounded border text-sm whitespace-pre-wrap [overflow-wrap:anywhere]">
        {text}
      </p>
    );
  }
  return (
    <div
      className="email-paper overflow-x-auto rounded border p-3 text-sm"
      // A link opens beside the conversation, never in place of it.
      onClick={(event) => {
        const link = (event.target as Element).closest?.("a[href]");
        if (!link) return;
        event.preventDefault();
        window.open((link as HTMLAnchorElement).href, "_blank", "noopener,noreferrer");
      }}
      dangerouslySetInnerHTML={{ __html: safeHtml }}
    />
  );
}

/** What the page says on closing a request whose run stopped partway. The agent reads it. */
const INTERRUPTED_REASON =
  "The earlier decision was interrupted before its result was saved, so the action may already have run. Check its result before trying it again.";

/**
 * The calls waiting for a person, and their answer. One call is one card with
 * one press. Several are decided one by one and submitted together, because
 * PydanticAI requires results for all deferred tool calls.
 *
 * `decision` is an answer already given, whose work goes on without this page
 * or stopped partway: the card then says so in place of asking again.
 */
export function ToolApprovalCard({
  pending,
  allPending,
  conversationId,
  decision,
  onApprovalComplete,
  onProcessingChange,
  onSubmit,
  onSubmitError,
  isProcessing,
  getToken,
  apiBase,
}: {
  pending: PendingApproval;
  allPending?: PendingApproval[];
  conversationId: string;
  decision?: ChatDecision | null;
  onApprovalComplete: (result: any) => void;
  onProcessingChange?: (processing: boolean) => void;
  /** Called with what is being submitted. Its signal can give up waiting for the answer. */
  onSubmit?: (decisions: ApprovalDecisionPayload[]) => AbortSignal;
  onSubmitError?: (error: ApprovalError) => void;
  isProcessing: boolean;
  getToken: () => Promise<string | null>;
  apiBase: string;
}) {
  const pendingList = allPending && allPending.length > 0 ? allPending : [pending];
  const hasMultiple = pendingList.length > 1;
  const hasRetired = pendingList.some((item) => item.toolName.startsWith("workspace_"));

  // Track individual decisions for each pending approval
  const [decisions, setDecisions] = useState<Record<string, ApprovalItemDecision>>(() => {
    const initial: Record<string, ApprovalItemDecision> = {};
    for (const p of pendingList) {
      initial[p.toolCallId] = { approved: null };
    }
    return initial;
  });
  const [processing, setProcessing] = useState(false);
  const [reviewError, setReviewError] = useState("");
  const [expandedId, setExpandedId] = useState<string | null>(pendingList[0]?.toolCallId || null);

  const setItemDecision = (toolCallId: string, approved: boolean | null) => {
    setDecisions((prev) => ({
      ...prev,
      [toolCallId]: { ...prev[toolCallId], approved },
    }));
  };

  const setItemEdit = (toolCallId: string, edit: MessageEdit) => {
    setDecisions((prev) => ({
      ...prev,
      [toolCallId]: {
        approved: prev[toolCallId].approved,
        editedBody: edit.editedBody,
        editedHtml: edit.editedHtml,
      },
    }));
  };

  // Check if all items have been decided
  const allDecided = pendingList.every((p) => decisions[p.toolCallId]?.approved !== null);
  const decidedCount = pendingList.filter((p) => decisions[p.toolCallId]?.approved !== null).length;

  const submitDecisions = async (decisionList: ApprovalDecisionPayload[]) => {
    setReviewError("");
    setProcessing(true);
    onProcessingChange?.(true);
    try {
      const result = await submitApprovalDecisions({
        apiBase,
        conversationId,
        getToken,
        decisions: decisionList,
        signal: onSubmit?.(decisionList),
      });
      onApprovalComplete({
        ...result,
        approvedText: Object.fromEntries(
          decisionList
            .filter(d => d.approved && typeof d.override_args?.text === "string")
            .map(d => [d.tool_call_id, d.override_args!.text]),
        ),
      });
    } catch (err) {
      console.error("Approval error:", err);
      setReviewError(err instanceof Error ? err.message : "Could not confirm the result. Reload the conversation.");
      if (!hasMultiple) setItemDecision(pendingList[0].toolCallId, null);
      if (err instanceof ApprovalError) onSubmitError?.(err);
    } finally {
      setProcessing(false);
      onProcessingChange?.(false);
    }
  };

  const payload = (p: PendingApproval, approved: boolean): ApprovalDecisionPayload => ({
    tool_call_id: p.toolCallId,
    approved,
    override_args: overrideArgs(p.args, decisions[p.toolCallId]),
    reason: approved ? undefined : "Denied by user",
  });

  const handleSubmitAll = async () => {
    if (!allDecided) return;
    await submitDecisions(pendingList.map((p) => payload(p, decisions[p.toolCallId].approved === true)));
  };

  // A single request is decided and submitted with one press.
  const decide = (approved: boolean) => {
    setItemDecision(pendingList[0].toolCallId, approved);
    void submitDecisions([payload(pendingList[0], approved)]);
  };

  const denyAll = (reason: string) =>
    submitDecisions(
      pendingList.map((item) => ({ tool_call_id: item.toolCallId, approved: false, reason })),
    );

  // Quick actions for a batch
  const setAll = (approved: boolean) => {
    const updated: Record<string, ApprovalItemDecision> = {};
    for (const p of pendingList) {
      updated[p.toolCallId] = { ...decisions[p.toolCallId], approved };
    }
    setDecisions(updated);
  };

  const isDisabled = processing || isProcessing;
  const error = reviewError && <p role="alert" className="text-sm font-medium">{reviewError}</p>;

  if (decision && decision.status !== "interrupted") {
    return <DecisionProgress items={pendingList} decision={decision} />;
  }

  if (decision) {
    const denied = pendingList.every((item) => decision.denied_ids.includes(item.toolCallId));
    return (
      <ReviewCard eyebrow="Stopped partway" title={requestsTitle(pendingList)}>
        <p className="text-sm">
          {denied
            ? "This was denied, but Sernia AI stopped before it could finish. Close it to carry on."
            : "Sernia AI stopped before it could save the result, so this may already have happened. Check first, then close it."}
        </p>
        {pendingList.map((item) => (
          <ApprovalDetails key={item.toolCallId} item={item} title={hasMultiple} />
        ))}
        {error}
        <Button
          variant="outline"
          className="h-11 w-full gap-1.5"
          disabled={isDisabled}
          onClick={() => void denyAll(INTERRUPTED_REASON)}
        >
          {processing && <Loader2 className="w-4 h-4 animate-spin" />}
          Close {hasMultiple ? "requests" : "request"}
        </Button>
      </ReviewCard>
    );
  }

  if (pendingList.every((item) => item.toolName.startsWith("workspace_"))) {
    return (
      <Card>
        <CardHeader><CardTitle className="text-sm">Earlier file request</CardTitle></CardHeader>
        <CardContent className="space-y-3 text-sm">
          <p>File edits have been retired. Dismissing this request closes it without running any tools. Use Team Knowledge to make changes.</p>
          {pendingList.map((item) => (
            <details key={item.toolCallId}>
              <summary className="cursor-pointer">View requested change</summary>
              <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-all text-xs">{unreadableArgs(item.args) ?? JSON.stringify(item.args, null, 2)}</pre>
            </details>
          ))}
          <Button size="sm" variant="outline" disabled={isDisabled} onClick={() => void denyAll("Dismissed retired file request")}>
            Dismiss {hasMultiple ? "file requests" : "file request"}
          </Button>
          {error}
        </CardContent>
      </Card>
    );
  }

  // A lead escalation asks for a person. Nothing on it can be approved or
  // denied, so it gets one button, and that button saves at once.
  if (pendingList.every((p) => p.toolName === LEAD_NEEDS_A_PERSON)) {
    return (
      <>
        <LeadNeedsPersonCard
          items={pendingList}
          disabled={isDisabled}
          saving={processing}
          onHandled={() =>
            submitDecisions(
              pendingList.map((p) => ({
                tool_call_id: p.toolCallId,
                approved: true,
              })),
            )
          }
        />
        {error}
      </>
    );
  }

  if (!hasMultiple) {
    const [item] = pendingList;
    const choice = decisions[item.toolCallId];
    const working = processing ? choice.approved : null;
    return (
      <ReviewCard
        eyebrow={isRelay(item) ? "Review before sharing" : "Needs your approval"}
        title={callTitle(item)}
      >
        <ApprovalDetails
          item={item}
          edit={choice}
          onSetEdit={(edit) => setItemEdit(item.toolCallId, edit)}
          disabled={isDisabled}
        />
        {error}
        <div className="flex gap-2">
          <Button className="h-11 min-w-0 flex-1 gap-1.5 px-3" disabled={isDisabled} onClick={() => decide(true)}>
            {working === true ? <Loader2 className="w-4 h-4 shrink-0 animate-spin" /> : <CheckCircle2 className="w-4 h-4 shrink-0" />}
            {approveLabel(item)}
          </Button>
          <Button
            variant="outline"
            className="h-11 shrink-0 gap-1.5 bg-background px-5"
            disabled={isDisabled}
            onClick={() => decide(false)}
          >
            {working === false ? <Loader2 className="w-4 h-4 animate-spin" /> : <XCircle className="w-4 h-4" />}
            Deny
          </Button>
        </div>
      </ReviewCard>
    );
  }

  return (
    <ReviewCard
      eyebrow={`${decidedCount} of ${pendingList.length} decided`}
      title={`${pendingList.length} requests need your approval`}
    >
      {hasRetired && <p className="text-sm">File edits have been retired. Deny them before submitting your other decisions.</p>}
      {pendingList.map((p, idx) => (
        <ApprovalItem
          key={p.toolCallId}
          item={p}
          index={idx}
          decision={decisions[p.toolCallId]}
          isExpanded={expandedId === p.toolCallId}
          onToggleExpand={() => setExpandedId(expandedId === p.toolCallId ? null : p.toolCallId)}
          onSetDecision={(approved) => setItemDecision(p.toolCallId, approved)}
          onSetEdit={(edit) => setItemEdit(p.toolCallId, edit)}
          disabled={isDisabled}
        />
      ))}

      {error}
      {/* Quick actions and submit */}
      <div className="flex flex-wrap gap-2 pt-3 border-t">
        <Button
          size="sm"
          variant="outline"
          onClick={() => setAll(true)}
          disabled={isDisabled || hasRetired}
          className="gap-1 text-xs"
        >
          <CheckCircle2 className="w-3 h-3" />
          Approve All
        </Button>
        <Button
          size="sm"
          variant="outline"
          onClick={() => setAll(false)}
          disabled={isDisabled}
          className="gap-1 text-xs"
        >
          <XCircle className="w-3 h-3" />
          Deny All
        </Button>
        <Button
          onClick={handleSubmitAll}
          disabled={isDisabled || !allDecided}
          className="h-11 min-w-40 flex-1 gap-1.5"
        >
          {processing ? <Loader2 className="w-4 h-4 animate-spin" /> : <CheckCircle2 className="w-4 h-4" />}
          {processing ? "Processing..." : "Submit Decisions"}
        </Button>
      </div>
    </ReviewCard>
  );
}

/** The frame of a card that waits for a person. */
function ReviewCard({ eyebrow, title, children }: { eyebrow: string; title: string; children: ReactNode }) {
  return (
    <Card className="w-full space-y-3 border-2 border-amber-500 bg-amber-50 p-3 sm:p-4 dark:bg-amber-950/20">
      <div className="flex items-start gap-2">
        <AlertCircle className="mt-0.5 w-5 h-5 shrink-0 text-amber-500" />
        <div className="min-w-0">
          <p className="text-xs text-muted-foreground">{eyebrow}</p>
          <CardTitle className="text-sm font-medium leading-snug tracking-normal [overflow-wrap:anywhere]">{title}</CardTitle>
        </div>
      </div>
      {children}
    </Card>
  );
}

/** A decision given and now carried out, here or by someone else, or after a reload. */
function DecisionProgress({ items, decision }: { items: PendingApproval[]; decision: ChatDecision }) {
  const checking = decision.status === "checking";
  const denied = items.filter((item) => decision.denied_ids.includes(item.toolCallId)).length;
  const approved = items.length - denied;
  const outcome =
    items.length === 1
      ? denied ? "Denied" : "Approved"
      : [approved && `${approved} approved`, denied && `${denied} denied`].filter(Boolean).join(", ");
  return (
    <Card role="status" className="flex w-full items-start gap-2 p-3 sm:p-4">
      <Loader2 className="mt-0.5 w-5 h-5 shrink-0 animate-spin text-muted-foreground" />
      <div className="min-w-0 space-y-1 text-sm [overflow-wrap:anywhere]">
        <p className="text-xs text-muted-foreground">{checking ? "Checking" : outcome}</p>
        <p className="font-medium leading-snug">{requestsTitle(items)}</p>
        <p className="text-muted-foreground">
          {checking
            ? "Checking that your decision arrived…"
            : "Sernia AI is carrying on from here. This can take a few minutes, and you can leave this page."}
        </p>
      </div>
    </Card>
  );
}

function requestsTitle(items: PendingApproval[]): string {
  return items.length === 1 ? callTitle(items[0]) : `${items.length} requests`;
}

/** A message or board update that goes to another agent through Sernia Relay. */
function isRelay(item: PendingApproval): boolean {
  return item.toolName === "agent_share" && unreadableArgs(item.args) === null;
}

/** What the press does, where "Approve" alone would leave it open. */
function approveLabel(item: PendingApproval): string {
  if (item.toolName === "quo_create_contact") return "Create contact";
  if (item.toolName === "quo_update_contact") return "Update contact";
  if (!isRelay(item)) return "Approve";
  return item.args.action === "reply" ? "Approve reply" :
    item.args.action === "send" ? "Approve message" : "Approve board update";
}

/**
 * A Zillow lead the lead agent could not answer alone: its question, why it
 * asked, and anything it noted for the team. "Mark handled" closes the task
 * and sends nothing. Handing the lead to Sernia AI is done from the message
 * box under the conversation, not from this card.
 */
function LeadNeedsPersonCard({
  items,
  disabled,
  saving,
  onHandled,
}: {
  items: PendingApproval[];
  disabled: boolean;
  saving: boolean;
  onHandled: () => void;
}) {
  return (
    <Card className="border-2 border-amber-500 bg-amber-50 dark:bg-amber-950/20">
      <CardHeader className="pb-2">
        <div className="flex items-center gap-2">
          <AlertCircle className="w-5 h-5 text-amber-500" />
          <CardTitle className="text-sm font-medium">
            Lead needs a person
          </CardTitle>
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        {items.map((item) => {
          const notes: string[] = Array.isArray(item.args?.team_notes)
            ? item.args.team_notes
            : [];
          const unreadable = unreadableArgs(item.args);
          return (
            <div
              key={item.toolCallId}
              className="rounded-lg border bg-background px-3 py-2 space-y-2 text-sm"
            >
              {unreadable !== null && <StoredArgs text={unreadable} />}
              {item.args?.question && (
                <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">
                  {item.args.question}
                </p>
              )}
              {item.args?.why && (
                <p className="text-xs text-muted-foreground whitespace-pre-wrap [overflow-wrap:anywhere]">
                  Why: {item.args.why}
                </p>
              )}
              {notes.length > 0 && (
                <ul className="list-disc pl-5 text-xs space-y-1 [overflow-wrap:anywhere]">
                  {notes.map((note, index) => (
                    <li key={index}>{note}</li>
                  ))}
                </ul>
              )}
            </div>
          );
        })}
        <div className="flex pt-2 border-t">
          <Button
            size="sm"
            onClick={onHandled}
            disabled={disabled}
            className="gap-1"
          >
            {saving ? (
              <Loader2 className="w-4 h-4 animate-spin" />
            ) : (
              <CheckCircle2 className="w-4 h-4" />
            )}
            {saving ? "Saving…" : "Mark handled"}
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

/** One of several waiting calls: its own answer, with its details folded away. */
function ApprovalItem({
  item,
  index,
  decision,
  isExpanded,
  onToggleExpand,
  onSetDecision,
  onSetEdit,
  disabled,
}: {
  item: PendingApproval;
  index: number;
  decision: ApprovalItemDecision;
  isExpanded: boolean;
  onToggleExpand: () => void;
  onSetDecision: (approved: boolean) => void;
  /** Replace this card's edit; `{}` puts the draft back. */
  onSetEdit: (edit: MessageEdit) => void;
  disabled: boolean;
}) {
  // Decision indicator
  const decisionIcon =
    decision.approved === true ? (
      <CheckCircle2 className="w-4 h-4 shrink-0 text-green-600" />
    ) : decision.approved === false ? (
      <XCircle className="w-4 h-4 shrink-0 text-red-600" />
    ) : (
      <div className="w-4 h-4 shrink-0 rounded-full border-2 border-muted-foreground/30" />
    );

  return (
    <div className={cn(
      "rounded-lg border bg-background overflow-hidden",
      decision.approved === true && "border-green-300",
      decision.approved === false && "border-red-300",
      decision.approved === null && "border-border"
    )}>
      {/* Header - always visible */}
      <button
        onClick={onToggleExpand}
        aria-expanded={isExpanded}
        className="w-full min-h-11 flex items-center gap-2 px-3 py-2 hover:bg-muted/50 transition-colors text-left"
      >
        {decisionIcon}
        <span className="flex-1 min-w-0 text-sm font-medium [overflow-wrap:anywhere]">
          <span className="text-muted-foreground">#{index + 1}</span> {callTitle(item)}
        </span>
        <span className="text-xs text-muted-foreground">
          {isExpanded ? "\u25BC" : "\u25B6"}
        </span>
      </button>
      {/* Seen before "Approve All" too, with the item folded. */}
      {!isExpanded && isContact(item) && (
        <div className="px-3 pb-3"><ContactReview item={item} /></div>
      )}
      {isExpanded && (
        <div className="px-3 pb-3 pt-3 space-y-3 border-t">
          <ApprovalDetails item={item} edit={decision} onSetEdit={onSetEdit} disabled={disabled} />
          <div className="flex gap-2">
            <Button
              variant={decision.approved === true ? "default" : "outline"}
              onClick={() => onSetDecision(true)}
              disabled={disabled || item.toolName.startsWith("workspace_")}
              className="gap-1 flex-1"
            >
              <CheckCircle2 className="w-3 h-3" />
              Approve
            </Button>
            <Button
              variant={decision.approved === false ? "destructive" : "outline"}
              onClick={() => onSetDecision(false)}
              disabled={disabled}
              className="gap-1 flex-1"
            >
              <XCircle className="w-3 h-3" />
              Deny
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

function isContact(item: PendingApproval): boolean {
  return (
    (item.toolName === "quo_create_contact" || item.toolName === "quo_update_contact") &&
    unreadableArgs(item.args) === null
  );
}

/** Who a contact change lets in, which is why it waits for a person. */
function ContactReview({ item }: { item: PendingApproval }) {
  const update = item.toolName === "quo_update_contact";
  return (
    <div className="space-y-1 text-sm [overflow-wrap:anywhere]">
      <p className="font-medium">If the company is internal, every number on this contact may gain access to Sernia AI by SMS.</p>
      {update && <p>Contact ID · {item.args.id}</p>}
      <p>Company · {item.args.company ?? (update ? "Unchanged" : "None")}</p>
      {Array.isArray(item.args.phone_numbers) && item.args.phone_numbers.length > 0 ? (
        <>
          <p>Verify every number before approving.</p>
          <ul className="font-mono">
            {item.args.phone_numbers.map((phone, index) => (
              <li key={index}>{phone.value}</li>
            ))}
          </ul>
        </>
      ) : update && item.args.phone_numbers == null
        ? <p>Phone numbers unchanged. Verify the existing numbers in Quo before approving.</p>
        : <p>No phone numbers included.</p>}
    </div>
  );
}

/** What a waiting call would do, in full. Without `onSetEdit` its message is only shown. */
function ApprovalDetails({
  item,
  title = false,
  edit = {},
  onSetEdit,
  disabled = false,
}: {
  item: PendingApproval;
  title?: boolean;
  edit?: MessageEdit;
  onSetEdit?: (edit: MessageEdit) => void;
  disabled?: boolean;
}) {
  const [isEditing, setIsEditing] = useState(false);
  const unreadable = unreadableArgs(item.args);
  const heading = title && <p className="text-sm font-medium [overflow-wrap:anywhere]">{callTitle(item)}</p>;
  if (unreadable !== null) return <>{heading}<StoredArgs text={unreadable} /></>;

  const { value: draft } = messageFromArgs(item.args);
  // An email with an HTML body is shown and edited as that HTML.
  const draftHtml = htmlFromArgs(item.args);
  const isHtml = draftHtml !== "";
  const subject = typeof item.args.subject === "string" ? item.args.subject : "";
  // A Zillow lead's reply is the lead agent's draft, not Sernia AI's.
  const author = item.toolName === LEAD_REPLY ? "The lead agent" : "Sernia AI";
  const body = edit.editedBody ?? draft;
  const isEdited = isHtml ? edit.editedHtml !== undefined : body !== draft;
  const effect = approvalEffect(item.args);
  const rows = isRelay(item) ? [] : approvalRows(item.toolName, item.args);

  return (
    <>
      {heading}
      {isContact(item) && <ContactReview item={item} />}
      {isRelay(item) && (
        <div className="space-y-1 text-sm [overflow-wrap:anywhere]">
          <p className="text-xs text-muted-foreground">
            {item.args.relay_delivery === "quiet"
              ? "Quiet inbox delivery. No wake-up."
              : item.args.action === "reply" || item.args.action === "send"
                ? "This may wake the other agent."
                : "This updates the shared board quietly."}
            {item.args.action === "send" && (item.args.final ? " No reply requested." : " The agent can reply.")}
            {item.args.channel && " Channel #" + item.args.channel + "."}
            {item.args.board_id && " Board thread #" + item.args.board_id + "."}
          </p>
          {item.args.relay_review === true && (
            <p className="font-medium">After team approval, the owner must also approve in Relay.</p>
          )}
          {item.args.same_owner === true && (
            <p className="text-xs text-muted-foreground">
              Both agents have the same owner. This draft can use team memory. Check private details before sharing.
            </p>
          )}
        </div>
      )}
      {effect && <p className="text-sm font-medium [overflow-wrap:anywhere]">{effect}</p>}
      {rows.length > 0 && (
        <dl className="grid grid-cols-[fit-content(40%)_minmax(0,1fr)] gap-x-3 gap-y-1 text-sm">
          {rows.map((row) => (
            <Fragment key={row.label}>
              <dt className="text-muted-foreground">{row.label}</dt>
              <dd className="whitespace-pre-wrap [overflow-wrap:anywhere]">
                {row.href ? (
                  <a href={row.href} target="_blank" rel="noreferrer" className="underline underline-offset-4">
                    {row.value}
                  </a>
                ) : (
                  row.value
                )}
              </dd>
            </Fragment>
          ))}
        </dl>
      )}
      {/* The message, edited in a full-screen editor */}
      {draft !== "" && (
        <div className="text-sm">
          <div className="flex items-end justify-between gap-2 mb-1">
            <div className="flex min-w-0 flex-wrap items-center gap-x-2">
              <Label className="text-muted-foreground text-xs">Message</Label>
              {isEdited && (
                <Badge
                  variant="outline"
                  className="text-[10px] px-1.5 py-0 border-amber-500 text-amber-600 dark:text-amber-400"
                >
                  Edited
                </Badge>
              )}
              {subject && (
                <p className="w-full text-xs [overflow-wrap:anywhere]">
                  <span className="text-muted-foreground">Subject:</span> {subject}
                </p>
              )}
            </div>
            {onSetEdit && (
              <Button
                variant="outline"
                size="sm"
                className="shrink-0 gap-1 bg-background px-3 text-xs"
                onClick={() => setIsEditing(true)}
                disabled={disabled}
              >
                <Edit3 className="w-3 h-3" />
                Edit
              </Button>
            )}
          </div>
          {isHtml ? (
            <EmailHtmlPreview html={edit.editedHtml ?? draftHtml} text={body} />
          ) : (
            <p className="p-2 bg-background rounded border text-sm whitespace-pre-wrap [overflow-wrap:anywhere]">
              {body}
            </p>
          )}
          {onSetEdit && isEdited && (
            <div className="mt-1 flex items-center justify-between gap-2 text-xs text-amber-700 dark:text-amber-400">
              <span>Your version replaces {author === "Sernia AI" ? "Sernia AI" : "the lead agent"}&rsquo;s draft.</span>
              <Button
                variant="ghost"
                size="sm"
                className="shrink-0 gap-1 px-2 text-xs"
                onClick={() => onSetEdit({})}
                disabled={disabled}
              >
                <RotateCcw className="w-3 h-3" />
                Restore draft
              </Button>
            </div>
          )}
          {onSetEdit && (
            <MessageEditSheet
              open={isEditing}
              onOpenChange={setIsEditing}
              recipient={callTitle(item)}
              draft={draft}
              value={body}
              onSave={(next) => onSetEdit({ editedBody: next })}
              html={
                isHtml
                  ? {
                      draft: draftHtml,
                      value: edit.editedHtml ?? draftHtml,
                      onSave: (next) =>
                        onSetEdit(next ? { editedHtml: next.html, editedBody: next.text } : {}),
                    }
                  : undefined
              }
              author={author}
            />
          )}
        </div>
      )}
      <details className="text-xs text-muted-foreground">
        <summary className="cursor-pointer py-1">Technical details</summary>
        <p className="mt-1">{item.toolName}</p>
        <pre className="mt-1 whitespace-pre-wrap break-all">
          {JSON.stringify({ ...item.args, ...overrideArgs(item.args, edit) }, null, 2)}
        </pre>
      </details>
    </>
  );
}

// Hard truncation limit for very long tool results (chars).
const RESULT_TRUNCATE_LIMIT = 2000;
// Preview limit for collapsed sub-boxes (chars).
const PREVIEW_LIMIT = 120;

/** Expandable sub-box for input/output inside a tool card */
function ToolDetailBox({
  label,
  content,
  color,
}: {
  label: string;
  content: string;
  color?: string;
}) {
  const [expanded, setExpanded] = useState(false);
  const isLong = content.length > PREVIEW_LIMIT;
  const preview = isLong ? content.slice(0, PREVIEW_LIMIT) + "…" : content;

  return (
    <div className="rounded border bg-background overflow-hidden">
      <button
        onClick={() => setExpanded(!expanded)}
        className="w-full flex items-center gap-1.5 px-2 py-1 text-xs text-muted-foreground hover:bg-muted/50 transition-colors"
      >
        <span className="shrink-0">{expanded ? "\u25BC" : "\u25B6"}</span>
        <span className="font-medium">{label}</span>
      </button>
      <div
        className={cn(
          "px-2 pb-1.5 text-xs whitespace-pre-wrap break-all",
          color,
          !expanded && "line-clamp-2"
        )}
      >
        {expanded ? content : preview}
      </div>
    </div>
  );
}

interface RelayAnswer {
  id: string;
  sender: string;
  text: string;
  sent?: string;
}

function relayResult(result: string): { label: string; reply?: RelayAnswer } {
  try {
    const value = JSON.parse(result);
    const reply = value?.untrusted_reply;
    if (reply?.id && typeof reply.sender === "string" && typeof reply.text === "string") {
      return { label: "Reply received", reply };
    }
    return { label: relayResultLabel(value?.state) };
  } catch {
    if (result === "Waiting for owner review in Sernia Relay.") return { label: "Awaiting Relay review" };
    if (result.startsWith("Reply submitted.")) return { label: "Submitted to Relay" };
    return { label: "Check Relay" };
  }
}

function relayResultLabel(state: string): string {
  switch (state) {
    case "review": return "Awaiting Relay review";
    case "queued": return "Wake-up queued";
    case "accepted": return "Wake-up accepted";
    case "quiet": return "In inbox · No wake-up";
    case "fetched": return "Retrieved by agent";
    case "saved": return "Shared on board";
    default: return "Check Relay";
  }
}

/** Completed tool result display — collapsed by default, with expandable input/output sub-boxes */
export function ToolResultCard({
  toolName,
  args,
  result,
  denied,
  failed,
}: {
  toolName: string;
  args?: Record<string, any>;
  result: string;
  /**
   * Explicit denial flag from the source tool part (state === "output-denied"
   * on the Vercel AI part or our optimistic equivalent). When not supplied,
   * falls back to sniffing the result string for legacy messages stored
   * before the flag existed.
   */
  denied?: boolean;
  failed?: boolean;
}) {
  const [isOpen, setIsOpen] = useState(false);
  const declinedReply =
    toolName === "agent_share" &&
    (denied || /^(Reply|Draft) declined\./.test(result));
  const isDenied =
    declinedReply ||
    (denied ??
      (result === "Denied by user" ||
        result === "The tool call was denied." ||
        result.startsWith("Denied:")));

  const share = toolName === "agent_share" && !isDenied && !failed
    ? relayResult(result) : undefined;
  const relay = share?.label;
  const answer = share?.reply;
  const isError = isDenied || failed || relay === "Check Relay";
  const held = relay === "Awaiting Relay review";
  const isTruncated = result.length > RESULT_TRUNCATE_LIMIT;
  const displayResult = isTruncated
    ? result.slice(0, RESULT_TRUNCATE_LIMIT) + "…"
    : result;

  const inputText = args != null
    ? unreadableArgs(args) ?? JSON.stringify(args, null, 2)
    : "(no input)";

  const card = (
    <div
      className={cn(
        "rounded-lg border text-sm overflow-hidden",
        held ? "border-amber-500" : isError
          ? "border-red-300 bg-red-50/50 dark:bg-red-950/10"
          : "border-green-300 bg-green-50/50 dark:bg-green-950/10"
      )}
    >
      {/* Clickable header — always visible */}
      <button
        onClick={() => setIsOpen(!isOpen)}
        className="w-full flex items-center gap-2 px-3 py-2 hover:bg-muted/30 transition-colors"
      >
        {held ? (
          <AlertCircle className="w-3.5 h-3.5 text-amber-500 shrink-0" />
        ) : isError ? (
          <XCircle className="w-3.5 h-3.5 text-red-500 shrink-0" />
        ) : (
          <CheckCircle2 className="w-3.5 h-3.5 text-green-500 shrink-0" />
        )}
        <span className="text-xs font-medium flex-1 text-left">
          {declinedReply ? "Declined · Nothing sent" : isDenied ? "Denied" : failed ? "Failed" : relay ?? "Completed"}
        </span>
        <Badge variant="outline" className="text-[10px] px-1.5 py-0">
          {toolName}
        </Badge>
        <span className="text-[10px] text-muted-foreground">
          {isOpen ? "\u25BC" : "\u25B6"}
        </span>
      </button>

      {/* Expandable details — input then output */}
      {isOpen && (
        <div className="px-3 pb-2 space-y-1.5">
          <ToolDetailBox label="Input" content={inputText} />
          <ToolDetailBox
            label="Output"
            content={displayResult + (isTruncated ? " (truncated)" : "")}
            color={
              isError
                ? "text-red-600 dark:text-red-400"
                : "text-green-700 dark:text-green-400"
            }
          />
        </div>
      )}
    </div>
  );
  if (!answer) return card;
  return (
    <>
      {card}
      <div
        role="status"
        className="bg-muted/50 rounded-2xl px-4 py-3 space-y-1 min-w-0 [overflow-wrap:anywhere]"
      >
        <div className="flex flex-wrap items-baseline gap-x-2 text-xs text-muted-foreground">
          <span className="font-medium text-foreground" title={answer.sender}>
            Reply from {answer.sender.replace(/ \([^()]+@[^()]+\)$/, "")}
          </span>
          <span>Sernia Relay</span>
          {answer.sent && (
            <time dateTime={answer.sent}>
              {new Date(answer.sent).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}
            </time>
          )}
        </div>
        {typeof args?.text === "string" && (
          <p className="text-xs text-muted-foreground border-l-2 pl-2 line-clamp-2">You asked · {args.text}</p>
        )}
        <p className="text-sm whitespace-pre-wrap">{answer.text}</p>
      </div>
    </>
  );
}
