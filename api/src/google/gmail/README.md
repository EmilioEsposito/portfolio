# Gmail integration

This module owns Gmail service access, stored messages, and watch management.
Authenticated Pub/Sub ingestion lives in [`../pubsub`](../pubsub/README.md);
inbound Zillow messages go through the durable queue to the dedicated
[Zillow Leads Agent](../../zillow_leads/README.md).

The POST `/watch/start`, `/watch/stop`, and `/watch/refresh` routes require
`Authorization: Bearer <CRON_SECRET>` and no request body. Missing, empty, or
whitespace-only server secrets reject every request with 401. Password bodies
cannot authorize these operations.

The unrelated fictional email studio was retired. Its `get_zillow_emails` and
`generate_email_response` endpoints, demo data, and request schema were removed;
the old public page URLs redirect to the lead-agent architecture. No operational
mailbox, watch, or lead-reply behavior changed as part of that removal.

`content.py` owns deterministic HTML/Zillow/quoted-reply cleanup; `threading.py`
owns reply headers and Gmail scopes. Both agents use these integration helpers.
General-agent tools remain in `sernia_ai/tools/google_tools.py`.

## Line breaks in sent email

Gmail rewrites the body of every message sent through its API. Three live sends
on 2026-11-29 from the shared mailbox to an outside Gmail address showed:

| Sent | Arrived |
| --- | --- |
| `text/plain` only | the text, re-wrapped at about 70 columns |
| text + HTML | the HTML as sent (Gmail adds `mailto:` links), and a text part Gmail wrote from the HTML, wrapped at about 76 columns |
| `text/html` only | the same as text + HTML: Gmail adds the text part |

So no shape delivers unwrapped plain text, and base64 or quoted-printable does
not prevent it: Gmail decodes the part, wraps it, and encodes it again. On a
phone the wrapped text reads as ragged lines. The HTML part is the only one
that arrives as written.

`service._build_mime` therefore always sends `multipart/alternative`. When a
caller gives no HTML, the HTML part is `content.plain_text_as_html(text)`: the
same words with one `<br>` per line break and links on web addresses, the shape
Gmail's compose produces. Mail clients show that part and wrap to their own
width.

HTML a caller gives goes through `content.email_body_html` first. Models tend
to write a whole page, with a `<body>` styled with padding and a font. Gmail
keeps the body's styles on a box around the message, so the email arrived
indented by the padding and in the model's font, unlike mail written in Gmail
(found on a leasing checklist sent 2026-12-07). The function keeps the body's
content, drops page-only markup (`<head>`, `<style>`, doctype, comments) and
takes spacing, width, background, border, font and colour off an element that
wraps the whole message. Formatting inside the message stays.

For a rich send or reply, both MIME parts come from the cleaned HTML.
`content.plain_text_from_html` retains link destinations, list items, table
rows and quoted text. When the result has no text, the send fails with 422
and the author needs to prepare a new body. Editable Gmail drafts use the
connector's draft builder and keep the caller's plain text.

Zillow's relay (`@convo.zillow.com`) passes on whichever part it is given. Two
replies sent to a test lead's relay address the same day, read from the lead's
mailbox:

| Sent to the relay | The email Zillow sent the lead |
| --- | --- |
| `text/plain` only | a bare text email with no HTML part, keeping Gmail's 70-column breaks |
| text + HTML | Zillow's HTML email ("New message from a landlord") with our HTML part inside it: paragraphs whole, line breaks and links kept, attributes such as `dir` removed |

So a text-only reply reaches the lead with the ragged lines, and the HTML part
is what removes them. Zillow's own inbox, in Rental Manager, stores the text
part, so a reply there keeps Gmail's 76-column breaks, from a reply typed in
Gmail as much as from one sent here.

## Watch renewal and Railway cron

Renew with `users.watch` directly; never call `users.stop` first. Google recommends
[daily renewal](https://developers.google.com/workspace/gmail/api/guides/push#renewing_mailbox_watch).
A failed renewal therefore leaves any still-active subscription in place (an earlier
expiration alone does not prove coverage after a prior stop). Successful responses
include `expiration` and `historyId`. A watch also emits an immediate Pub/Sub notification.
The existing mailbox, topic, label filters, and delegation scopes remain unchanged.

`setup_gmail_watch` uses the Google client's randomized exponential backoff with
three retries (four attempts) for transient HTTP/transport errors; permanent errors
are not retried by the Google client. Start/refresh run in a worker thread so retries
do not block the API event loop. Exhaustion returns HTTP 500, never a success result.
The explicit stop endpoint returns HTTP 500 if the service reports `False`.

The versioned Railway Function entrypoint is
[`scripts/gmail-watch-refresh.mjs`](../../../../scripts/gmail-watch-refresh.mjs).
It runs under Bun or Node, requires `CUSTOM_RAILWAY_BACKEND_URL` and `CRON_SECRET`,
and retries network/timeouts, 408, 429 and 5xx at most three times total, waiting
2 then 4 seconds. Each HTTP attempt has a five-minute timeout to allow the backend's
Google retries to finish. Other HTTP errors, invalid responses and `success: false`
fail immediately. Failures exit 1; only validated future expiration/historyId is
logged as renewal. Hosted development skips are logged explicitly. Response bodies,
credentials and fetch exception text are not logged. With both layers, a cron run
can issue at most twelve watch attempts; the cron's total timeout budget is about
15 minutes plus six seconds. This is bounded and finishes well before the next run.

Deployment/configuration requires approval; merging code alone does not update a
Railway Function's inline source. After the backend fix is deployed, replace the
**production `cron-daily-gmail-watch-refresh` Function source** with the exact contents
of the versioned `.mjs` entrypoint (valid JavaScript in the existing Bun runtime).
Keep the current `0 0 * * *` UTC schedule, variables and `NEVER` restart policy;
the runner owns the bounded retries and exits nonzero after exhaustion. Do not
apply unrelated staged Railway changes. Verify a run logs a future expiration and
exits 0; a failed run must exit 1. No Railway configuration is changed by this PR.

Offline checks:

```sh
./scripts/worktree-test.sh api/src/tests/test_gmail_watch.py api/src/tests/test_pubsub_identity.py
./scripts/worktree-run.sh node --test scripts/tests/gmail-watch-refresh.test.mjs
```
