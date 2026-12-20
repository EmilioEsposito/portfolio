import { createRoot } from "react-dom/client";
import { AgentMessagingSettings } from "~/sites/team/components/agent-messaging-settings";
import { ToolApprovalCard } from "~/sites/team/components/chat/tool-cards";

createRoot(document.getElementById("app")!).render(
  location.search === "?review" ? (
    <ToolApprovalCard
      conversationId="review"
      pending={{
        toolCallId: "am_example", toolName: "agent_share",
        args: {
          action: "reply", recipient_name: "Travel (peer@example.com)",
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
