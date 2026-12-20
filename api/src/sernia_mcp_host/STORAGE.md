# Private MCP state and cutover

The API host uses the existing async Postgres pool and the `sernia_mcp_state`
table from Alembic revision `0056_sernia_mcp_state`. Revision
`0057_merge_mcp_and_relay` joins the independent MCP and Relay branches so
the API can upgrade from either existing database. Applying the migration alone
leaves the host disabled. No import runs at startup.

The issuer and collection, a SHA-256 lookup digest and the expiry are visible in
Postgres. Fernet encrypts the payload and binds it to those fields. The key depends
on the exact origin and the existing FastMCP signing key. Keep the Clerk OAuth
client, secret and #512 signing salt stable. A rotation invalidates old access,
refresh grants, registrations and pending cards. Treat backups as sensitive and
keep development and preview workers on their own Clerk apps and databases.

The SDK still validates the OAuth client, redirect, PKCE and scopes. At exchange
time the API locks the matching authorization code or refresh metadata row.
A concurrent redemption gets `invalid_grant` immediately. The winning request
uses one transaction for all store operations, including while waiting for a
refresh response. Database failures roll back local changes. If Clerk has
already rotated the upstream token a fresh sign-in may be necessary.

An approval lasts ten minutes and belongs to the original Clerk subject and
email. Claiming a card deletes it in one transaction.
A wrong owner or invalid ciphertext rolls back the claim. Both approval and
rejection consume it before any external action. If a worker dies after claiming
it, check the destination before requesting a replacement. Never automatically
retry a send. Expiry is checked on read even if idle. The next write for that
issuer prunes expired rows.

## Move the canonical issuer once

Only perform this during an authorized cutover. The original service keeps its
own encrypted volume and in-memory approvals. Never merge the legacy Railway
issuer or the `mcp.sernia.ai` alias into the canonical issuer.

1. Rehearse with synthetic data using
   `./scripts/worktree-test.sh -q api/src/tests/test_sernia_mcp_storage.py`.
   The test uses FastMCP's actual file format, registration, access verification
   and refresh rotation, with Clerk mocked. Recheck it before upgrading FastMCP
   or py-key-value-aio. This importer targets 4.1.3 and 0.4.4 respectively.
2. Apply the API migration. Verify the target database, its backups and the
   exact `https://mcp.serniacapital.com/auth/callback` at Clerk. Keep routing to
   the embedded host closed. Test discovery on a separate development issuer.
3. Finish pending cards on the standalone service or let them expire. Pause
   canonical traffic and drain all writes, including refreshes. Take a consistent
   volume snapshot. Keep the old volume intact. Use a trusted, read-only mount
   of its FastMCP home in a one-shot job running the integrated API image.
   Never download OAuth files into a checkout, print file paths or inspect
   payloads in logs. The workspace is separate and is never imported here.
4. Give only the job the destination API database settings, intended MCP host
   configuration, and `FASTMCP_HOME` pointing at the snapshot's FastMCP home
   (originally `/data/fastmcp`). Use the existing secret delivery mechanism.
   Supply the independently verified hostname of the pooled API database as
   `EXPECTED_DATABASE_HOST`. Preflight from the image's repository root.

   ```sh
   python -m api.src.sernia_mcp_host.storage_import \
     --issuer https://mcp.serniacapital.com --target-host "$EXPECTED_DATABASE_HOST"
   ```

   Compare the aggregate counts with expected active clients. The importer
   selects the encrypted key directory for this issuer only. It validates
   active records and preserves absolute expiry for registrations, upstream
   credentials, token mappings and refresh metadata. It skips expired entries,
   login transactions, CSRF state and authorization codes. Restart any
   interrupted sign-in. A successful preflight cannot establish snapshot
   completeness or confirm Clerk has kept a grant active.
5. When satisfied, repeat that command with `--apply` on the same frozen
   snapshot. It locks the state table briefly, refuses a busy table or
   nonempty destination issuer, and commits all rows together. A format,
   key, lock or count problem is a stop signal. Keep the source authoritative
   and investigate before switching. Never clear or overwrite an established
   destination to make the import pass.
6. While canonical ingress is still closed, set the standalone service's
   `SERNIA_MCP_BASE_URL` back to
   `https://sernia-fastmcp-production.up.railway.app`. This disables #512's
   second issuer. Keep the legacy callback and volume. Verify the legacy
   issuer on both old hostnames. Route canonical traffic only to the API.
   Start with one active API worker. Explicit OAuth grants and approval claims
   are serialized across workers. FastMCP's transparent upstream refresh during
   access checks still uses process-local locks. Verify discovery,
   the unauthenticated 401, issuer, audience and callback. Check an existing
   client, refresh and a fresh sign-in, a read-only tool in both clients, and
   rejection of a dummy approval. Reauthorize clients if grants have expired.
   Retain a protected backup per the existing retention policy.

Keep an API image that understands `0057_merge_mcp_and_relay` available. An older API
image runs Alembic on startup and cannot resolve a revision it does not know.
To back out of hosting MCP, disable the hostname on a compatible API image
and retain the table.

Before the new service accepts any canonical traffic, reverting routing to the
untouched original service is safe if its state is still current. Once a grant
has rotated or been revoked, the snapshot is stale. Roll back to a compatible
integrated build on the same Postgres state. If that is impossible, pause
traffic and arrange a clean reauthorization with the old state invalidated.
Dropping the table or restoring stale grants can lose approvals or revive
revoked sessions.
