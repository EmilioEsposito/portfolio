# Runtime upgrades and Twilio readiness

The API and standalone MCP use Python 3.14 on Debian 13 (Trixie). The deployed Python
interpreters must load OpenSSL 3.5 or later. The base image supplies this library.
The web and Expo images use the Node 26 LTS patch in [`.nvmrc`](../.nvmrc).
[Development setup](DEVELOPMENT.md) and [the previous trust audit](PYTHON_TRUST.md)
cover local tooling and the emSign safeguards.

## Keep versions together

- Change both `.python-version` files, both Python manifests and Ruff targets,
  both Dockerfiles and both locks together. Update uv in those files, the trust
  guard and the setup actions. Run `uv sync --locked --no-dev && uv pip check`
  in each Python project, then restore dev dependencies with `uv sync --locked`.
  The dependency factory uses this interpreter for wheel checks.
- Keep the isolated 1Password development reader on Python 3.13 until the pinned
  SDK ships suitable wheels for the application interpreter. Its separate script
  lock lets `uv` select the right interpreter. The weekly check resolves wheels for
  Linux x86-64 and both Mac architectures without fetching a secret.
- Change `.nvmrc`, the root and web engine minimums and both Node Dockerfiles together.
  Verify the release's `SHASUMS256.txt.asc` with the
  [Node release keys](https://github.com/nodejs/release-keys). Copy the Linux x64
  and arm64 `.tar.xz` entries into [the checksum file](../scripts/node-linux.sha256).
  Cloud setup checks the archive against those pins before extraction. Node 26
  omits Corepack. The pnpm installer verifies the SHA-512 in the root
  `packageManager` field before invoking npm offline.
- Run `uv run --locked python scripts/check_runtime_versions.py --support`.
  Update the support calendar from [CPython](https://devguide.python.org/versions/),
  [Node](https://github.com/nodejs/Release/blob/main/schedule.json) and
  [Debian](https://www.debian.org/releases/trixie/). The weekly check fails
  183 days before support ends. For Trixie, use the end of full support on
  August 9, 2028. Debian narrows coverage during LTS, which ends June 30, 2030.
  PRs check version alignment without the date gate.

[Runtime readiness](../.github/workflows/runtime-readiness.yml) rebuilds all four images
with fresh bases each Monday and on demand. The plain build log includes the resolved
base digests. Inspect the final image ID, architecture, installer and TLS inventories,
including the API database wheel's own OpenSSL. A weekly build never deploys.
On a Quo contract change, run `uv run --locked python scripts/quo_schema.py --write` and review the
diff, tool descriptions and approvals. The job only compares the four allowed
operations. Neither startup nor request handling downloads the schema.

## Verify a candidate

Run from the checkout root with Docker and synthetic fixtures only.

```sh
docker build --pull -t portfolio-api -f api/Dockerfile .
docker build --pull -t portfolio-mcp apps/sernia_mcp
for image in portfolio-api portfolio-mcp; do
  docker run --rm -i --network none "$image" python - < scripts/check_runtime_tls.py
done
scripts/check_api_startup.sh portfolio-api
```

The TLS check uses HTTPX with an ephemeral local test certificate and reads
the group selected in ServerHello for both a default server and an X25519-only
server. It leaves the client group list and system trust unchanged.
The startup check gives the actual entrypoint an empty Postgres 16 on a Docker
internal network and checks both host routes after migrations.

## One-time Twilio verification

Follow [Twilio's rotation notice](https://www.twilio.com/docs/usage/security/amazon-trust-services-certificate-change)
for [#566](https://github.com/EmilioEsposito/portfolio/issues/566).
Use the manual **Runtime readiness** workflow or run the following in the deployment
network with the candidate image and the actual CA settings. Supply no application
credentials. The tool opens TLS with SNI and hostname verification using HTTPX's
trust selection. It sends no HTTP requests to Twilio.

```sh
docker run --rm -i portfolio-api python - --phase before-february < scripts/check_twilio_tls.py
```

| Phase | Additional chain checks |
| --- | --- |
| `before-february` | Until the February 2027 rotation, verify Amazon on `acm.tls-test.twilio.com` and DigiCert on `tls-test.twilio.com`. |
| `after-february` | After that rotation and before March 17, verify Amazon on `tls-test.twilio.com` and DigiCert on `api.twilio.com`. |
| `endpoints` | Check only the two service hosts. Repeat after March 31 to record the final rollout. |

Every phase reports the group on `api.twilio.com` and `studio.twilio.com` separately.
The escalation client uses Studio. A verified classical group is a valid fallback
during rollout. Only a selected hybrid group confirms hybrid use. Keep both chains
trusted and allow the client to negotiate normally. An intercepting proxy can
obscure the upstream result. Never bypass verification or pin a leaf to get a pass.
The temporary Amazon test host is for one-time verification only. On December 25,
2026, [the candidate image on GitHub Actions](https://github.com/EmilioEsposito/portfolio/actions/runs/51796562229/job/160129823935)
negotiated X25519MLKEM768 on both service hosts and verified the DigiCert Global
Root G2 and Amazon Root CA 1 chains on the respective test hosts. The result is
specific to that runner's network and the certificates served at that time.

## Release checks

Verify the [preview](../.github/PR_ENVIRONMENTS.md) and normal independent review
before merging. On rollout confirm the served revision, image digest, both health
paths and the one-time TLS results from the deployed network. In Logfire, look for
`Outbound TLS certificate verification failed` with provider `twilio_studio`, `quo`
or `clickup`. The existing non-local error alert picks up these records. Each
process reports the first failure immediately and limits further certificate
alerts to one per provider per hour across sends, retries and reconciliation.
The Quo transport reports only after exhausting any safe retries. Direct Quo
phone, history and contact requests report on failure without adding retries. Inspect
the chain, date, hostname, trust overrides and provider status. Preserve the
outbox's reconciliation rules. Never manually replay an ambiguous send.

If a release fails, roll back the affected Railway service to its last healthy
deployment. Revert the affected runtime commits together with their version
checks before the next deploy. There is no application schema migration in this change.
