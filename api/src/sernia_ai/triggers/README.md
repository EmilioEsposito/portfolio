# Triggers

Event-driven background processing for the Sernia AI general agent. Triggers run the agent outside of an HTTP request context — no Clerk user, no streaming — and create web chat conversations when human attention is needed.

## Signed agent messages

The optional [Sernia Relay client](../agent_messaging/README.md) accepts signed
notifications. With automated runs enabled, a matching final answer goes back
to the original team chat without running the agent. Unmatched final messages
are filed separately. A new request gets its own conversation and can draft a
reply using the request and any linked board thread. Only verified
same-owner pairs can use long-term memory for the draft. The drafter has no
tools. Sharing requires team approval. A team member can instead decline the
draft and ask privately for a revision on the original request. The reply card
shows whether Relay also needs owner review. Setup checks still run when automatic
drafting is disabled.

## SMS Handling

The OpenPhone webhook routes inbound SMS based on which phone number received the message:

| Phone Number | Handler | Purpose |
|-------------|---------|---------|
| AI's direct line (`QUO_SERNIA_AI_PHONE_ID`) | `ai_sms_event_trigger.py` | Direct conversation — AI responds natively via SMS |
| Shared team number | Twilio escalation only | `analyze_for_twilio_escalation()` — no AI agent run |

> **Note:** The team SMS event trigger (`team_sms_event_trigger.py`) was removed — it fired too many agent runs (214 events) for marginal value. Team SMS ClickUp task creation will be folded into the scheduled check at a later date.

### Webhook Routing

```mermaid
flowchart TD
    WH["open_phone/routes.webhook()"] --> CHECK{Which phone<br/>received it?}

    CHECK -->|"to: shared team number"| CIRC{"from: AI phone?<br/>(circular guard)"}
    CIRC -->|Yes| SKIP_C["Skip (AI→team notification)"]
    CIRC -->|No| EMOJI{"Starts with<br/>emoji?"}
    EMOJI -->|Yes| SKIP["Skip (text reaction)"]
    EMOJI -->|No| TWILIO["escalate.analyze_for_twilio_escalation()"]

    CHECK -->|"to: AI phone number<br/>(QUO_SERNIA_AI_PHONE_ID)"| AI_SMS["ai_sms_event_trigger.handle_ai_sms_event()"]

    CHECK -->|"Other"| LOG["Log: AI Assessment Skipped"]

    WH --> DB["Save event to DB<br/>(always, regardless of routing)"]
```

## AI SMS Event Trigger Flow

The AI SMS event trigger treats the SMS thread as a direct conversation. Only internal contacts (Sernia Capital LLC) are allowed. A contact with role `Lead` never qualifies, even if the company matches. The agent responds natively via SMS.

### Group Threads

A `message.received` on the AI line whose webhook `to` field contains recipients **besides the AI's own number** is a **group text** (`_extract_group_participants` — the AI's E.164 number comes from the process-cached `open_phone.service.get_ai_phone_number()`; if that lookup fails, the trigger safely falls back to 1:1 handling). Group messages take a parallel path (`_handle_group_sms`) that differs from the 1:1 flow in four ways:

1. **Gate** — *every* human participant (sender + other recipients) must be an internal contact. One external/unknown member and the whole event is silently ignored.
2. **Conversation key** — `ai_sms_group_{CN...}` (the Quo conversation ID), so all group members share **one** AI conversation, instead of the sender's personal `ai_sms_from_{digits}`.
3. **History** — reconstructed from the local `open_phone_events` webhook table (the only source of full group history — OpenPhone's API can't list group messages by participant filter), merged with DB history. Inbound turns are prefixed `[Sender Name]:` so the agent can tell members apart; the same prefix format is used for the live prompt so text-dedup in the merge works. The current message is excluded from reconstruction (the webhook saves it to the events table *before* the background task runs) since it becomes the run's prompt.
4. **Reply** — sent to **all** human participants in one API call (`to` array), landing in the same group thread. Post-approval replies do the same: `conversation_handler.approve_general_conversation()` reads the conversation's `trigger_group_participants` metadata into `deps.sms_reply_recipients`, and the shared pipeline replies to the group instead of 1:1.

`send_sms`'s hidden-context seeding for group sends targets the same `ai_sms_group_{CN...}` conversation (looked up via `_find_group_conversation` after the send), so the agent has the context when any member replies.

### History Loading

The trigger always fetches from **both** sources and merges them:

1. **DB history** — `get_conversation_messages()` preserves full tool call context from prior agent runs
2. **Quo SMS thread** — `_fetch_sms_thread()` via `GET /v1/messages` captures messages sent from any conversation (e.g. web chat tool calls, context-seeded messages)

`_merge_sms_into_history()` deduplicates by text content — any SMS messages whose text is missing from DB history are prepended. After merging, `_trim_sms_history()` reduces the history to the last `SMS_HISTORY_MIN_DAYS` days or last `SMS_HISTORY_MIN_MESSAGES` user exchanges, whichever window goes further back. This significantly reduces token usage for long-running SMS conversations. When history is trimmed, a system hint tells the agent how many messages were omitted and which tools to use for earlier context (`db_get_contact_sms_history`, `db_search_sms_history`). If both sources return empty (e.g. Quo API hasn't indexed recent messages yet), a hint is injected telling the agent to use `db_get_contact_sms_history`.

```mermaid
flowchart TD
    IN["ai_sms_event_trigger.handle_ai_sms_event()"] --> VALIDATE{"from_number and<br/>message_text present?"}
    VALIDATE -->|No| SKIP["Skip event"]
    VALIDATE -->|Yes| ENABLED{"is_sernia_ai_enabled()?"}
    ENABLED -->|No| SKIP2a["Skip (disabled)"]
    ENABLED -->|Yes| RATE{"ai_sms_event_trigger._is_ai_sms_rate_limited()<br/>(10 per 10 min sliding window)"}
    RATE -->|Yes| SKIP2["Skip (rate limited)"]
    RATE -->|No| CONTACT["ai_sms_event_trigger._verify_internal_contact()<br/>Quo API lookup"]

    CONTACT --> GATE{"Sernia Capital<br/>LLC contact?"}
    GATE -->|No| IGNORE["Silently ignore<br/>(external/unknown)"]
    GATE -->|Yes| GROUP{"Group message?<br/>(to has recipients<br/>besides AI line)"}
    GROUP -->|Yes| GGATE{"ALL participants<br/>internal?"}
    GGATE -->|No| GIGNORE["Silently ignore"]
    GGATE -->|Yes| GFLOW["_handle_group_sms():<br/>conv_id ai_sms_group_{CN},<br/>history from open_phone_events,<br/>reply to ALL participants"]
    GROUP -->|No| CONV_ID["Derive conv_id:<br/>ai_sms_from_{digits}"]

    CONV_ID --> FETCH["Fetch both sources in parallel"]
    FETCH --> DB["DB: get_conversation_messages()"]
    FETCH --> QUO["Quo: _fetch_sms_thread()<br/>GET /v1/messages (last 20)"]
    DB --> MERGE["_merge_sms_into_history()<br/>(dedup by text content)"]
    QUO --> MERGE

    MERGE --> TRIM["_trim_sms_history()<br/>(last 3 days or last 3 exchanges)"]
    TRIM --> AGENT["runs.run_and_finalize()<br/>modality=sms"]

    AGENT --> SAVE["Save conversation<br/>(modality=sms, upsert)"]
    SAVE --> RESULT{"Pending<br/>approvals?"}
    RESULT -->|Yes| HITL["Send SMS approval prompt and web push"]
    RESULT -->|No| CHECK{"NoAction?"}
    CHECK -->|Yes| LOG["Log reason, no SMS reply"]
    CHECK -->|No| REPLY["runs.send_sms_reply()"]
```

### Post-Approval SMS Reply

A paused SMS run texts the thread with a review link. For one fully displayed action in Emilio’s direct thread, the prompt also accepts exactly `Y` or `Yes` (case-insensitive). The signed inbound webhook must directly answer that specific outgoing prompt in Quo. The stored contact with slug `emilio` identifies the authorized phone. Groups, batches, longer actions and older pauses use the web approval card. Other replies repeat the prompt and preserve the pause. SMS and web decisions claim the same pending calls before execution.

An internal Quo contact can grant access to this trigger. Both clients ask
for approval before creating one. Updates and deletions require review too.
The sender and every other participant must resolve against a fresh Quo
directory. A lead or a number shared with another contact cannot grant
staff authority. Legacy imports cannot write protected contacts.

Web and SMS reviewers compete for a single decision on the entire pending
batch. The server permits message edits only. A changed recipient, contact,
task or partial batch requires a fresh review. While a decision is in progress,
a web turn or deletion cannot replace the conversation. A resume has 15 minutes
to run, with one extra minute for persistence. If interrupted, check the
provider before doing anything else. After expiry, deny all to close the old
batch. Approving the same batch again is blocked.

When a team member approves an action in web chat for an AI SMS conversation, the approval endpoint detects `modality="sms"` and sends the agent's result back via SMS:

```mermaid
sequenceDiagram
    participant User as Team Member
    participant Web as Web Chat
    participant API as agent_conversations.routes.approve_conversation()
    participant SMS as OpenPhone SMS

    User->>Web: Approve tool call
    Web->>API: POST /conversation/{id}/approve
    API->>API: Resume agent, execute tool
    API->>API: runs.finalize_run() saves the result
    API->>API: deps.sms_reply_recipients set?
    API->>SMS: runs.send_sms_reply()
    API->>Web: Return result (tool outputs + agent text)
```

## Zillow Email Event Trigger Flow

The dedicated agent owns its [queue and recovery guide](../../zillow_leads/QUEUE.md).
This directory retains only `zillow_email_event_trigger.py`, an import shim for
APScheduler jobs persisted before the package move. New code imports
`api.src.zillow_leads.queue`.

## Scheduled Trigger Flow

A single scheduled job via APScheduler in `scheduled_triggers.py`:

| Job | Interval | Scope |
|-----|----------|-------|
| `run_scheduled_checks()` | Configurable (default: Mon–Fri at 8am, 11am, 2pm, 5pm ET) | Check lease dates, then run the inbox agent with the `scheduled-checks` skill |

The schedule is configurable via the general-agent Settings page (`/team/settings`) or the `schedule_config` key in `app_settings`. The DB-backed config stores `days_of_week` (0=Mon … 6=Sun) and `hours` (ET, 24-hour). Changes take effect immediately — the APScheduler job is re-registered on save. Setting either list to empty unregisters the job entirely (no scheduled checks).

After the production, enablement and cooldown checks, the runner processes
[Quo lease reminders](../messaging/README.md#scheduled-lease-review-and-resident-texts)
in code. The inbox review still follows the private `scheduled-checks` skill,
including physical move-out inspections. Failure in one step must not lead to
duplicate sends by the other.

Uses `background_agent_runner.run_agent_for_trigger()` with the silent/alert pattern. When the agent uses the `NoAction` structured output, the shared pipeline persists the conversation but delivers nothing.

### Scheduled inbox approvals

The server checks the effect of each action. An email, task or transcript can
supply evidence without granting permission. This applies to resumed runs too.

- Emergency escalations go immediately to the configured staff, including
  overnight. The dispatcher owns recipient selection, cooldowns and receipts.
- Direct and queued texts to verified staff and email addressed entirely to
  the internal domain are automatic. Mixed SMS groups are blocked. Any
  external email recipient requires review. The separate lease job owns
  the automatic USPS reminder. It ignores pending drafts. Approving an older
  personalized reminder [checks for duplicate delivery](../messaging/README.md#scheduled-lease-review-and-resident-texts)
  before the SMS leaves the shared line.
- Internal calendar creation leaves existing events alone. New external
  contacts and new Gmail drafts are allowed. Unattended draft replacement
  requires the same mailbox, draft and Gmail message version as the last
  scheduled save. A changed or unverified draft needs approval.
- Reads, sourced observations and conversation-local analysis are allowed.
  Hidden SMS context from a check is replaced with a fixed description.
- The agent can maintain Quo tasks and tasks in the configured Team Tasks
  lists, including completion, dates and supported field values. ClickUp
  updates check live list membership and public sharing. Assignment changes
  check staff membership. Unsupported changes, unverified scope and work
  beyond ten distinct tasks per run require review.

Before an automatic ClickUp or Quo task creation, the server checks the supplied
Gmail message ID or Quo activity ID against records ingested in the last 36
hours. It reserves one attempt per item across both providers in
`auto_approved_sends`. A linked Quo activity must match that source. A
different title, a later check or a missing checkpoint cannot renew the
reservation. Missing, older, ambiguous or already attempted items wait for
review. Check the task board before approving a retry, including after a
provider timeout. Distinct source messages about one issue still need the
skill's normal duplicate checks.

Review is required for free-form external delivery, external invitations,
deletions, cancellations, changes to team access and unknown actions. Unattended runs
cannot publish policies or playbooks. Pending actions appear in the team's
approvals queue. Approving one action does not authorize new actions requested
when the check continues.

### Scan progress and delivery

With private knowledge enabled, `scheduled_check_status` reads the prior
completed scan and recent attempts from Postgres. The scheduler initializes
the expected sources from the private import. Only provider adapters can
confirm coverage of those sources. Gmail scans overlap the previous scan and
extend across missed checks. The task reply timestamp comes from an inbound
message on the configured Quo thread. Partial results do not certify coverage.
The server writes `scheduled_check_scans` after saving the conversation.
Waiting for approval stages the original scan time until the check resumes.

For a scheduled text or email, supply the same `scheduled_item_key` for a
business item across runs. The server reserves the item in
`scheduled_check_attempts` before any automatic dispatch. Reviewed actions
reserve a pending hold and switch to uncertain when approved. Automatic
actions reserve directly in the uncertain state. A provider receipt moves it to accepted. A scheduled job
records a queue entry only. Neither indicates that a person received a message.
Reconcile uncertain, queued or stranded pending entries against the original
conversation, job and provider before releasing any hold. A different item
key can produce a second delivery. Check existing attempts first.

The server sets the policy on the scheduled run and restores it from the
claimed approval. A new human chat turn follows the usual tool rules.
The independent emergency dispatcher, fixed lease reminders, and Zillow
agent keep their own delivery rules.

## Universal Kill Switch (`is_sernia_ai_enabled`)

The `triggers_enabled` app setting in the DB acts as a universal kill switch for all **automated** agent runs. It prevents triggers from firing in lower environments (dev, PR envs) where webhooks or schedulers might still deliver events.

| Path | Gated? | Why |
|------|--------|-----|
| AI SMS event trigger | Yes | Automated — webhook-driven |
| Zillow email queue | Yes | Automated — nothing is queued and the worker does nothing while disabled |
| Scheduled checks | Yes | Automated — scheduler-driven (email + SMS inbox checks) |
| Web chat (`/chat`) | **No** | User-initiated, intentional |
| HITL approvals (`/approve`) | **No** | User-initiated, write actions already behind HITL |

**Default**: Enabled on production, disabled elsewhere. Non-production environments (dev, PR envs) are **hard-gated off** — the DB `triggers_enabled` row is ignored and the function always returns False. This is important because Neon PR branches inherit the parent DB's rows, so the `triggers_enabled` value in a PR env reflects production's intent, not the PR's. On production, the DB row acts as the runtime kill switch: missing row = enabled, explicit `false` = disabled.

The admin settings GET endpoint mirrors the same behavior — on non-production it returns `triggers_enabled: false` and `schedule_config: {days_of_week: [], hours: []}` regardless of what the DB contains. The `model_config` row is **not** hard-gated off on non-prod — PR envs should run whichever model production has configured so trigger behavior stays representative.

The scheduled-checks job itself is only registered on production and only when both `days_of_week` and `hours` are non-empty. Empty lists (or any non-production env) remove the job entirely.

**Implementation**: `is_sernia_ai_enabled()` in `utils/automation.py` — shared by `background_agent_runner.py` and `ai_sms_event_trigger.py`. Job registration in `scheduled_triggers._apply_schedule()`.

## Rate Limiting

### Background agent runner

Shared in-memory rate limiter in `background_agent_runner.py`:

- **Cooldown**: 2 minutes per key (the Zillow queue does not go through this limiter; its debounce window and one-run-per-thread claim are its throttle)
- **Key format**: `{trigger_source}:{rate_limit_key}` (e.g., `ai_sms:+14155550100`)
- **Scope**: Per-process, resets on restart
- **Behavior**: First call within window proceeds, subsequent calls are logged and skipped

### AI SMS event trigger

Separate sliding-window rate limiter in `ai_sms_event_trigger.py`:

- **Window**: 10 minutes
- **Max calls**: 10 per phone number per window
- **Scope**: Per-process, resets on restart
- **Behavior**: Allows burst traffic up to the limit, then blocks until older timestamps fall outside the window

## Files

| File | Purpose |
|------|---------|
| `background_agent_runner.py` | Trigger gate: triggers-enabled check, rate limiting, deps; then hands the run to the shared pipeline (`../runs.py`) |
| `../runs.py` | General-agent run pipeline used by its entry points: agent run, workspace sync, save, `NoAction` handling, HITL approval push (`notify_pending_approval` only for triggers — generic completion alerts removed), SMS reply |
| `zillow_email_event_trigger.py` | Compatibility import for persisted APScheduler jobs; implementation lives in [`zillow_leads/queue.py`](../../zillow_leads/queue.py) |
| `ai_sms_event_trigger.py` | AI SMS event trigger: contact gate, history loading/bootstrap, then `run_and_finalize` with `modality="sms"` (the pipeline sends the SMS reply). Group messages (`to` beyond the AI line) run `_handle_group_sms`: all-internal gate, `ai_sms_group_{CN}` conversation, verified API history with webhook fallback, reply to all participants |
| `scheduled_triggers.py` | Single scheduled trigger + APScheduler registration: `run_scheduled_checks()` |

## Config

Trigger identities live in `agent_conversations/identity.py`; general-agent
phone and scheduling constants live in `sernia_ai/config.py`.

| Constant | Purpose |
|----------|---------|
| `TRIGGER_BOT_ID` | `"system:sernia-ai"` — clerk_user_id for agent-initiated conversations |
| `TRIGGER_BOT_NAME` | `"Sernia AI (Trigger)"` — display name |
| `QUO_SERNIA_AI_PHONE_ID` | AI's phone line (used for SMS replies and team notifications) |
| `QUO_INTERNAL_COMPANY` | `"Sernia Capital LLC"` — gate for AI SMS contact verification |
| `SMS_CONVERSATION_MAX_MESSAGES` | Max messages to fetch from OpenPhone for SMS conversation bootstrap (20) |
| `SMS_HISTORY_MIN_DAYS` | History trimming: minimum days of history to keep (3) |
| `SMS_HISTORY_MIN_MESSAGES` | History trimming: minimum user-message turns to keep (3) |
| `DEFAULT_SCHEDULE_DAYS_OF_WEEK` | Default days (Mon–Fri) — overridden by `schedule_config` DB setting |
| `DEFAULT_SCHEDULE_HOURS` | Default hours (`[8,11,14,17]` ET) — overridden by `schedule_config` DB setting |
| `EMILIO_CONTACT_SLUG` | `"emilio"` — contact slug used to look up Emilio's `clerk_user_id` from DB (contacts → users join) |

### Fixed reminder tool availability

Triggered runs can use `list_message_templates` / `send_templated_message` for
code-approved reminders without modifying any approval-bypass dependency flags.
The scheduled job already handles routine lease reminders. See
[usage, eligibility, and retry limits](../messaging/README.md).

### SMS delivery reliability (September 2026)

Webhook routing enqueues effects only after the unique event row commits; a replay
or concurrent duplicate returns without scheduling another run. SMS turns within
the same process are serialized by Quo conversation ID through final delivery,
preventing a second inbound text from loading the first run's unfinished history.
The process lock is not a distributed queue or a durable retry mechanism.

Only the final response sends to `sms_reply_recipients` (including approval resumes).
Group bootstrap reads the current Quo group messages API, validates conversation IDs,
and falls back to webhook history. See [Quo tool behavior](../tools/README.md).
