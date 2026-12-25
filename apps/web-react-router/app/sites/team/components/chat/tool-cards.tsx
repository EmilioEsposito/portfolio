import { useLayoutEffect, useState } from "react";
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
import { LEAD_NEEDS_A_PERSON, LEAD_REPLY } from "~/sites/team/lib/lead-hand-off";
import { MessageEditSheet } from "~/sites/team/components/chat/message-edit-sheet";
import {
  htmlFromArgs,
  messageFromArgs,
  overrideArgs,
  relayAction,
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
  Zap,
} from "lucide-react";

export interface PendingApproval {
  toolCallId: string;
  toolName: string;
  args: Record<string, any>;
}

/**
 * Convert pending approvals from API format (snake_case array) to frontend format (camelCase single).
 * API returns: [{tool_call_id, tool_name, args}, ...] or empty array/null
 * Frontend expects: {toolCallId, toolName, args} or null
 * @deprecated Use convertAllPendingFromApi for multi-approval support
 */
export function convertPendingFromApi(
  pending: any[] | null
): PendingApproval | null {
  if (!pending || pending.length === 0) return null;
  const first = pending[0];
  return {
    toolCallId: first.tool_call_id,
    toolName: first.tool_name,
    args: first.args || {},
  };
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

/**
 * POST a batch of approve/deny decisions to the Sernia approve endpoint.
 * Shared between the approval card and the main chat input's "deny with feedback" path.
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
}): Promise<any> {
  const token = await params.getToken();
  const url = `${params.apiBase}/conversation/${params.conversationId}/approve`;
  const res = await fetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({
      decisions: params.decisions,
      ...(params.userMessage ? { user_message: params.userMessage } : {}),
    }),
  });
  if (!res.ok) {
    const error = await res.json().catch(() => ({}));
    throw new Error(error.detail || "Failed to process approval");
  }
  return res.json();
}

/** Get a short summary for a tool call (e.g., recipient for emails/sms) */
function getToolSummary(p: PendingApproval): string {
  if (p.toolName === "agent_share") return relayAction(p.args);
  if (p.toolName === "quo_create_contact") {
    return [p.args.first_name, p.args.last_name].filter(Boolean).join(" ");
  }
  if (p.toolName === "quo_update_contact") return `Update ${p.args.id}`;
  // For email tools, show recipient
  if (p.args?.to) {
    const to = Array.isArray(p.args.to) ? p.args.to.join(", ") : p.args.to;
    return `To: ${to}`;
  }
  // For SMS tools, show phone
  if (p.args?.phone_number || p.args?.to_phone_number) {
    return `To: ${p.args.phone_number || p.args.to_phone_number}`;
  }
  // For other tools, show tool name
  return p.toolName;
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

/**
 * Tool approval card with support for multiple pending approvals.
 * Shows all pending requests with individual approve/deny controls.
 * PydanticAI requires results for all deferred tool calls, so all must be decided.
 */
export function ToolApprovalCard({
  pending,
  allPending,
  conversationId,
  onApprovalComplete,
  onProcessingChange,
  isProcessing,
  getToken,
  apiBase,
}: {
  pending: PendingApproval;
  allPending?: PendingApproval[];
  conversationId: string;
  onApprovalComplete: (result: any) => void;
  onProcessingChange?: (processing: boolean) => void;
  isProcessing: boolean;
  getToken: () => Promise<string | null>;
  apiBase: string;
}) {
  const pendingList = allPending && allPending.length > 0 ? allPending : [pending];
  const hasMultiple = pendingList.length > 1;
  const hasRetired = pendingList.some((item) => item.toolName.startsWith("workspace_"));
  const agentReview = !hasMultiple && pending.toolName === "agent_share";
  const createContact = !hasMultiple && pending.toolName === "quo_create_contact";
  const updateContact = !hasMultiple && pending.toolName === "quo_update_contact";
  const approvedLabel = agentReview
    ? (pending.args.action === "reply" ? "Confirm reply" :
      pending.args.action === "send" ? "Confirm message" : "Confirm board update")
    : createContact ? "Create contact" : updateContact ? "Update contact" : "Approve";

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
      if (agentReview) setItemDecision(pending.toolCallId, null);
    } finally {
      setProcessing(false);
      onProcessingChange?.(false);
    }
  };

  const handleSubmitAll = async () => {
    if (!allDecided) return;
    await submitDecisions(
      pendingList.map((p) => {
        const d = decisions[p.toolCallId];
        return {
          tool_call_id: p.toolCallId,
          approved: d.approved === true,
          override_args: overrideArgs(p.args, d),
          reason: d.approved ? undefined : "Denied by user",
        };
      }),
    );
  };

  // Quick actions for single item or batch
  const handleQuickApproveAll = () => {
    const updated: Record<string, ApprovalItemDecision> = {};
    for (const p of pendingList) {
      updated[p.toolCallId] = { ...decisions[p.toolCallId], approved: true };
    }
    setDecisions(updated);
  };

  const handleQuickDenyAll = () => {
    const updated: Record<string, ApprovalItemDecision> = {};
    for (const p of pendingList) {
      updated[p.toolCallId] = { ...decisions[p.toolCallId], approved: false };
    }
    setDecisions(updated);
  };

  const isDisabled = processing || isProcessing;

  if (pendingList.every((item) => item.toolName.startsWith("workspace_"))) {
    return (
      <Card>
        <CardHeader><CardTitle className="text-sm">Earlier file request</CardTitle></CardHeader>
        <CardContent className="space-y-3 text-sm">
          <p>File edits have been retired. Dismissing this request closes it without running any tools. Use Team Knowledge to make changes.</p>
          {pendingList.map((item) => (
            <details key={item.toolCallId}>
              <summary className="cursor-pointer">View requested change</summary>
              <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-all text-xs">{JSON.stringify(item.args, null, 2)}</pre>
            </details>
          ))}
          <Button size="sm" variant="outline" disabled={isDisabled} onClick={() => submitDecisions(
            pendingList.map((item) => ({
              tool_call_id: item.toolCallId, approved: false, reason: "Dismissed retired file request",
            })),
          )}>Dismiss {hasMultiple ? "file requests" : "file request"}</Button>
          {reviewError && <p role="alert">{reviewError}</p>}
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
        {reviewError && <p role="alert" className="text-sm font-medium">{reviewError}</p>}
      </>
    );
  }

  return (
    <Card className={cn("border-2 border-amber-500", !agentReview && "bg-amber-50 dark:bg-amber-950/20")}>
      <CardHeader className={cn("pb-2", agentReview && "px-3 pt-3")}>
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <AlertCircle className="w-5 h-5 text-amber-500" />
            <CardTitle className="text-sm font-medium">
              {agentReview ? "Review before sharing" : "Approval Required"}
              {hasMultiple && (
                <span className="ml-1 text-xs text-amber-600 dark:text-amber-400">
                  ({decidedCount}/{pendingList.length} decided)
                </span>
              )}
            </CardTitle>
          </div>
          {!hasMultiple && !agentReview && <Badge variant="outline">{pending.toolName}</Badge>}
        </div>
      </CardHeader>
      <CardContent className={cn("space-y-3", agentReview && "px-3 pb-3")}>
        {hasRetired && <p className="text-sm">File edits have been retired. Deny them before submitting your other decisions.</p>}
        {/* Individual approval items */}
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
            showIndex={hasMultiple}
          />
        ))}

        {reviewError && <p role="alert" className="text-sm font-medium">{reviewError}</p>}
        {/* Quick actions and submit */}
        <div className="flex flex-wrap gap-2 pt-2 border-t">
          {hasMultiple && (
            <>
              <Button
                size="sm"
                variant="outline"
                onClick={handleQuickApproveAll}
                disabled={isDisabled || hasRetired}
                className="gap-1 text-xs"
              >
                <CheckCircle2 className="w-3 h-3" />
                Approve All
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={handleQuickDenyAll}
                disabled={isDisabled}
                className="gap-1 text-xs"
              >
                <XCircle className="w-3 h-3" />
                Deny All
              </Button>
              <div className="flex-1" />
            </>
          )}
          <Button
            size="sm"
            onClick={handleSubmitAll}
            disabled={isDisabled || !allDecided}
            className="gap-1"
          >
            {processing ? (
              <Loader2 className="w-4 h-4 animate-spin" />
            ) : (
              <CheckCircle2 className="w-4 h-4" />
            )}
            {processing ? "Processing..." : hasMultiple ? "Submit Decisions"
              : !allDecided ? "Choose Action"
              : decisions[pending.toolCallId]?.approved ? approvedLabel
              : agentReview || createContact || updateContact ? "Confirm denial" : "Deny"}
          </Button>
        </div>
      </CardContent>
    </Card>
  );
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
          return (
            <div
              key={item.toolCallId}
              className="rounded-lg border bg-background px-3 py-2 space-y-2 text-sm"
            >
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

/** Individual approval item with expand/collapse */
function ApprovalItem({
  item,
  index,
  decision,
  isExpanded,
  onToggleExpand,
  onSetDecision,
  onSetEdit,
  disabled,
  showIndex,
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
  showIndex: boolean;
}) {
  const { value: msgValue } = messageFromArgs(item.args);
  const hasMessageArg = msgValue !== "";
  // An email with an HTML body is shown and edited as that HTML.
  const draftHtml = htmlFromArgs(item.args);
  const isHtml = draftHtml !== "";
  const subject = typeof item.args?.subject === "string" ? item.args.subject : "";
  // A Zillow lead's reply is the lead agent's draft, not Sernia AI's.
  const author = item.toolName === LEAD_REPLY ? "The lead agent" : "Sernia AI";
  const [isEditing, setIsEditing] = useState(false);
  const editedBody = decision.editedBody ?? msgValue;
  const isEdited = isHtml ? decision.editedHtml !== undefined : editedBody !== msgValue;

  // Decision indicator
  const decisionIcon =
    decision.approved === true ? (
      <CheckCircle2 className="w-4 h-4 text-green-600" />
    ) : decision.approved === false ? (
      <XCircle className="w-4 h-4 text-red-600" />
    ) : (
      <div className="w-4 h-4 rounded-full border-2 border-muted-foreground/30" />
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
        className="w-full flex items-center gap-2 px-3 py-2 hover:bg-muted/50 transition-colors text-left"
      >
        {decisionIcon}
        <span className="text-xs text-muted-foreground">
          {isExpanded ? "\u25BC" : "\u25B6"}
        </span>
        {showIndex && (
          <span className="text-xs font-medium text-muted-foreground">#{index + 1}</span>
        )}
        {item.toolName === "agent_share" ? (
          <span className="text-sm font-medium [overflow-wrap:anywhere]">{getToolSummary(item)}</span>
        ) : (
          <>
            <Badge variant="outline" className="text-[10px] px-1.5 py-0">
              {item.toolName}
            </Badge>
            <span className="flex-1 text-xs truncate">{getToolSummary(item)}</span>
          </>
        )}
      </button>

      {(item.toolName === "quo_create_contact" || item.toolName === "quo_update_contact") && (
        <div className="space-y-1 px-3 pb-2 text-sm [overflow-wrap:anywhere]">
          <p className="font-medium">If the company is internal, every number on this contact may gain access to Sernia AI by SMS.</p>
          {item.toolName === "quo_update_contact" && <p>Contact ID · {item.args.id}</p>}
          <p>Company · {item.args.company ?? (item.toolName === "quo_update_contact" ? "Unchanged" : "None")}</p>
          {Array.isArray(item.args.phone_numbers) && item.args.phone_numbers.length > 0 ? (
            <>
              <p>Verify every number before approving.</p>
              <ul className="font-mono">
                {item.args.phone_numbers.map((phone, index) => (
                  <li key={index}>{phone.value}</li>
                ))}
              </ul>
            </>
          ) : item.toolName === "quo_update_contact" && item.args.phone_numbers == null
            ? <p>Phone numbers unchanged. Verify the existing numbers in Quo before approving.</p>
            : <p>No phone numbers included.</p>}
        </div>
      )}
      {/* Expanded content */}
      {isExpanded && (
        <div className="px-3 pb-3 pt-2 space-y-2 border-t">
          {item.toolName === "agent_share" && (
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
          {/* The message, edited in a full-screen editor */}
          {hasMessageArg && (
            <div className="text-sm">
              <div className="flex items-center justify-between gap-2 mb-1">
                <div className="flex items-center gap-2">
                  <Label className="text-muted-foreground text-xs">Message</Label>
                  {isEdited && (
                    <Badge
                      variant="outline"
                      className="text-[10px] px-1.5 py-0 border-amber-500 text-amber-600 dark:text-amber-400"
                    >
                      Edited
                    </Badge>
                  )}
                </div>
                <Button
                  variant="outline"
                  size="sm"
                  className="h-8 gap-1 px-3 text-xs"
                  onClick={() => setIsEditing(true)}
                  disabled={disabled}
                >
                  <Edit3 className="w-3 h-3" />
                  Edit
                </Button>
              </div>
              {subject && (
                <p className="mb-1 text-xs [overflow-wrap:anywhere]">
                  <span className="text-muted-foreground">Subject:</span> {subject}
                </p>
              )}
              {isHtml ? (
                <EmailHtmlPreview html={decision.editedHtml ?? draftHtml} text={editedBody} />
              ) : (
                <p className="p-2 bg-muted/50 rounded border text-sm whitespace-pre-wrap [overflow-wrap:anywhere]">
                  {editedBody}
                </p>
              )}
              {isEdited && (
                <div className="mt-1 flex items-center justify-between gap-2 text-xs text-amber-600 dark:text-amber-400">
                  <span>Your version replaces {author === "Sernia AI" ? "Sernia AI" : "the lead agent"}&rsquo;s draft.</span>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-7 shrink-0 gap-1 px-2 text-xs"
                    onClick={() => onSetEdit({})}
                    disabled={disabled}
                  >
                    <RotateCcw className="w-3 h-3" />
                    Restore draft
                  </Button>
                </div>
              )}
              <MessageEditSheet
                open={isEditing}
                onOpenChange={setIsEditing}
                recipient={getToolSummary(item)}
                draft={msgValue}
                value={editedBody}
                onSave={(body) => onSetEdit({ editedBody: body })}
                html={
                  isHtml
                    ? {
                        draft: draftHtml,
                        value: decision.editedHtml ?? draftHtml,
                        onSave: (edit) =>
                          onSetEdit(edit ? { editedHtml: edit.html, editedBody: edit.text } : {}),
                      }
                    : undefined
                }
                author={author}
              />
            </div>
          )}

          {/* Full args */}
          {item.toolName === "agent_share" ? (
            <details className="text-xs text-muted-foreground">
              <summary className="cursor-pointer">Technical details</summary>
              <pre className="mt-2 whitespace-pre-wrap break-all">{JSON.stringify(
                { ...item.args, text: editedBody }, null, 2,
              )}</pre>
            </details>
          ) : (
            <ToolDetailBox label="Input" content={JSON.stringify(item.args, null, 2)} />
          )}

          {/* Approve/Deny buttons for this item */}
          <div className="flex gap-2 pt-1">
            <Button
              size="sm"
              variant={decision.approved === true ? "default" : "outline"}
              onClick={() => onSetDecision(true)}
              disabled={disabled || item.toolName.startsWith("workspace_")}
              className="gap-1 flex-1"
            >
              <CheckCircle2 className="w-3 h-3" />
              Approve
            </Button>
            <Button
              size="sm"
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
    ? typeof args === "string"
      ? args
      : JSON.stringify(args, null, 2)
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

/** Generic tool invocation display */
export function ToolInvocationDisplay({
  toolName,
  args,
  result,
}: {
  toolName: string;
  args?: any;
  result?: any;
}) {
  const [isOpen, setIsOpen] = useState(false);
  const inputText = args ? JSON.stringify(args, null, 2) : "";
  const outputText = result
    ? typeof result === "string"
      ? result
      : JSON.stringify(result, null, 2)
    : "";

  return (
    <div className="rounded-lg border border-border overflow-hidden bg-muted/20">
      <button
        onClick={() => setIsOpen(!isOpen)}
        className="w-full flex items-center gap-2 px-3 py-2 hover:bg-muted/50 transition-colors"
      >
        <Zap className="w-3.5 h-3.5 shrink-0" />
        <span className="text-xs font-medium flex-1 text-left">Tool</span>
        <Badge variant="outline" className="text-[10px] px-1.5 py-0">
          {toolName}
        </Badge>
        <span className="text-[10px] text-muted-foreground">
          {isOpen ? "\u25BC" : "\u25B6"}
        </span>
      </button>
      {isOpen && (
        <div className="px-3 pb-2 space-y-1.5">
          {inputText && <ToolDetailBox label="Input" content={inputText} />}
          {outputText && <ToolDetailBox label="Output" content={outputText} />}
        </div>
      )}
    </div>
  );
}
