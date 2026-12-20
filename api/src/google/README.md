# Google API Integration

This directory contains utilities for interacting with Google APIs, specifically Google Sheets and Gmail.

## Setup

1. Create a Google Cloud Project at [Google Cloud Console](https://console.cloud.google.com/)
2. Enable the APIs you need:
   - Google Sheets API
   - Gmail API
   - Google Drive API
   - Google Calendar API
   - Google Docs API
   (Enable more as needed)

### Service Account Setup

1. Go to "IAM & Admin" > "Service Accounts"
2. Create a new service account with a descriptive name (e.g., "Portfolio App Service Account")
3. Grant access to the resources the integration needs. For delegated Workspace
   access, configure only the scopes required below.
4. Store the base64-encoded service account JSON as `GOOGLE_SERVICE_ACCOUNT_CREDENTIALS`
   in the backend development Environment. Keep the key and its encoded form
   out of logs and shell history. Run `pnpm api:python -m scripts.check_google_credentials`
   from the repository root to validate construction offline.

### Domain-Wide Delegation (for Google Workspace)

If you need to access Workspace resources (like other users' calendars):

1. Go to your Google Workspace Admin Console
2. Navigate to Security > API Controls > [Domain-Wide Delegation](https://admin.google.com/ac/owl/domainwidedelegation)
3. Click "Add new" and enter:
   - Client ID: Your [service account's client ID](https://console.cloud.google.com/iam-admin/serviceaccounts/details/107124113760936638778?inv=1&invt=AbtXoA&project=portfolio-450200) (not OAuth client ID)
   - OAuth Scopes: (one per line)
     ```
     https://www.googleapis.com/auth/calendar
     https://www.googleapis.com/auth/drive
     https://www.googleapis.com/auth/gmail.send
     https://www.googleapis.com/auth/spreadsheets
     ```
4. Use [`get_delegated_credentials`](common/service_account_auth.py) with an
   authorized mailbox and the minimum scopes the operation requires.
   To check credential construction without contacting Google, run
   `pnpm api:python -m scripts.check_google_credentials` with
   `TEST_DELEGATION_EMAIL` supplied to that command.

### Resource Sharing

For non-Workspace resources, share directly with service account:
- For Sheets: Share your spreadsheets
- For Drive: Share folders/files
- For Calendar: Add to calendar sharing
- For Workspace resources: Use domain-wide delegation as shown above

### OAuth 2.0 Setup (for user-level access)

Some APIs (like Gmail for sending from your personal account) require user-level OAuth:

1. Go to "APIs & Services" > "Credentials"
2. Create OAuth client ID (Web application)
3. Register the redirect URI for each deployment. Locally the API launcher
   uses `http://localhost:<api-port>/api/oauth/callback`.
4. Set `GOOGLE_OAUTH_CLIENT_ID` and `GOOGLE_OAUTH_CLIENT_SECRET` in the
   backend development Environment. Deployed services receive their own
   process variables from Railway.

## Usage

### Service account authentication

Run trusted scripts with `pnpm api:python -m <module>`. The launcher supplies
the backend settings. Pass resource IDs explicitly to your script.

```python
from api.src.google.sheets import get_sheet_as_json

def read_contacts(spreadsheet_id: str):
    return get_sheet_as_json(spreadsheet_id=spreadsheet_id)
```

### Gmail

Use [`send_email`](gmail/service.py) only for an authorized delivery.
`save_draft` takes the same message fields and saves the email in the mailbox's
Drafts instead of sending it. It returns Gmail's draft resource; pass that
draft's `id` back as `draft_id` to replace it. See
[the Sernia AI tool](../sernia_ai/tools/README.md#email-drafts-save_email_draft)
for where a draft is saved.

## API endpoints

The [Google router](common/routes.py) mounts [Gmail](gmail/routes.py) and
[Pub/Sub](pubsub/routes.py) under `/api/google`.

## Best Practices

1. **Service Account vs OAuth**:
   - Use service account for backend/automated operations
   - Use OAuth for actions that need user context (e.g., sending from personal email)

2. **Scopes**:
   - Request only the scopes you need
   - Document scope changes in comments

3. **Security**:
   - Never commit credentials to version control
   - Use environment variables for all secrets
   - Regularly rotate service account keys

4. **Resource Sharing**:
   - Only share necessary resources with service account
   - Use most restrictive permissions possible 


## Gmail PubSub Notifications

Gmail PubSub notifications are used to notify the server when new emails arrive.

It requires a watch to be set up and refreshed at least every 7 days. There is a cron job calling the `/api/google/gmail/watch/refresh` endpoint every day at 00:00 UTC.

You can monitor the [gmail-notifications-sub here.](https://console.cloud.google.com/cloudpubsub/subscription/detail/gmail-notifications-sub?inv=1&invt=Abpamw&project=portfolio-450200)
### Push authentication and mailbox boundary

The FastAPI service must explicitly configure both non-secret variables:

- `PUBSUB_PUSH_SERVICE_ACCOUNT_EMAIL`: exactly the service account selected under
  the subscription's push authentication settings (`pushConfig.oidcToken.serviceAccountEmail`).
  This is the push identity, which need not be the application's delegated Gmail account.
- `PUBSUB_AUDIENCE_URL`: exactly `pushConfig.oidcToken.audience`, or the complete
  push endpoint URL when the subscription has no audience override. Query strings
  and trailing slashes are significant; request headers never select the audience.

Read the subscription settings before deployment and set these variables on the
owning API service. Missing or blank configuration returns 503 without processing
notifications. Invalid signatures, expiry, issuer, audience, service-account email,
missing required claims, or an `email_verified` claim other than boolean `true`
return 401. See [Google's push authentication guidance](https://cloud.google.com/pubsub/docs/authenticate-push-subscriptions).

The watch and notification processor share `GMAIL_WATCH_MAILBOX` in
`gmail/config.py`. Notifications for any other mailbox return 403 before delegated
credentials, Gmail reads, database writes, or downstream queue work. The mailbox
is intentionally fixed to the existing single-mailbox ingestion workflow; changing
it requires reviewing the Zillow shared-copy workflow as well. Watch refresh and
successful-delivery acknowledgements are otherwise unchanged.

Validate a rollout with synthetic negative requests and passive delivery telemetry.
Do not publish test messages to the live topic or send real emails to exercise it.
The synthetic regression suite is `api/src/tests/test_pubsub_identity.py`.
