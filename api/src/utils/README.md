# Inference gateway and public AI budgets

Operational inference and evals read `PORTFOLIO_OPENROUTER_API_KEY` in every
environment. The name is the same everywhere and the value is not: issue a
separate key for local work, with its own credit limit in
[OpenRouter keys](https://openrouter.ai/keys), and never copy a deployed
service's value into development settings. SDK clients receive the key explicitly.
Public chat demos use only
`PUBLIC_PORTFOLIO_OPENROUTER_API_KEY`, a separate capped key. Public model
credentials are resolved at inference time; missing public configuration returns
503 and cannot use the operations key or prevent application startup. There is no direct OpenAI/Anthropic fallback. Never place keys in
frontend environment variables.

The public agents use `openai/gpt-5.6-luna` with `low`
reasoning (the provider spelling of light effort). Verified against the
[model catalog](https://openrouter.ai/api/v1/models) on 2026-09-07; reasoning
configuration follows [OpenRouter's reasoning documentation](https://openrouter.ai/docs/guides/best-practices/reasoning-tokens).
Production Claude IDs use dots: `anthropic/claude-sonnet-4.6`,
`anthropic/claude-opus-4.7`, `anthropic/claude-haiku-4.5`.

`PublicAIGuard` wraps all public inference paths before parsing/model dispatch:

- 24 KB streamed request body, 10 seconds to upload.
- 16 messages, 4,000 characters each, 12,000 characters total; only user and
  assistant roles. Only text reaches inference; browser-supplied tool results,
  attachments, and system messages are never accepted as privileged context.
- Six runs per minute and 30 per hour per ASGI client address, shared across
  endpoints. Raw forwarded headers are not trusted. Configure the ASGI server
  to trust only your actual ingress proxy; shared proxy identities may share
  a budget, which fails closed.
- Four active runs and 300 starts per rolling day per worker, across clients.
- 60 seconds for the entire streaming response; cancellation releases the slot.
- Agents have five model requests/four tool calls and 5,000 aggregate output
  tokens per run, with 1,800 output tokens per model response. Tool network
  calls also have timeouts and bounded content. Email is a single bounded call.

These counters reset at worker restart and are multiplied by worker count.
They are **not a durable account spending limit**. Set an OpenRouter credit limit on the dedicated public key for a durable
spending backstop. Exhaustion pauses public inference without consuming the
Sernia AI operations key. Do not raise worker count
without considering the resulting public budget.

For 429 responses, wait for the rolling window; a global daily cap can take
up to a day to reopen. For provider failures, inspect Logfire status/cost and
OpenRouter key balance without logging secrets. Changing providers requires
checking model IDs, reasoning support, tools, and structured output support.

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
document is trustworthy; document text remains untrusted model input. Existing
authentication and public-demo attachment exclusion remain unchanged.

## Shared operational helpers

`openrouter_models.py` constructs models with reasoning settings, encrypted-reasoning
stream handling, and billed-cost telemetry. Each agent owns its model choice.
`automation.py` owns the environment opt-in and production automation gate;
`background_tasks.py` records failures from tasks launched outside a request.
`team_links.py` owns the addresses of the team's signed-in pages under `/team`
(serniacapital.com in production, dev.eesposito.com in development, the local
web server elsewhere); every staff link the backend builds or mentions comes
from it. These helpers have no dependency on either agent package.
