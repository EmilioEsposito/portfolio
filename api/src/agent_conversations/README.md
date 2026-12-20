# Agent conversations

Conversation storage and approval helpers used by the general Sernia agent,
the Zillow Leads Agent, and public demos. The HTTP router serves the verified
Sernia team; public demos keep their own routes and user-scoped access.

| File | Responsibility |
| --- | --- |
| `models.py` | Conversation storage, pending approvals (`pending_approvals` for readers that name the conversations, such as the lead inbox), history, and persistence |
| `routes.py` | Team conversation details, messages, history, pending queue, approval dispatch, and deletion |
| `auth.py` | Verified-Sernia router gate and current-user identity helpers |
| `schemas.py` | Existing approval request payloads |
| `hitl.py` | PydanticAI approval extraction, argument overrides, and continuation |
| `history.py` | Existing Quo enrichment for SMS history; imports the SMS adapter only when needed |
| `relay.py` | Sernia Relay question links, answers on sent receipts and incoming message previews |
| `run_state.py` | Stored run status, expiry interpretation, admission locks, and active-run checks |
| `errors.py` | Existing provider-error HTTP status and message mapping |
| `delivery.py` | Automatic-send reservations in `auto_approved_sends` |
| `identity.py` | Stable Sernia conversation and trigger identities |
| [`push/`](push/README.md) | Web Push subscriptions and notifications |

## HTTP compatibility

`api/index.py` mounts the same authenticated router at `/api/agent-conversations`
and `/api/sernia-ai`. Existing web and mobile clients keep their current URLs;
the new namespace is an additive alias. Request bodies, responses, shared-team
access, and error status codes are unchanged.

| Method | Path under either prefix |
| --- | --- |
| GET | `/conversation/{conversation_id}` |
| GET | `/conversation/{conversation_id}/messages` |
| GET | `/conversations/history` |
| GET | `/workflow/pending` |
| POST | `/conversation/{conversation_id}/approve` |
| DELETE | `/conversation/{conversation_id}` |

The messages response also carries `lead_conversation` (a Zillow lead
conversation, which chat cannot continue) and the two sides of a hand-off,
`hand_off_to` and `hand_off_from`, so the page can link a lead conversation and
the general-agent chat it was handed to
([details](../zillow_leads/README.md#handing-a-lead-to-the-general-agent)).

General chat, cancellation, context inspection, and general-agent settings remain
in `sernia_ai/routes.py` under `/api/sernia-ai`. Web Push keeps its existing
`/api/sernia-ai/push` mount. Migration `0056_relay_threads` adds a link for each
new Relay question. Answers are joined to the originating tool's output so an
incoming delivery cannot replace a running turn or change a pending approval.

## Approval ownership

The router reads the saved conversation before choosing a handler. A request
cannot select an agent. Conversations marked `zillow_lead_agent` call
[`zillow_leads/handle.py`](../zillow_leads/handle.py); all existing general-agent
conversations retain the general continuation path in
[`sernia_ai/conversation_handler.py`](../sernia_ai/conversation_handler.py).

An incoming [Sernia Relay](../sernia_ai/agent_messaging/README.md) draft has
a dedicated decision handler. It records the review, limits edits to the text
and submits at most one final reply to the saved destination. The operations
agent stays out of that decision. A team member who sends a private follow-up
closes that exact card and starts a normal chat turn in one transaction. A new
draft uses a new approval. Staff-initiated sharing uses normal approvals.
For one confirmed Relay action without additional feedback, a local function
renders the actual tool receipt. Multi-action and feedback turns still resume
the regular agent. The UI receives the delivery and owner-review flags for
the pending card. Installation and grant details stay on the server.
The conversation list shows the agent name and a short preview of the incoming
note. The full recipient appears on the approval card. Display labels have no
role in authorization.

Zillow approval sends only the approved text to the stored route, or records a
rejection, or an escalation marked handled, without sending. Its row lock still serializes decisions
across both URL mounts. It never resumes a model with general tools.

The general handler owns deps, model selection, captured run messages, approval
continuation, finalization, SMS reply ownership, and partial-history persistence
on failure. Active-run checks and existing lock boundaries are unchanged. No
approval or interrupted run is automatically replayed by this refactor.

Importing the shared router does not construct either agent. Ordinary history
reads use stored messages; the existing SMS path loads its Quo adapter on demand.
General execution code is imported only after selecting the general handler.

## Storage details

- Demo callers filter by `clerk_user_id`; operational callers retain shared team
  access with `clerk_user_id=None`.
- Saves merge metadata and leave it untouched when no new metadata is supplied.
  See [conversation metadata](../sernia_ai/README.md#conversation-metadata).
- `persist_agent_run_result` uses a fresh session and shields persistence from
  cancellation after a long model run.

`test_shared_conversation_routes.py` covers both mounts, domain authentication,
shared history, approval/rejection, stored-handler and recipient selection,
concurrent/stale lead decisions, error responses, and import isolation. Existing
chat lifecycle tests cover cancellation, active-run rejection, and saved progress.
