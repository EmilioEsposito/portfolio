import { createRoot } from "react-dom/client";
import { AgentMessagingSettings } from "~/sites/team/components/agent-messaging-settings";
import { ToolApprovalCard, ToolResultCard } from "~/sites/team/components/chat/tool-cards";

createRoot(document.getElementById("app")!).render(
  location.search === "?declined" ? (
    <ToolResultCard toolName="agent_share" result="Reply declined. Nothing was sent." denied={false} />
  ) : location.search === "?receipt" ? (
    <>
      <ToolResultCard toolName="agent_share" result={JSON.stringify({state:"review"})} />
      <ToolResultCard toolName="agent_share" result={JSON.stringify({state:"quiet"})} />
      <ToolResultCard toolName="agent_share" result={JSON.stringify({state:"queued"})} />
    </>
  ) : ["?review", "?quiet"].includes(location.search) ? (
    <ToolApprovalCard
      conversationId="review"
      pending={{
        toolCallId: "am_example", toolName: "agent_share",
        args: {
          action: "reply", recipient_name: "Travel (peer@example.com)",
          same_owner: true,
          relay_delivery: location.search === "?quiet" ? "quiet" : "may_wake",
          relay_review: location.search === "?quiet",
          text: "The train is at nine.", board_id: "42",
        },
      }}
      getToken={async () => null}
      apiBase="/api/sernia-ai"
      isProcessing={false}
      onApprovalComplete={() => {}}
    />
  ) : <AgentMessagingSettings />,
);
