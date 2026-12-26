# Sernia AI

Two sibling packages support Sernia Capital's rental operations. They share
FastAPI, PydanticAI, conversation storage, and approval screens.

| Agent | Entry point | Input and authority | Guide |
| --- | --- | --- | --- |
| **Sernia AI general agent** | `general_agent.py` (`sernia_agent`) | Team chat, internal SMS and scheduled checks with published knowledge and action-specific approvals | This guide; [public architecture](https://eesposito.com/systems/sernia-ai) |
| **Zillow Leads Agent** | `../zillow_leads/agent.py` (`respond`) | Prepared lead case; no tools; Reply / NoReply / Escalate; approval defaults on; automatic replies can be enabled in its own settings | [Runtime guide](../zillow_leads/README.md); [public architecture](https://eesposito.com/systems/leasing-leads) |

Incoming Zillow emails run only the specialist. The general agent can maintain
listing data and consult the same leasing policy, but it does not receive those
queued threads. Lead approvals are handled by `../zillow_leads/handle.py`, without
resuming the general agent.

A person can hand a lead to the general agent. A message typed in a lead
conversation opens a new chat whose first message is their words followed by
the lead context (`lead_hand_off.py`); the lead conversation is not continued.
Nothing starts until the person sends that message, and the new chat is an
ordinary one: every gated tool waits for approval. See
[Handing a lead to the general agent](../zillow_leads/README.md#handing-a-lead-to-the-general-agent).

## Where to work

| Concern | Owner |
| --- | --- |
| General agent, tools and model selection | `general_agent.py`, `instructions.py`, `tools/`, `model_config.py` |
| Published procedures, reference documents and source-linked reports | `knowledge.py`, [Team Knowledge](../sernia_knowledge/README.md) |
| Scheduled inbox progress and delivery attempts | `scheduled_state/`, `checkpoints.py`, [trigger guide](triggers/README.md#scan-progress-and-delivery) |
| Transcripts, sidebar search and approval history | [Shared conversations](../agent_conversations/README.md#storage-details) |
| Dedicated team agent, shared boards, MCP Events, same-owner instruction access, reviewed sends and replies in the originating chat | [Sernia Relay](agent_messaging/README.md) |
| Lead case, reply decision, fixed recipient, approval | [`../zillow_leads/`](../zillow_leads/README.md) |
| Lead hand-off to the general agent: its opening block and the chat endpoint's `handoff_from` | `lead_hand_off.py`, `routes.py`; the lead side is `../zillow_leads/handoff.py` |
| Listing schema, validation, history, HTTP API | [`../rental_listings/`](../rental_listings/README.md) |
| Listing editor | `/team/leads/listings`; standalone page with Sernia authentication |
| Lead batching and email approval | `/team/leads/settings`; dedicated agent settings; separate from general automation |
| Zillow email queue | [`../zillow_leads/queue.py`](../zillow_leads/QUEUE.md) |
| General-agent SMS and scheduled triggers | [`triggers/`](triggers/README.md) |
| Offline lead evaluations and private review data | [`../zillow_leads/evals/`](../zillow_leads/evals/README.md) |
| Showing bookings, shared calendars, resident notice | [`../showing_bookings/`](../showing_bookings/README.md); the general agent reads, books and cancels through `tools/showing_tools.py` |

The retired `api/src/zillow_email/` implementation has been removed. Active queue
names such as `zillow_email_jobs` are retained; they are not legacy runtime code.
`sernia_ai/agent.py` was renamed to `general_agent.py`; the `sernia_agent` object
name remains stable. The rest of this guide describes the **general agent**
unless explicitly stated otherwise.

## General agent architecture

- **Agent** (`general_agent.py`) — PydanticAI 2.84 and Harness 1.0 run inside the API. The application controls access, approvals and delivery.
- **Instructions** (`instructions.py`, `knowledge.py`) — Code supplies the base rules. Published team instructions and a playbook catalog load for each run. Modality, time, user and chat link complete the prompt. See [Prompt stability](#prompt-stability).
- **Config** (`config.py`) — Phone IDs, rate limits, and other tunables
- **Model config** (`model_config.py`) — Supported general-agent models, reasoning effort, and per-run resolution of the `model_config` app setting. See [Model Gateways](#model-gateways). The lead agent selects its own model in `../zillow_leads/agent.py`.
- **Routes** (`routes.py`) — General chat, cancellation and settings. Shared history and approval endpoints live in [`agent_conversations/routes.py`](../agent_conversations/README.md).
- **Run pipeline** (`runs.py`) — What happens after the general agent stops, for every general-agent run. See [Run pipeline](#run-pipeline).

## Documentation

| Document | Description |
|----------|-------------|
| [`tools/README.md`](tools/README.md) | SMS gates, mass-texting pattern, tool inventory |
| [`triggers/README.md`](triggers/README.md) | Trigger flows (team SMS, AI SMS, email) with diagrams |
| [Shared Web Push](../agent_conversations/push/README.md) | W3C Web Push + VAPID implementation |
| [Open work](../../../docs/ROADMAP.md) | Exploratory follow-ups and service backlog |

## Key Concepts

### Model Gateways

| Model | Gateway | Key | Model string |
|-------|---------|-----|--------------|
| GPT-6 Luna (default) / GPT-5.6 Luna | **OpenRouter** | `PORTFOLIO_OPENROUTER_API_KEY` (its own value in each environment) | `openrouter:openai/gpt-6-luna` / `openrouter:openai/gpt-5.6-luna` |
| Claude Sonnet 4.6 / Opus 4.7 | **OpenRouter** | same | `openrouter:anthropic/claude-sonnet-4.6` / `openrouter:anthropic/claude-opus-4.7` |
| Sub-agents (summarize / compact) | **OpenRouter** | same | `openrouter:anthropic/claude-haiku-4.5` |
| Default escalation assessor (Luna, low) | **OpenRouter** | Same operations key as above | `openai/gpt-5.6-luna` |
| Optional Jev escalation classifier | **OpenRouter Decisions** | Same operations key as above | `typesafe/jev-1.13` |

All runtime inference uses OpenRouter, including email classification
and escalation calls. Claude selections keep their model identities; direct
Claude instruction/tool/message caching is preserved using OpenRouter cache
controls; native web fetch is unavailable.
Sonnet xhigh maps to high because that route does not support xhigh.

The optional Jev classifier uses the TypeSafe SDK and a small endpoint adapter; see
[OpenPhone escalation](../open_phone/README.md) for its provider prerequisite
and assessment-only tests. The following chat-model settings do not apply to Jev.

Things worth knowing about the OpenRouter path (all handled in
`../utils/openrouter_models.py` — see `SerniaOpenRouterModel`):

- **Upstream is pinned to OpenAI** (`utils.openrouter_models.OPENROUTER_ALLOWED_PROVIDERS`).
  OpenRouter otherwise load-balances GPT-5.6 Luna across OpenAI, Azure and
  Amazon Bedrock, which differ by up to ~10x in price and in supported
  parameters (Bedrock drops `response_format`/`structured_outputs`). Widen the
  list to opt into failover.
- **Reasoning effort passes through verbatim**, including `max`. OpenRouter
  validates the enum server-side (`max|xhigh|high|medium|low|minimal|none`).
  Routing it through pydantic-ai's unified `thinking` setting instead would
  silently collapse both `xhigh` and `max` to `high`.
- **Web search** is OpenRouter's `openrouter:web_search` server tool.
  pydantic-ai sends `WEB_SEARCH_ALLOWED_DOMAINS` as the tool's
  `allowed_domains`; without it the agent could search the whole web. On
  pydantic-ai 1.x this was the `web` plugin, and `SerniaOpenRouterModel`
  re-attached the domains itself. `test_model_config.py` pins the request.
- **Streamed encrypted reasoning items are kept distinct.** A streamed
  response can hold two encrypted reasoning items (OpenAI emits them when
  reasoning interleaves with several tool calls in one turn). If both land on
  one key they merge into one ThinkingPart with the first item's id and the
  last item's payload, and replaying it fails the whole run with a 400
  `invalid_encrypted_content`. pydantic-ai 1.x merged them on every stream;
  2.x keys them by OpenRouter's `index` and still merges them when `index` is
  absent or repeated. `SerniaOpenRouterStreamedResponse` keys each encrypted
  item by its own id, and a canary
  (`test_upstream_still_merges_encrypted_reasoning_items_without_an_index`)
  fails when upstream stops merging so the subclass can be deleted.
- **Cost tracking** comes from OpenRouter, not genai-prices. We enable
  OpenRouter usage accounting (`usage.include`) and stamp the exact billed
  amount, which includes web-search charges. genai-prices (>= 0.1.5) also
  prices these routes, and pydantic-ai writes that list estimate to
  `operation.cost` after the model returns, so the billed amount also goes on
  `operation.billed_cost` and `BilledCostSpanProcessor`
  (`utils/llm_cost_breakdown.py`) restores it as the span ends. Known gap: the
  per-token-type breakdown looks models up without a provider, so OpenRouter
  runs show total cost but not the v2 by-bucket panel (the v1 panel covers
  them via hard-coded tiers). `test_model_pricing.py` guards both halves.
- **The GPT route is BYOK.** OpenRouter calls OpenAI with our own key, so
  OpenAI bills list price and OpenRouter's own `cost` is $0. The spend arrives
  as `upstream_inference_cost`, and `gateway_billed_cost`
  (`utils/llm_cost_breakdown.py`) adds it to OpenRouter's fee. Before
  2026-11-12 only `cost` was read, so main-agent spend went unrecorded from
  late July, and the dashboard priced these routes at 50% of list. Production
  billing matches full list. BYOK responses also report 0 input and output
  tokens (the prompt shows up as `cache_write_tokens`), so token-based
  estimates for this route are unreliable; trust the billed cost.

### A note on reported LLM cost

Reported spend for GPT-5.6 Luna was **5x too high** until 2026-08. genai-prices
`0.0.71` (the old pin) priced it at $1.00/$6.00 per MTok when OpenAI actually
charges $0.20/$1.20, and pydantic-ai stamps `operation.cost` from that data —
so ~$67 of reported production spend over 13 days was really ~$13.38. The same
wrong rates were hard-coded in the dashboard's v1 panel, and `claude-opus` had
no branch there at all (an Opus run costed as $0).

Fixed by pinning `genai-prices>=0.1.1` and correcting the v1 tiers, with
`api/src/tests/test_dashboard_pricing.py` re-deriving every hard-coded rate from
genai-prices so the two can't silently drift again. Note that already-emitted
telemetry keeps its wrong `operation.cost` — panels that read that attribute
(cost by env / by trigger source) stay 5x high for historical Luna spans, while
the v1 by-token-type panel recomputes from token counts and so corrects
retroactively.
- **Prompt-cache retention is shorter.** OpenRouter reaches OpenAI over Chat
  Completions, where caching is automatic but the Responses-only
  `prompt_cache_retention="24h"` extension isn't available — infrequent
  scheduled runs fall back to OpenAI's default cache window.

### Run pipeline

Web chat, approval continuations, individual SMS, group SMS and scheduled
checks each set their own permissions, history, prompt and dependencies.
After inference, `runs.finalize_run` saves the conversation and any pending
decisions. Once persistence succeeds it finalizes scheduled scan progress.
It then delivers the outcome according to the run's channel.

| Outcome | Delivered |
|---------|-----------|
| Paused for approval | Approval push plus an approval prompt in the originating SMS thread. |
| `NoAction` | Nothing. |
| Text | SMS reply when the run owns an SMS thread (`deps.sms_reply_recipients`); web push to the person who asked (`notify_user_id`). |

Pushes deep-link to the saved conversation, so they are sent only once the save
is confirmed. SMS approval prompts also require a successful save. Ordinary SMS answers can still be delivered if saving fails. The save always uses a
fresh DB session (the caller's may have sat idle through a long run) and records
the run's tokens and cost.

| Entry point | Uses |
|-------------|------|
| `routes.chat_sernia` (streaming) | `chat_runs.ChatRun` owns execution; `finalize_run` from its `on_complete` |
| `conversation_handler.approve_general_conversation` | Selected by the shared router; `finalize_run` after `resume_with_approvals`, `save_failed_run` on error |
| SMS triggers, `run_agent_for_trigger` | `run_and_finalize` |

For the general agent, add a new entry point by building its deps and calling one of these — not by
copying the steps. `test_run_pipeline.py::TestOnePipeline` fails if an entry
point starts calling the pipeline's steps directly.

Zillow lead outcomes follow `../zillow_leads/handle.py` instead. The shared approval
endpoint in `agent_conversations/routes.py` selects that handler from saved metadata
before importing the general-agent continuation code. Existing `/api/sernia-ai`
URLs remain supported; see the [HTTP compatibility guide](../agent_conversations/README.md#http-compatibility).

### Web conversation lifecycle

New general-agent chats use the harness's `PostgresConversationStore`.
`agent_conversations` owns access, live run status, previews, pending decisions
and a searchable index. Only the server resolves a chat to its full transcript.
See [storage details](../agent_conversations/README.md#storage-details) for
transaction boundaries and the tables to back up.

The sidebar searches new conversations by visible text, participants and
modality. Raw tool arguments, results, reasoning, attachments and instructions
stay out of the index. Earlier chats remain accessible by link and in
administrative history. Existing SMS threads continue in place. The Context
preview and its API endpoints have been removed.

A single waiting call is one card, decided and submitted with one press. Several
are decided one by one and submitted together. While a decision is carried out
the card shows that instead, also after a reload or for someone else, and the
page checks every 3 seconds until the result is saved
([ownership and status](../agent_conversations/README.md#approval-ownership)).

Outstanding decisions still open through their original links. On Railway,
old workspace edits can only be declined. Rejecting an all-file batch closes
it without running a model. In a mixed batch, decline the file actions and
review the remaining actions individually.

The chat route commits the accepted user message and `web_chat_run` metadata
before starting inference. The sidebar inserts the conversation immediately,
then reconciles it with the server receipt. The SSE connection only subscribes
to the server-owned task: navigating away, closing the tab, or losing the
connection does not cancel execution. A bounded queue detaches slow subscribers
without blocking the agent. Reopening a running conversation polls saved progress.

While a web response is running, the person who started it can send text
follow-ups from the composer, including after reopening the conversation.
`POST /api/sernia-ai/conversation/{id}/follow-ups` takes the active
`request_id`, a client-generated `input_id` UUID for retries, and `text`.
The producer reads the ordered inbox from the conversation row and uses
PydanticAI’s `ctx.enqueue(..., priority="asap")` at model-request boundaries.
A correction arriving during the final answer can trigger another model request
within the same run. A tool already executing finishes normally. If the run
pauses for approval or stops before using a follow-up, the chat shows the
unused text for that response. The operator can use it as feedback or send it
in a subsequent turn.

`ConversationCheckpoint` saves after model responses and settled tool steps.
While the web run is open, the conversation row contains a recoverable copy.
These saves leave usage totals unchanged and in-flight tools stay outside the
approval queue. The terminal save writes the full transcript and exact deferred
requests together with the search index, previews and usage.

Cancel is an authenticated server operation tied to a request ID. It signals a
PydanticAI cancellation token; active workers also poll the saved cancellation
request so another replica can receive the HTTP request. Cancellation retains
partial output and completed tool results; it cannot undo completed actions.
Each web run is bounded to 50 model requests and 15 minutes. The saved lease has
one additional minute for finalization; expired workers show as interrupted.
Shutdown cancels and saves active runs. A hard process kill retains the last
checkpoint, with no automatic replay of potentially completed actions.

Shared status and locking helpers live in `agent_conversations/run_state.py`;
`chat_runs.py` continues to own the general agent’s running tasks and cancellation
tokens. Admission is serialized in Postgres, active conversations cannot be overwritten
or deleted, repeated request IDs are rejected, and final writes check the run ID
so a superseded worker cannot overwrite a newer run. Terminal status, rather
than the existence of an assistant message, determines when recovery is complete.

### Prompt stability

PydanticAI reevaluates instruction functions before each model request.
A change near the beginning of the prompt can invalidate cached history.
`instructions.py` snapshots the published team instructions and other dynamic
sections on `SerniaDeps.instruction_snapshots`. The catalog of published
playbooks is also built once per run. Newly published instructions and
playbooks take effect on the next run.

Keep shared sections ahead of the clock, user identity and chat link in
`DYNAMIC_INSTRUCTIONS`. Use `@once_per_run` for new volatile sections and
check `test_sernia_agent_wiring.py::TestInstructionsStableWithinRun`.

### Conversation metadata

`save_agent_conversation` **merges** `metadata` onto what is stored (`None`
leaves it untouched). A conversation is saved by several paths over its life —
the trigger that created it, then web-chat turns and approvals — and the
trigger's keys must survive those: `trigger_phone` /
`trigger_group_participants` route post-approval SMS replies, and
`trigger_source` identifies how a conversation started. The failure flags
(`partial`, `error`, `llm_error`) describe a single save and are dropped on the
next one. Per-run cost comes from the amount OpenRouter reports on each
response (`extract_run_usage`), since genai-prices has no entries for
OpenRouter model slugs.

### Modalities

The agent operates in three modalities, each with distinct behavior:

| Modality | Trigger | Tone | Response Channel |
|----------|---------|------|-----------------|
| `web_chat` | User message in web UI | Conversational, markdown | Web chat |
| `sms` | Inbound SMS to AI number | Short, direct, no markdown | SMS reply |
| `email` | Scheduled email processing | Professional, structured | Web chat (team alert) |

### Safety Gates

- **Internal/external SMS separation** — Routing keeps internal phone numbers out of external threads; mixed internal+external **group texts** are hard-blocked deterministically — a group is always all-internal or all-external (see [`tools/README.md`](tools/README.md))
- **Unit isolation** — Cross-unit tenant group texts blocked; roommates within a unit share one group thread (see [`tools/README.md`](tools/README.md))
- **HITL approval** — External SMS, emails, task deletion, creation of internal Quo contacts, contact updates/deletes, and calendar writes (create or delete) for events with external attendees require human approval. Internal-only calendar writes are not gated. The dedicated Zillow Leads Agent has its own approval setting, enabled by default. Its explicit automatic mode never grants tool permissions to the general agent. Its delivery path is described in the [lead-agent guide](../zillow_leads/README.md#runtime-boundaries).
- **Showings** — `showing_book` and `showing_cancel` always wait for a person's approval. Their first call changes nothing and answers with what the booking or cancellation would do and who would be told; the agent calls again with that text as `effect`, so the card states it, and nothing happens if it changed by the time it is approved. `texts_accepted` is set only on the word of the person in the chat. Bookings go through the Booking settings tab's own code (`team_actions.book_for_caller`, `cancelling`), so the booking service's checks, holds and send mode apply. See [`tools/README.md`](tools/README.md).
- **Scheduled inbox review** — [Additional limits](triggers/README.md#scheduled-inbox-approvals) apply across every turn of an unattended check. Verified internal messages, emergency calls and routine team work run immediately. The server checks the recipients, action and task scope. Free-form external delivery, deletions and access changes still require review. An approval continuation retains these limits.
- **Universal kill switch** — DB-backed toggle disables all automated triggers
- **Rate limiting** — Per-source cooldowns prevent runaway trigger loops
- **Repeat-call loop breaker** — A tool call that fails identically twice in one run gets a "STOP, change approach" instruction appended to the error, so the agent can't spend its whole request budget re-sending arguments that already failed. See [`tools/README.md`](tools/README.md#repeat-call-loop-breaker-_loggingpy)

### In-process MCP

See the [tool selection and rollback guide](tools/README.md#in-process-mcp-tools).
Enabling local dispatch does not publish private documents, authorize
a provider action or connect the agent to Sernia Relay. On GPT-6 Luna, only
the first request after a successful `load_capability` asks for one tool at
a time. This reduces unsolicited lookups observed in combined queries.

### Memory System

Railway uses Postgres for team knowledge, observations, conversations and
scheduled state. Each has a different writer and a different use. A run's
origin determines what the agent may do. The server checks the source of each
report independently, even when a team member started the chat.

| Data | Writer | How the agent uses it |
| --- | --- | --- |
| Team instructions and playbooks | A signed-in administrator publishes a specific revision | Instructions enter the system prompt. `load_capability` opens a published playbook. Permissions remain in code. |
| Reference documents | Administrator publication | `knowledge_search` and `knowledge_read` return evidence on request. |
| Private documents, version history and drafts | Administrator, with draft proposals also available from team chat and authenticated MCP | Only the administrator can view the review material. The agent reads published team documents. |
| Observations | The service verifies an incoming Gmail or Quo identifier and records the reported content. Administrators can correct reports. | `search_observations` returns attributed, untrusted reports. The identifier establishes that an event exists. The summary can still be wrong. |
| Conversation history | The API records messages, approvals and usage | Chat continuity and search. Messages and tool output cannot publish procedures. |
| Scheduled progress and delivery holds | The scheduler, provider adapters and approval pipeline | `scheduled_check_status` exposes prior progress and recent attempts. No model tool sets the cursor or declares delivery. |

Use [Team Knowledge](../sernia_knowledge/README.md) at `/team/knowledge`
to browse, edit, publish and restore documents. In a team web chat, request a
change and open the review link returned by `propose_knowledge`. Drafts keep
the exact base revision. If the publication changed in the meantime, review
the latest text before reapplying the change. Unattended checks cannot propose
or publish edits.

The playbook slug `.claude/skills/<name>/SKILL.md` is a stable document
identifier. `RESERVED_SKILL_NAMES` prevents conflicts with capabilities
provided by the application. The built-in `zillow-auto-reply` policy continues
to ship with the application. A scheduled inbox run requires the published
`scheduled-checks` playbook.

Hosted runs never pull, edit or push a knowledge checkout. Outside Railway,
set `SERNIA_KNOWLEDGE_BACKEND=postgres` for the hosted behavior. Local
offline tests can still exercise Markdown fixtures and the harness filesystem
adapter. Keep real team content out of this public repository.

### Scheduled check recovery

A complete scan requires successful provider reads for the configured Gmail,
Quo and ClickUp sources. Pending approval stages the original scan time. A
partial scan or an uncertain send leaves the prior cursor intact. Delivery
holds span runs and approval continuations. See [scan progress and
delivery](triggers/README.md#scan-progress-and-delivery).

A deploy cancels a running check. Shutdown waits up to ten seconds while the
partial conversation is saved. If it interrupted the inbox agent, that logs a
warning and sends no job-error email, because the next scheduled check covers
the gap. An interrupted lease reminder still sends the email: its reservation
stays, so no later check sends that reminder. So does any job that
something else cancelled before the scheduler's shutdown did.

For investigation, `checkpoints.py` attaches harness `StepPersistence` to
scheduled runs. `PostgresStepStore` uses the `sernia_sweep` table prefix,
records the conversation ID in metadata and retains up to two snapshots per
run. Check the conversation, delivery hold and provider history before
retrying any effect. Stored steps never trigger automatic replay.

### Fixed external reminders

The agent can call `list_message_templates` / `send_templated_message` to send exact,
code-owned reminders without HITL. SMS, email and dual delivery are supported.
Scheduled Checks uses Quo dates for a 50-day team review and a 21-day individual
USPS text. The template validates fresh contacts. General send tools retain approval gates. See [fixed-message policy](messaging/README.md).

SMS reply delivery and current Quo group-history support are documented in
[tools/README.md](tools/README.md#automatic-sms-replies) and
[triggers/README.md](triggers/README.md#sms-delivery-reliability-september-2026).
