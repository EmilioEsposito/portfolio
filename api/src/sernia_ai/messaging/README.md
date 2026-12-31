# Fixed external messages

`list_message_templates` and `send_templated_message` are available in both Sernia AI
and the standalone Sernia MCP server. They deliberately skip per-send HITL for a
small **code-owned** catalog. Ordinary free-form SMS/email approval gates are unchanged.

```json
{"template_id":"lease_end_mail_forwarding","contact_id":"CT_existing_contact_id","delivery":"both"}
```

`delivery` must be `sms`, `email`, or `both`. The initial template sends exactly:

> Automated reminder: Your lease end date has been detected to be within 3 weeks. Please set up mail forwarding with USPS at https://moversguide.usps.com/. Thank you!

Email subject: `Automated reminder: USPS mail forwarding`. Email uses the shared
`all@serniacapital.com` mailbox and From address; SMS uses `QUO_SHARED_EXTERNAL_PHONE_ID`.
Each call targets one contact, in separate one-to-one channels, never a group or CC list.

## Eligibility and boundary

The tool fetches `/v1/contacts/{contact_id}` fresh from Quo, bypassing the contact
list cache. `Lease Start Date` must be on/before today; `Lease End Date` must be
0–21 calendar days away (inclusive), using America/New_York. Missing, conflicting,
or invalid dates block. Each selected channel must have exactly one unique valid
stored destination. Multiple addresses are rejected instead of guessing. All selected
destinations are validated before either channel sends. No caller-supplied dates,
addresses, message text, subject, sender, HTML, attachments, CC/BCC, or threading.

Templates and eligibility live in deployed Python, outside the agent filesystem
sandbox. The agent, scheduled reminders and both MCP deployments import
[the same policy](../../../../apps/sernia_mcp/src/sernia_mcp/core/message_templates.py).
Catalog entries are frozen, with no runtime registration or editing tools.
Contact names and custom field text cannot enter the outbound message.

## Discovery and operation

The catalog returns exact text plus usage guidance. Sernia's static instructions
and MCP's `sernia_context` both direct agents to it. This is the built-in playbook;
an editable knowledge skill is not needed for discovery and cannot authorize new
content. Before sending, inspect communication history and contact preferences.
Send once per lease; use both channels only when dual delivery is intended.

Results are per-channel: `accepted` means the provider accepted the request, not
that the tenant received it. A provider exception returns `unknown`, preserves the
other channel's result, and does not automatically repeat the send. Reconcile provider
history before any retry. A failed contact lookup or validation sends nothing.

## Scheduled lease review and resident texts

The existing Scheduled Checks job runs `lease_reminders.py` after the production,
triggers-enabled and cooldown gates, before starting the inbox agent. It uses the
full paginated Quo roster and America/New_York calendar dates. An active lease
needs one valid start and end with today between them, inclusive. Internal
contacts and explicit non-tenant roles are excluded. No confirmed move-out or
reply to the team review is required. The first run catches up within both
windows, including after weekends. There is no separate timer.

| Days left | Automatic action |
| --- | --- |
| 0–50 | Send the newly due unit/end-date pairs to the configured shared Quo team number from the AI line and email `all@serniacapital.com` from the trigger's delegated mailbox. Confirm Buildium and update every roommate's Quo record. The email links the manual Google Sheet for refresh. Neither the Sheet nor Buildium is queried. |
| 0–21 | Fetch each tenant again, check shared-line history, then send one individual SMS using the exact template above. A renewal or changed contact causes a fresh evaluation on the next scan. Inspection scheduling is independent. |

`auto_approved_sends` commits reservations before delivery. Team claims are per
unit and lease end (contact ID if unit is missing), independently per channel.
For resident SMS, both contact and hashed phone must be unclaimed for that end
date. The job checks the last 50 days of outgoing Quo messages on the shared
line for that number. A prior USPS reminder or incomplete Quo history blocks
that recipient. The job never reads agent conversations or waits for a draft.
Unknown provider outcomes retain their claims. Check the conversation ID in the
ledger and Logfire, then reconcile Quo or Gmail history before intervening.
Missing lease dates cannot trigger a date-based reminder. Keep them current
when signing or renewing.

An older scheduled check may still have a personalized USPS text awaiting
human approval. If approved, it must pass the usual SMS routing checks and
the current lease, phone and Quo history checks. Both paths reserve the same
contact and phone for that lease end before dispatch, so concurrent attempts
cannot send twice. A group draft must pass for everyone or it sends nothing
and claims no new recipients. This rule applies to scheduled inbox reminders
identified by the USPS movers link or by both “USPS” and “mail forwarding”.

The inbox agent must never run a parallel campaign or compensate for a failed
check. Standalone, explicitly invoked tools are still immediate sends and do
not share scheduled reservations. Always check actual history before a manual
send. `test_lease_reminders.py` exercises the scheduler with local Postgres,
a simulated clock, mock HTTP and actual Gmail MIME construction. Never trigger
the production job for QA.

## Dependencies and troubleshooting

Uses existing Quo (`QUO_API_KEY_PORTFOLIO` in both Sernia AI and MCP,
and `QUO_SHARED_EXTERNAL_PHONE_ID`) and Gmail domain-wide
delegation credentials. The team SMS also checks the internal Quo contact against
`SERNIA_TEAM_PHONE`. No new service, database, migration, or key is required.
See [Quo tools](../tools/README.md) and the [Google integration](../../google/README.md)
for credential setup; MCP has independent credentials documented in its README.
Provider references: [Quo API](https://www.quo.com/docs),
[Gmail sending](https://developers.google.com/workspace/gmail/api/guides/sending),
[domain-wide delegation](https://developers.google.com/identity/protocols/oauth2/service-account#delegatingauthority).
If blocked, fix verified contact data through the ordinary approved contact workflow;
do not fabricate dates or destinations to force eligibility. If `unknown`, inspect
Quo/Gmail history and Logfire's `templated external message result` before retrying.

To add another template, add its Literal ID, frozen catalog entry, explicit eligibility
policy, and tests in code; sync the vendored copy and deploy both services. Never add
format strings, model-authored substitutions, or a workspace template loader.
