# Inference gateway and shared API helpers

Operational inference and evals read `PORTFOLIO_OPENROUTER_API_KEY` in every
environment. The name is the same everywhere and the value is not: issue a
separate key for local work, with its own credit limit in
[OpenRouter keys](https://openrouter.ai/keys), and never copy a deployed
service's value into development settings. SDK clients receive the key explicitly.
There is no direct OpenAI/Anthropic fallback. Never place keys in
frontend environment variables.

Production Claude IDs use dots: `anthropic/claude-sonnet-4.6`,
`anthropic/claude-opus-4.7`, `anthropic/claude-haiku-4.5`.

No public page runs inference. The retired public demo had its own capped key and
request limits (`PublicAIGuard`, in Git history up to December 2026); start from those
if a public AI feature returns, and never give it the operations key.

For provider failures, inspect Logfire status/cost and OpenRouter key balance
without logging secrets. Changing providers requires checking model IDs, reasoning
support, tools, and structured output support.

## Private cron authorization

`verify_cron_secret` requires an exact `Authorization: Bearer <CRON_SECRET>`
header. Missing, empty, or whitespace-only configuration denies access with 401,
as do missing or incorrect tokens. There is no password fallback. Gmail watch
controls and `GET /api/cron/cron_job_example_private` use this dependency; the
public cron example is unchanged. Provision a high-entropy secret in the backend
secret manager and pass the same token from authorized cron clients during the
separate recovery process. Never log the token or put it in a query string.

## Private chat attachments

Sernia AI chat validates attachments server-side before
provider dispatch or message persistence. Only inline base64 JPEG, PNG, GIF, WebP
and PDF are accepted. Image decoding/PDF structure must match the declared type;
remote URLs, path-like filenames and mismatched extensions are rejected. Filenames
are display metadata, never local storage paths. Files are not publicly served.

Limits are 5 MB per file, 5 files and 10 MB combined per latest message, 20 million
pixels per image, and a 16 MB/15-second streamed request ceiling (including history).
Encrypted PDFs are rejected. Validation is not antivirus or a guarantee that a
document is trustworthy; document text remains untrusted model input.

## Shared operational helpers

`openrouter_models.py` constructs models with reasoning settings, encrypted-reasoning
stream handling, and billed-cost telemetry. Each agent owns its model choice.
`automation.py` owns the environment opt-in and production automation gate;
`background_tasks.py` records failures from tasks launched outside a request.
`team_links.py` owns the addresses of the team's signed-in pages under `/team`
(serniacapital.com in production, dev.eesposito.com in development, the local
web server elsewhere); every staff link the backend builds or mentions comes
from it. These helpers have no dependency on either agent package.
