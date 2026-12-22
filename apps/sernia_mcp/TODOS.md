# Connector backlog

Open work on the tools the private connector offers to Claude and ChatGPT. Delete an
entry when it ships. For what exists today, see the
[connector guide](README.md) and the
[operations shared with Sernia AI](../../api/src/sernia_ai/tools/README.md#in-process-mcp-tools).

## Gaps in shipped tools

- **`google_send_email` is plain text and always starts a new thread.** It takes only
  `to`, `subject` and `body`. The agent's email tool also sends HTML and replies in
  a thread, and the connector's `google_save_email_draft` does both for drafts. Until
  this closes, save a draft when a reply must stay in its thread.
- **`google_send_email` sends from the signed-in person's mailbox.** The agent sends to
  outside recipients from the shared team mailbox. Decide which the connector should use.

## Tools the agent has and the connector does not

Each needs an approval card in `tools/approvals.py` before it can ship.

| Tool | The card must show |
| --- | --- |
| Update a Quo contact | Each field's old and new value |
| Delete a Quo contact | Name and phone number |
| Delete a ClickUp task | Title and status |
| Create a calendar event | Title, time, location and attendees, with outside guests marked |
| Delete a calendar event | Title and time |
| Text all tenants of a property | Every group that would receive the message |

Every flow in `approvals.py` pairs a card tool with a confirm tool. Consider a shared
helper before adding several more.

## Staying with the agent

Do not add these to the connector without a new decision:

- Emergency escalation. It places calls that bypass Do Not Disturb, with no approval step.
- The Python sandbox and the per-conversation datasets. Claude and ChatGPT have their own.
- Scheduled messages and conversation history search. They depend on the agent's own
  conversations and scheduler.
