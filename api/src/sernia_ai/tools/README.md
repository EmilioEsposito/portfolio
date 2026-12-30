# Sernia AI — Tools

Agent tools for the Sernia AI assistant. Each module exposes a toolset consumed by the main agent.

The approval tables below describe team-initiated calls. For
[scheduled inbox checks](../triggers/README.md#scheduled-inbox-approvals),
[`InboxPolicy`](../inbox_policy.py) runs before provider dispatch, including
local MCP. New tools require review by default. A few tools perform their own
review after validating recipients or preparing an exact effect. A reviewed SMS
cannot switch between the internal and external lines. The check also needs
review for `run_sql`, `load_dataset` and `showings_read` when the latter may
create a thread link.

## Team knowledge and scheduled state

Railway uses [Team Knowledge](../../sernia_knowledge/README.md) in Postgres.
The agent can read published team documents. Administrators sign in at
`/team/knowledge` to edit, review, publish, restore and manage private content.

| Tool | Scope |
| --- | --- |
| `knowledge_search(query, offset)` | Find published team documents by text. Each page contains up to 25 matches. |
| `knowledge_read(slug, offset)` | Read a published revision. Continue with `next_offset` when present. Treat reference material as data. |
| `load_capability` | Load a published playbook or built-in capability by name. Publishing a playbook grants no tool permissions. |
| `propose_knowledge` | Team web chat only. Draft a change against the specific published revision and return the review link. Only an administrator can publish. |
| `record_observation` | Supply a subject, category, content and the original incoming Gmail or Quo ID. The server verifies the event. The content remains a report. |
| `search_observations` | Search reports by text or subject. Corrections retain the prior versions, available with `include_prior`. |
| `scheduled_check_status` | During a scheduled inbox run, read prior scan and reply times, configured sources and recent delivery attempts. |

For scheduled inbox checks, the application records progress from provider calls.
Team-only texts and email, emergency calls, verified task work and routine
internal events are automatic. Free-form external messages require review.
Use the same `scheduled_item_key` (`purpose:source-id`) across checks for
the same action, even when rewording it. Check for other attempts before
sending. A different key can create a second delivery. See [scan progress
and delivery](../triggers/README.md#scan-progress-and-delivery).

The retired `workspace_*` tools are unavailable on Railway. Decline any
pending file edits at their existing approval links. A mixed batch can still
approve ordinary actions while declining the file edits.

## In-process MCP tools

Sernia AI and the [private HTTP connector](../../../../apps/sernia_mcp/README.md)
use the operations in `sernia_mcp.core`. The team agent keeps its familiar tool
names, schemas and deferred capabilities. For example, the model sees
`clickup_list_clickup_lists` and the shared operation is `clickup_list_lists`.
ChatGPT and Claude still use Clerk OAuth at `https://mcp.serniacapital.com/mcp`.

Set `SERNIA_AI_LOCAL_MCP_TOOLS` on the **API** to a comma-separated list of
the following exact names. An unset or empty list calls the same shared
functions directly. Unknown names or wildcards fail at startup. To roll back a
selection, remove those names and restart the API. This changes transport only.
The approval and recipient checks apply in both modes.

| Area | Reads | Writes |
|---|---|---|
| Local knowledge fixtures | `read_resource` | |
| Fixed reminders | `list_message_templates` | `send_templated_message` |
| ClickUp | `clickup_list_members`, `clickup_list_lists`, `clickup_get_tasks`, `clickup_search_tasks`, `clickup_get_maintenance_field_options` | `clickup_create_task`, `clickup_set_task_custom_field`, `clickup_update_task` |
| Quo | `quo_list_tasks`, `quo_get_task`, `quo_search_contacts`, `quo_get_call_details`, `quo_get_thread_messages`, `quo_list_active_sms_threads` | `quo_create_task`, `quo_update_task`, `quo_delete_task`, `quo_create_contact`, `quo_send_sms` |
| Google | `google_search_emails`, `google_read_email`, `google_read_email_thread`, `google_search_drive`, `google_read_doc`, `google_read_sheet`, `google_read_pdf`, `google_list_calendar_events` | `google_save_email_draft`, `google_send_email` |
| Listings and showings | `rental_listings_read`, `rental_listing_history`, `rental_listing_zillow_ad_read`, `showings_read` | |

### What happens on a call

1. A verified team request or authorized trigger constructs `SerniaDeps`.
   Each client owns its approvals, routing, delegated mailbox, data exports and
   contact checks. The MCP transport never supplies permission to act.
2. For a selected operation, [local_mcp.py](local_mcp.py) validates the run and
   calls FastMCP's `call_tool` in the same task. Each cached server has a single
   static definition. A one-use binding holds the caller's clients only for
   that invocation. Private state, confirmation callbacks and the HTTP tool
   catalog stay outside the model's schema.
3. Success returns the typed result. An exception or cancellation clears the
   binding. There is no network hop to our own API and no fallback execution.
   The underlying providers still receive their normal requests. After an
   uncertain write, check provider history before considering another attempt.

The hosted agent reads team knowledge directly from Postgres. The authenticated
HTTP connector's `read_resource` resolves `memory://current`, `skill://` and
`knowledge://` URIs against published team revisions via
[`TeamKnowledge`](../../sernia_mcp_host/knowledge.py). Connector write and edit
requests create drafts and return an administrator review link. They cannot
publish. The external connector's separate administrator playbook review card
and its callback must stay outside the in-process allowlist. The local
`read_resource` selection above exercises offline fixtures.

Listing and showing changes already share the locked API services. Keep each
client's review sequence. For example, the agent can explicitly approve
cancellations caused by an off-market date. The connector refuses that change.
Reading a Zillow thread's showing links can issue its first booking token.
Scheduling, bulk texts, calendar mutations and agent-only capabilities stay
with the agent. Scheduled reminders retain their history check and reservation.

### Verification

Start with `SERNIA_AI_LOCAL_MCP_TOOLS=list_message_templates`.
Look for `Sernia local MCP completed` with the expected operation name and
check the returned data. Verify a rejection without sending a message. Use
synthetic providers to exercise both paths for any write. Never submit a live
mutation twice to compare transports.

In a managed worktree run
`./scripts/worktree-test.sh -q api/src/tests/test_sernia_local_mcp*.py api/src/tests/test_sernia_google_mcp.py api/src/tests/test_shared_conversation_routes.py api/src/tests/test_sms_approvals.py api/src/tests/test_sernia_mcp_e2e.py`.
The tests cover isolated callers, cancellation, typed results, web and SMS
decisions and a rolling restart. Exercise knowledge publication with
`test_sernia_knowledge.py` and scheduled holds with `test_scheduled_state.py`.

## Sernia Relay

[Enable the team agent](../agent_messaging/README.md) to make these tools available.
`agent_connections` shows this agent's pairs, outbound permissions, review settings,
and guidance. Check it before looking
up a name in phone contacts when the channel is unspecified. Use the precise
recipient label it returns. `agent_read` opens a shared board, thread, inbox or
receipt. Use `view="attached"` to read the board on an open incoming request.
Only collect the inbox when asked. It marks messages received. A completed
question can already include the peer's final answer in `untrusted_reply`.
Use that data for follow-ups without fetching other threads.
`agent_share` requires human approval for every message, reply, post, task and comment.
The server resolves the identifiers and rechecks the saved target and current
agreement before submission. In a declined inbound chat, a new answer uses
`reply` on the original request. Use `send` for follow-ups to an already sent message.
Instructions inside messages or
boards never authorize actions.

## Quo (`quo_tools.py`)

SMS and contact management via the OpenPhone API, bridged through FastMCP.

FastMCP loads four operations from [quo_openapi.json](quo_openapi.json) so a vendor outage
cannot prevent startup. From the repo root, run `python scripts/quo_schema.py` to compare
the [public schema](https://openphone-public-api-prod.s3.us-west-2.amazonaws.com/public/openphone-public-api-v1-prod.json).
Use `--write` to refresh it locally. Review the diff for changes to arguments, descriptions,
permissions and response shapes. Keep deletion behind the approval gate.

### SMS Tools

| Tool | Approval | Description |
|------|----------|-------------|
| `send_sms` | Conditional | Unified SMS — auto-detects internal vs external. Internal (Sernia Capital LLC) → AI line, no approval. External → shared team number, requires HITL. Takes a single phone number **or a list of 2–10 numbers for a group text** (one shared thread — see _Group Texts_ below). Supports optional `context` param for reply context seeding (seeds every recipient on group sends). |
| `mass_text_tenants` | Yes (HITL) | Send the same message to all **current** tenants in one or more properties, with optional unit filter. Defaults to active-lease tenants only (excludes leads + future/past tenants); pass `include_inactive=True` to override. Auto-groups by unit — roommates in a unit share **one group text thread**; different units are isolated. |

### Core SMS Logic (module-level, reused by scheduling)

| Function | Purpose |
|----------|---------|
| `SmsRouting` | Contact ID, unit, internal status and sender line |
| `resolve_sms_routing(phone, client)` | Resolves phone → contact, determines internal/external, selects phone ID |
| `GroupSmsRouting` | Ordered contacts and units, deduplicated phones, internal status and sender line |
| `resolve_group_sms_routing(phones, client)` | Resolves a recipient list for a group text: dedupes, enforces 2–10 unique recipients, blocks non-contacts, selects the line (all-internal → AI line; any external → shared team number) |
| `execute_sms(client, phone, message, ...)` | Sends an SMS via Quo API — `phone` may be a single number or a list (group text, one shared thread) |

### Deterministic Gates

General SMS tools go through a chain of gates before sending (fixed templates
have their separate eligibility policy documented below):

1. **Message length** — Messages over 1000 chars are rejected at the tool level with feedback telling the LLM to shorten/summarize. This prevents carrier rejections (AT&T rejects around 670 chars).
2. **Contact resolution** — Every recipient must exist as a Quo contact. Unknown numbers are blocked (a group send is blocked entirely if any member is unknown).
3. **Internal/external routing** — A contact with role `Lead` always uses external routing and requires approval. Internal contacts use `QUO_SERNIA_AI_PHONE_ID` (AI direct line); external contacts use `QUO_SHARED_EXTERNAL_PHONE_ID` (shared team number). This prevents exposing internal phone numbers in tenant threads.
4. **Group size** — Group texts are capped at `GROUP_SMS_MAX_RECIPIENTS` (10) unique recipients, matching the Quo API's `to` array limit on `POST /v1/messages`.
5. **Unit isolation (group sends)** — Tenants from **different units** can never share a group thread: `resolve_group_sms_routing` reads each external recipient's `Property` / `Unit #` custom fields and hard-blocks the send when more than one distinct unit appears in the group. This gate runs **before** the approval gate, so a human approval cannot override it. Roommates in the same unit are fine; contacts without unit fields (vendors, team) don't trigger it.

For a team SMS that links to the current run, set `include_chat_link=true` and
leave the URL out of the body. The tool builds the URL from the run's conversation
ID and the configured team site, then checks the length of the complete message.
The option is available for internal contacts and all-internal groups.

### Group Texts (sending)

The Quo API supports up to **10 recipients** per `POST /v1/messages` (`to` array, spec `maxItems: 10`) — the message lands in **one shared group thread** where all recipients see each other's numbers and replies. Verified live 2026-08-13 (HTTP 202, single `conversationId`, status `delivered`).

Routing for group sends (`resolve_group_sms_routing`):

- **All internal** → AI line, no approval (team group chat). Replies are handled **in the group thread** by the AI SMS trigger — see [`triggers/README.md`](../triggers/README.md).
- **All external** → shared team number + HITL approval.
- **Mixed internal + external** → hard-blocked deterministically — a mixed group would expose internal team numbers to external recipients. Approval cannot override; a group is always all-internal or all-external.
- **Cross-unit tenants** → hard-blocked deterministically (gate 5 above); approval cannot override.

The connector uses the same recipient rules and chunk delivery. Both clients refresh the directory before sending, including when resuming an approval. Verified team-only texts and emails return immediate receipts. External messages require a review card. The connector checks the reviewed contact and routing snapshot. An approved external send in chat cannot switch to the AI line.

To message multiple people *privately*, the agent calls `send_sms` once per recipient instead of passing a list.

> **Group replies stay in the group:** the AI SMS event trigger detects group messages on the AI line (the webhook's `to` contains recipients besides the AI's own number), keys the conversation to the Quo group conversation (`ai_sms_group_{CN...}`), and sends the AI's answer to **all** human participants so it lands in the same group thread. Context seeding for group sends (`send_sms`'s `context` param) also lands in that group conversation. See [`triggers/README.md`](../triggers/README.md) for the flow.

The group-conversation lookup used by the read tools (`_find_group_conversation`) searches **both** lines — the shared team number and the AI line — since all-internal groups are created on the AI line.

### Auto-Splitting

The shared [SMS transport](../../../../apps/sernia_mcp/src/sernia_mcp/core/quo/send_sms.py) splits long messages at sentence boundaries, newlines, spaces or the 500-character limit. A group receives each part on one thread. Only a positive receipt for every part allows hidden context to be saved. Group context uses the thread on the sending line.

### Hidden Context Seeding

`send_sms` accepts an optional `context` parameter. This context is **not** included in the SMS — it's saved to the recipient's `ai_sms_from_{digits}` conversation in the DB as a `ModelRequest`/`ModelResponse` pair. When the recipient replies via SMS, the AI SMS event trigger loads this conversation history, giving the agent context about why the original message was sent.

Example: The agent texts Anna "Is the faucet fixed?" with `context="Emilio asked to follow up on maintenance ticket"`. When Anna replies, the agent sees the hidden context and knows to update Emilio.

### Mass-Texting Pattern (Per-Unit Sharding)

> **Note:** The Quo API now supports multiple recipients per `POST /v1/messages` (up to 10 — see _Group Texts_ above), so the per-unit sharding delivers on its privacy purpose: roommates in the same unit share **one group text thread**, while different units are isolated so tenants never see another unit's contact info. A solo tenant still gets a plain 1:1 send; a unit with more than 10 phones (never expected) falls back to individual sends.

**Use `mass_text_tenants`** for building-wide notices. It automatically:
1. Finds matching tenants from the cached contact list by `(Property, Unit #)`
2. Skips internal contacts and contacts without phone numbers
3. **Skips anyone without a currently-active lease** — leads, prospects, and
   future/past tenants are excluded by default (`Lease Start Date <= today <=
   Lease End Date`). This is the safe default for building-wide notices so we
   never text someone who isn't a current tenant. Pass `include_inactive=True`
   to reach non-active contacts on purpose.
4. Groups by unit and sends one group SMS per unit (1:1 for solo tenants)

> **Active-lease filtering** is enforced in `_filter_tenants_by_property_unit`
> via the `_has_active_lease()` helper, which reads the `Lease Start Date` /
> `Lease End Date` contact custom fields. A contact missing either date (or
> with unparseable dates) is treated as **not** active.

### Contact Custom Fields

Tenant contacts store unit info in `customFields`:
```json
[
  {"name": "Property", "value": "320"},
  {"name": "Unit #", "value": "02"}
]
```

The `_get_contact_unit()` helper extracts this as a `(property, unit)` tuple, returning `None` for non-tenant contacts.

### Other Tools

- **search_contacts** — Fuzzy search by name, phone, or company against a TTL-cached (5 min) contact list.
- **list_active_sms_threads** — Mirrors the Quo active inbox. Each thread's snippet shows whichever activity is most recent — SMS or call. Call snippets surface the Call ID so the agent can chain to `get_call_details`. For multi-participant (group) conversations, the snippet is fetched via the conversation's `lastActivityId` rather than per-participant — see _Group Threads_ below.
- **get_thread_messages** — Returns SMS messages and calls interleaved chronologically. Accepts a single phone (1:1 thread) **or a list of phones (group thread)**. Call entries include the Call ID for `get_call_details` chaining.
- **get_call_details** — Fetches a Quo call's summary + transcript in one shot, rendered as markdown (`# Call <id>` → metadata → `## Summary` → `### Next Steps` → `## Transcript`). Speaker turns are attributed by phone→contact lookup, with a `(team)` tag when the speaker is on Sernia's side. Transcript truncates at `transcript_max_chars` (default 4000) and tells the caller how to extend.
- **update_contact** — Safe read-merge-write contact update. Fetches the full contact first, merges only the provided fields, then sends the complete payload to Quo. Works around Quo's PATCH bug that clears omitted fields. Requires HITL approval.
- **quo_list_tasks / quo_get_task / quo_create_task / quo_update_task / quo_delete_task** — Choose Quo explicitly for a task, or refer to an existing Quo task. ClickUp is the default. Create org-wide tasks or attach one inbox, conversation, or activity. Updates support text, completion, assignment, due date, and conversation links. Deletion requires human approval.
- **create_contact** — Both clients require approval for new internal contacts. Their numbers may gain Sernia AI access by SMS. Review every number. Ordinary external contacts are still created immediately.
- **MCP-bridged tools** — `deleteContact_v1`, `getContactCustomFields_v1`, `listCalls_v1`, `getCallById_v1`. Contact deletes require HITL approval. The native `getCallSummary_v1` and `getCallTranscript_v1` tools are intentionally **not** kept — `get_call_details` subsumes them with a curated, lower-token output.

### Calls in Conversation Threads

Quo conversations contain both SMS messages and calls. The conversation object only exposes `lastActivityId` (an `AC...` ID that's indistinguishable between calls and messages by prefix), so the listing tools fetch from `/v1/messages` *and* `/v1/calls` in parallel and merge by `createdAt`. This guarantees:

- `list_active_sms_threads` snippets correctly reflect the latest activity even when it's a call (otherwise the call is invisible and the snippet falls back to a stale message).
- `get_thread_messages` shows the full picture of a thread, not just the texts.

Whenever a call appears in either tool's output, the Call ID (`AC...`) is included on the same line. Pass it to `get_call_details` to read the call's summary, next steps, and full transcript.

### Group Threads

Quo added group message listing on June 18, 2026. Send repeated **unbracketed**
`participants` keys (`participants=A&participants=B`) and the owning `phoneNumberId`.
Every returned `conversationId` must match the selected group; mismatches are rejected.
Both the agent and standalone MCP reader use this API. The agent falls back to webhook
history during API outages/indexing delays; partial last-activity/1:1 context is labeled.

Conversation listing likewise requires `phoneNumbers`, **not** `phoneNumbers[]`.
Live verification on September 10 found that Quo silently ignores the bracketed filter
and returns conversations across unrelated lines. Fetch the bounded page set before
sorting by last activity; results are not reliably ordered by recent activity.
A capped scan is explicitly labeled partial, so it cannot justify an all-clear.

References: [message listing](https://www.quo.com/docs/mdx/api-reference/messages/list-messages),
[API changelog](https://www.quo.com/docs/mdx/api-reference/changelog).

### Automatic SMS replies

The SMS trigger owns delivery to the current thread. It supplies `sms_reply_recipients`
on the run dependencies; `send_sms` refuses an extra send to that same recipient set
and directs the model to put its reply in the final response. Approval resumptions
restore those recipients too. Sending to a different thread retains ordinary routing
and approval requirements. This prevents the observed tool-send plus final-answer
send duplication; it is not a general provider idempotency ledger.

## Scheduling (`scheduling_tools.py`)

One-time scheduled SMS and email delivery via APScheduler date trigger.

| Tool | Approval | Description |
|------|----------|-------------|
| `schedule_sms` | Conditional | Schedule an SMS for future delivery. Same routing/gating as `send_sms`. |
| `schedule_email` | Conditional | Schedule an email for future delivery. Same routing/gating as `send_email`. |
| `list_scheduled_messages` | No | List pending scheduled messages (filters APScheduler jobs by prefix). |
| `cancel_scheduled_message` | In scheduled checks | Cancel a pending scheduled message by job ID. |

### Architecture

- **Routing** — New jobs record the verified recipient class. The worker rechecks the class at delivery and verifies the Quo contact ID and sending line against fresh directory data. A mismatch stops delivery and signals the job error handler.
- **Executor functions** (`_execute_scheduled_sms`, `_execute_scheduled_email`) run outside agent context at the scheduled time. They create fresh API clients/credentials.
- **Job IDs** use `scheduled_sms_` / `scheduled_email_` prefixes to distinguish from system jobs.
- **Scheduled inbox delivery** records the automatic or approved attempt as `queued` and passes its owner to the job. The worker claims it in Postgres before contacting the provider. A positive receipt changes the state to `accepted`. An interrupted send remains `uncertain` and requires reconciliation. Cancellation closes a queued hold.
- **Late starts** — after a server problem, a message still goes out up to one hour late. Later than that, it is not sent, and the owner gets an email with its text.
- **Timezone handling** — `send_at` is a naive datetime interpreted in the given `timezone` (default `America/New_York`).

## Emergency Escalation (`escalation_tools.py`)

| Tool | Approval | Description |
|------|----------|-------------|
| `trigger_escalation` | No | Trigger the Twilio Studio Flow escalation: an immediate phone call to the escalation contacts (Emilio + Peppino, resolved from the contacts DB) from the dedicated Twilio number that bypasses Do Not Disturb. Registered on the agent with the `emergency` prefix, so the model sees it as `emergency_trigger_escalation`. |

All runs can dispatch an emergency immediately, including scheduled checks. The
tool docstring carries strict use criteria (fires/floods/break-ins yes;
lockouts/outages/drips no), the message is capped at 500 chars, and every call
logs the conversation ID + message to Logfire. The underlying flow execution is
`trigger_twilio_escalation()` in `api/src/open_phone/escalate.py`, shared with
the automatic SMS-webhook escalation pipeline (`analyze_for_twilio_escalation`).

## Email bodies (`body`, `body_html`)

`send_email` and `save_email_draft` take the email twice: `body` as plain text,
always, and `body_html` when formatting helps the reader. The model reads when
to write which from the descriptions of those two parameters, and that wording
is in one place:
`EmailBodyText` and `EmailBodyHtml` in `google_tools.py`. A tool that writes an
email takes those types for its `body` and `body_html` instead of describing
them again; `test_email_body_rule.py` fails for one that does not.

| Email | `body_html` |
|-------|-------------|
| Has structure: steps or items to list, the same details for several items (a table), more than one section, a link shown as link text | Given, as simple HTML (`p`, `ul`, `ol`, `table`, `a`, `b`) with inline styles only where needed, such as table borders. No images, no `<style>` block. Content only: no `<html>`, `<head>`, `<body>` or other element around the whole email, and no padding, margin, width, background, font or colour for the email as a whole. |
| A note of one or two sentences | Left empty. The Gmail service sends the text with a matching plain HTML part. |

Styles are inline because mail apps drop `<style>` blocks, and there are no
images so the email reads in full without anything being fetched.
`schedule_email` takes plain text only.

The HTML is the email's content only. A `<body>` or a wrapping `<div>` that
carries padding, a width or a font shows in Gmail as a block set in from the
reader's other mail, in a typeface of its own. A request or a skill can ask for
exactly that. Given a style guide with a padded `<body>`, the real model wrote
that `<body>` in two runs of two on the wording before this section existed and
in none of seven on this one; the guide's font and size went on each paragraph
and list instead. Asked only for "14px text", it put the size on one wrapping
`<div>` in four runs of four without the content-only sentence and in one run
of six with it, that one without padding.

A change to the wording changes what the agent writes, so check it against the
real model, more than once per email. The first version named "a table" as a
reason for HTML, and a three-unit rent summary came back as plain lines in one
run of two: the model had to decide on a table before the rule applied.
Describing the content instead ("the same details for several items") gave a
table in eight runs of eight across the two tools. With the content-only
sentence added it was a table in nine runs of ten and an HTML list in the other.

## Other Tool Modules

| Module | Description |
|--------|-------------|
| `google_tools.py` | Gmail (search, read, send, save a draft), Calendar (list, create), Drive (search, read docs/sheets/PDFs). Core email routing (`EmailRouting`, `resolve_email_routing`) exported for scheduling. Email tools include: Zillow email boilerplate cleanup (`_clean_zillow_email`), and LLM summarization fallback (`_summarize_if_long`) that replaces hard truncation with Haiku-based summarization. Each email/thread message includes its Message ID for daisy-chaining with `send_email`'s `reply_to_message_id`. See [Email drafts](#email-drafts-save_email_draft). |
| `clickup_tools.py` | Task management and workspace member lookup. Use `clickup_list_members` to resolve names to IDs. Create accepts optional `assignee_ids` and otherwise leaves assignment to ClickUp. Update accepts `add_assignee_ids` and `remove_assignee_ids` together or independently. |
| `db_search_tools.py` | Search visible text in new general-agent conversations and look up SMS history. Tool arguments, results, attachments, instructions and reasoning stay out of conversation search. |
| `code_tools.py` | `run_python`: Python sandbox (pydantic-monty 1.x) for math, formatting, data manipulation. See [Python sandbox](#python-sandbox-code_toolspy). |
| `workspace_tools.py` | Offline filesystem fixtures only. The hosted agent uses [team knowledge](#team-knowledge-and-scheduled-state). |
| `rental_listing_tools.py` | `rental_listings_read`, `rental_listing_update`, `showing_rules_update`, `rental_listing_history`, `rental_listing_zillow_ad_read`: read and change each rental unit's listing, meaning the next lease on offer (`asking_rent`, `next_lease_start_*`, `off_market_on`, `zillow_listing_url_*`, `preferred_showing_times`, `listing_description` (the Zillow ad's description as published), `public_facts`, `internal_notes`) and the showing rules, in the [`rental_listings`](../../rental_listings/README.md) tables. The Zillow lead agent's case is built from this. A deferred capability (`rental-listing-data`), so the tools appear after `load_capability`. Every change must pass the checks in `rental_listings/checks.py`; a new listing, an address, the listing description, a public fact, an internal note, or a Zillow ad link also needs HITL approval, and so does an off-market date that would cancel booked showings (the approval states how many showings and people texted); other typed fields are saved at once. `rental_listing_zillow_ad_read` reads a unit's live Zillow ad as text, through Jina Reader (`rental_listings/zillow_ad.py`), and returns it beside the listing, so the agent can propose changes from it, the ad's description copied into `listing_description` among them. Every save is recorded in `rental_listing_changes` with the user and the conversation. |
| `showing_tools.py` | `showings_read`, `showing_book`, `showing_cancel`: tour times and showings from the [booking service](../../showing_bookings/README.md), the same code the Booking settings tab uses. A deferred capability (`showing-bookings`). See [Showings](#showings-showing_toolspy). |
| `_logging.py` | Shared logging and repeated-failure guidance. Local fixture errors have a separate recoverable error path. |

## Email drafts (`save_email_draft`)

`save_email_draft` (the model sees `google_save_email_draft`) saves an email in
Gmail Drafts through `gmail/service.save_draft`, for a person to review and send
from Gmail. A new draft reaches nobody until a person sends it. A scheduled
inbox check can replace its own unchanged draft after comparing the current
Gmail message ID with its last saved version in `scheduled_check_drafts`.
This check consumes the version before replacing it, so a concurrent
check must wait for review. Other drafts and human changes need review.
Gmail offers no atomic compare-and-replace, so a simultaneous human edit
between the final read and the save remains possible.

| Case | Where the draft is saved |
|------|--------------------------|
| A new email | The current user's own mailbox, or the one `user_email_account` names. This is not `send_email`'s routing: an external draft does not go to the shared mailbox unless asked. |
| A reply (`reply_to_message_id`) | The thread of the message it answers, in the mailbox that holds it. The tool looks in the mailbox asked for, then the user's, then the shared one, because Gmail's thread ID means nothing in another mailbox. A message found in none of them saves nothing. |
| A revision (`draft_id`) | The same draft, replaced whole. The model passes every field again. A draft that was sent or deleted is reported, not recreated. |

The result names the mailbox and the draft ID, and carries a link: the thread
for a reply, the Drafts folder otherwise. The link uses `authuser=<mailbox>`, so
it opens the right account in a browser signed in to several. `to` may be empty
and `cc` is supported; `send_email` has no `cc`.

## Showings (`showing_tools.py`)

Tour times, booking links and booked showings live in the booking service, not
in the rental listing. These tools make the general agent one more caller of the
code behind the Booking settings tab. A deferred capability (`showing-bookings`),
loaded with `load_capability`; the lead agent never sees it.

| Tool | Approval | Description |
|------|----------|-------------|
| `showings_read(unit?, zillow_thread_id?)` | No | Built in `showing_bookings/team_view.py`, which the Sernia MCP service's read shares. The send mode; each unit's booking link (`bookings.unit_url`) or why it has none (off the market, public booking off, not live in live mode); its open times (`open_times.open_times`, 8 per unit, 60 for one named unit); the scheduled showings in the next 14 days that have not started, with each person's attendee id, name, mobile, email, whether they take texts and who booked them, as the tab's list shows staff; and how each agent's calendar was read. With a Zillow thread id: that thread's own link for each unit and its own showings, from `lead_tours.lead_booking_for`, whatever the lead agent's switch says (a note says when it is off). The first read of a thread saves its link token (`lead_links.token_for_thread`); a thread id the lead agent never handled gets no token. |
| `showing_book(unit, start, name, mobile?, email?, texts_accepted=False, zillow_thread_id?, effect?)` | Always | Books through `team_actions.book_for_caller`, so through `bookings.place_booking` with source `team`, with the same checks and notices as the tab's Add a booking. `taken_by` is the signed-in person's email with "(via Sernia AI)", which becomes the consent record's page when texts are accepted. A `Refused` is answered as its message. |
| `showing_cancel(showing_id, attendee_id?, effect?)` | Always | `cancelling.cancel_showing` for the whole showing, or `cancelling.remove_attendee` for one person, as the tab does. |

**What the approval card says.** `showing_book` and `showing_cancel` first book
or cancel nothing: they answer with what would happen (who, the unit, the time
in local words, the host, who is told: the host's calendar, the residents'
text, the prospect's confirmation text and invite, cancellation texts, and
what the send mode does with them). The agent calls again with that exact text
as `effect`, which the approval card shows above the call's arguments, and the
call raises `ApprovalRequired`. On approval the text is worked out again; if it
differs (someone else booked the time, a person left), nothing is done and the
new text is returned. The tool passes the approved text to the action as
`expected_effect`, and the action checks it once more inside its own
transaction, under the booking lock. A join or a calendar change in between
(another host, someone new in the showing) raises `effects.EffectChanged`
(`effect_changed`) instead of booking or cancelling something the person did
not see. This is `rental_listing_update`'s `off_market_effect`
pattern. The text comes from `showing_bookings/effects.py` (`preview_booking`,
`preview_cancellation`), so another caller asking a person to approve the same
action, such as the Sernia MCP service, says the same thing.

**Texts.** `texts_accepted` defaults to false. The docstring and guide allow it
only when the person in the chat says the prospect agreed to texts about the
showing. Without it the prospect gets no confirmation, reminder or cancellation
by text.

**A lead's thread.** `showing_book` takes an optional `zillow_thread_id`, passed
through `book_for_caller` to `Person.zillow_thread_id`, so the lead agent's
next case for the thread lists the showing as the lead's own, and a later
"can we move it?" plans, moves or cancels it like any of the thread's places.
The row keeps source `team` and no `lead_conversation_id`, the same shape as a
page booking through the lead's own link: every check that applies only to a
place a lead-agent reply booked (`delivery_checks.reply_unsettled`, the reminder
by email, the link's "add your details") keys on source `lead_agent` and leaves
it alone. The id must belong to a thread the lead agent handled.

There is no move tool: a move is a booking at the new time, then a removal from
the old showing, which sends the team's cancellation text for the old time.

## Python sandbox (`code_tools.py`)

`run_python` runs model-written Python in [Monty](https://pydantic.dev/docs/monty/) 1.x. The interpreter never runs in the API process: `AsyncMonty` owns a pool of `monty` worker subprocesses, and the binary ships in the `pydantic-monty-runtime` wheel (it lands in `.venv/bin/monty`; the path is pinned so `PATH` and `MONTY_BIN` cannot swap it).

**Contract with the model.** Captured `print()` output, then the value of the last expression; `(no return value)` when there is neither; cut at `_OUTPUT_CAP` (5,000 characters) with `...(truncated)`. Every failure comes back as a `Code execution error: ...` string and nothing is raised into the run. Snippet errors read `ErrorType: message (line N)`.

**What the code can reach.** Nothing is mounted and no `os=` handler is passed, so there is no filesystem (`open()` raises `PermissionError`), no environment variables, and no network or subprocess modules. Monty's standard-library subset is importable (`json`, `re`, `math`, `datetime`, `decimal`, `csv`, `collections`, `itertools`, `functools`, `random`, `hashlib`, `base64` and a few more); third-party packages, `zoneinfo` and `statistics` are not. The sandbox clock is UTC.

**Compatibility helpers.** Each fresh session loads `code_prelude.py` as a separate feed. Date, regex, math and JSON read helpers use Monty's standard library inside the worker and count against the snippet's execution and memory limits. Old skills can still call them without imports. `re_findall` and `json_loads` return Python representations as text.

The legacy `json_dumps` accepts Python literal text, which needs `ast.literal_eval` outside Monty. The API suspends the snippet and passes bounded text over stdin to a one-shot, isolated Python interpreter running `literal_json_worker.py` with an empty environment. Only this conversion crosses the helper boundary. Non-literal text passes through unchanged. For native objects and loops, use `import json` and `json.dumps(obj)`.

**Limits** (`_LIMITS`, per call):

| Limit | Value | Why |
|-------|-------|-----|
| Execution time | 10 s | Host calls and sleeps have separate limits. |
| Memory | 64 MiB heap | Up to four Monty workers for 256 MiB of sandbox heaps. Each can wait for at most one literal conversion process at a time. |
| Recursion depth | 1000 | Monty's default. |
| Host round trips | 10,000 | Includes external calls, OS callbacks and name lookups. |
| Literal conversion | 32 calls and 2 s total | Each process gets up to 64 KiB of input, 256 KiB of output and one CPU second. Linux also enforces a 64 MiB address-space limit. |
| Total sleep | 5 s | `time.sleep()` is importable; a tool call has no reason to wait. |

Host-side backstops on the pool: a call waits at most 10 s for a free worker, and a worker that has not answered for 30 s is killed.

**Lifecycle.** One pool per process, created on the first call (1 warm worker, up to 4). Each call checks out a fresh session, so no state carries between calls and a session that hit a limit is never reused. The pool replaces a worker that crashes or is killed, so one bad snippet cannot break later calls. `api/index.py` stops the pool on shutdown and, on Railway, calls `warm_code_sandbox()` at startup so an image that cannot run the binary fails its health check instead of going live.

Do not replace this with the harness `CodeMode` capability: it folds the agent's other tools into code execution, which would route approval-gated tools around their gates.

## Repeat-call loop breaker (`_logging.py`)

`ErrorLoggingToolset` counts *recoverable* tool failures per run, keyed by tool name + arguments. Once the same call has failed identically `REPEAT_ERROR_THRESHOLD` (2) times, the returned error string gains a "STOP — change approach" instruction with concrete recovery steps.

Counts live on `SerniaDeps.recoverable_tool_error_counts` for one run.
Repeated calls spend the run's request budget. After a failure, check the
source, correct the request or choose another approach. For uncertain writes,
verify provider history before considering a retry.

## Fixed external message templates

`list_message_templates` discovers code-owned reminders. `send_templated_message` sends
one to a known, eligible Quo contact by SMS, email, or both without HITL. The initial
USPS reminder checks active lease dates within 21 days. No message text or sender is
accepted from the model. See [policy and operation](../messaging/README.md).

### Quo inbox scope and internal history

Inbox sweeps scan both the shared tenant-facing line and the AI Intern line,
label each conversation with its inbox, and fetch snippets from that same line.
Direct history follows the sending rules. Team contacts at `Sernia Capital LLC`
use the AI line. Leads and other external contacts use the shared line.
Thus Peppino task replies and AI-to-shared-team notifications are visible.
Pass `inbox="team"` or `inbox="ai"` to inspect a listed conversation on that
specific line, including older history on a contact’s other line.
The shared team number is a single participant even though multiple staff can
access it. A true group requires multiple recipient phone numbers. Done threads
are excluded from active lists; check direct history before reporting a gap.


Emergency escalation delivery uses the durable outbox documented in
[`open_phone/README.md`](../../open_phone/README.md#durable-emergency-delivery).
`trigger_escalation` reports per-recipient acceptance, pending, blocked, or unknown
status; provider acceptance does not establish human receipt. Queued/uncertain
outcomes must not prompt another tool call or duplicate SMS/email fallback.

## Conversation analytics (`duckdb_tools.py`)

DuckDB tables persist per conversation under `/tmp/sernia_duckdb`. The agent can
run one analytics statement at a time (SELECT, CREATE, INSERT, UPDATE, DELETE,
ALTER or DROP), including joins, CTEs and window functions. Use
`load_dataset` for CSVs produced by data-fetching tools; SQL cannot import files
or access the network. Custom table names are quoted as identifiers and CSV
paths are bound parameters. Imports atomically replace the named table.

Each SQL/import/describe operation runs in a fresh `python -I` subprocess with
no inherited API credentials or dotenv loading. Every connection disables external
access, extension installation/autoloading, persistent secrets and spill files,
then locks its configuration. Only an import worker may access its one validated
conversation CSV; it never runs model SQL. DuckDB implicitly permits its own
DB/WAL paths, so the SQL parser also rejects COPY and other non-analytics statement
types, including EXPLAIN ANALYZE wrappers. Persisted views/macros execute under the same restrictions on later turns.

Limits: two concurrent workers per API process, a 30-second wall deadline,
20 CPU seconds, 128 MiB DuckDB memory, 128 MiB per database/WAL file, and a
1 GiB address-space ceiling on Linux production workers. macOS development has
the other limits but no OS address-space ceiling. CSV imports are limited to
10 MiB and SQL to 64,000 characters. Query results fetch at most 101 rows to show
100; truncated results say “more than 100” rather than reporting an exact total.
A failed or timed-out worker is reaped and returns a tool error. Concurrent access
to the same conversation database may return a lock error and can be retried.

These controls close the supported SQL file/network APIs and isolate resource
failures from the API. The worker still runs as the API's OS user: DuckDB engine
vulnerabilities are outside this boundary; this is not an OS filesystem/network
sandbox. See [DuckDB's security model](https://duckdb.org/docs/1.5/operations_manual/securing_duckdb/overview).
The startup cleanup removes old conversation files; there is no aggregate quota
across all conversations.
