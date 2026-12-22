"""
Gmail service functionality for interacting with Gmail API.
"""

import base64
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import parsedate_to_datetime
from typing import Any

import google_auth_httplib2
import googleapiclient.errors
import httplib2
import logfire
from fastapi import HTTPException
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from sernia_mcp.clients.gmail import save_draft_via_service
from starlette.concurrency import run_in_threadpool

from api.src.google.common.service_account_auth import (
    get_delegated_credentials,
    get_service_credentials,
)
from api.src.google.gmail.config import GMAIL_WATCH_MAILBOX
from api.src.google.gmail.content import email_body_html, plain_text_as_html, plain_text_from_html

SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://mail.google.com",  # gmail.send is not enough scope for sending. source: https://stackoverflow.com/questions/19102557/google-oauth-scope-for-sending-mail
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/pubsub",
]


# Hard ceiling on a single Gmail API HTTP request. google-api-python-client builds
# on httplib2, whose default socket timeout is None — so a stalled connection can hang
# indefinitely (we observed a ~60s OS-level stall), blocking the request and the
# Pub/Sub retry path. An explicit timeout makes a genuine hang fail fast so redelivery
# can react. Generous enough not to trip on normal Gmail latency.
GMAIL_HTTP_TIMEOUT_SECONDS = 30


def get_gmail_service(credentials: Credentials | service_account.Credentials):
    """
    Creates and returns an authorized Gmail API service instance.

    The underlying httplib2 transport is given an explicit timeout so a stalled
    connection fails fast instead of hanging indefinitely.

    Args:
        credentials: Either service account or OAuth user credentials
    """
    try:
        authed_http = google_auth_httplib2.AuthorizedHttp(
            credentials,
            http=httplib2.Http(timeout=GMAIL_HTTP_TIMEOUT_SECONDS),
        )
        service = build("gmail", "v1", http=authed_http)
        return service

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to initialize Gmail service: {str(e)}")


def _build_mime(message_text: str, message_html: str | None):
    """Build the body as multipart/alternative: the text, then an HTML part.

    With no HTML given, the HTML part is the same words as very plain HTML
    (``content.plain_text_as_html``). Gmail re-wraps a text-only body at about
    70 columns on its way out, whatever encoding it was given, which reads as
    ragged lines on a phone. The HTML part arrives as written, so a client that
    shows it wraps to its own width. Gmail replaces the text part with its own
    text version of the HTML (see the README), so the HTML is what decides how
    the message reads.

    HTML a caller gives is cut down to the body's content first
    (``content.email_body_html``), so a model's page wrapper does not indent
    the message or set its font.
    """
    if message_html:
        # A rich approval covers the HTML. Never substitute separately supplied
        # text in either MIME part, even if the HTML loses all its content.
        html = email_body_html(message_html)
        message_text = plain_text_from_html(html)
        if not message_text:
            raise HTTPException(
                status_code=422,
                detail="The HTML email has no message content. Prepare a new body for review.",
            )
    else:
        html = plain_text_as_html(message_text)
    part = MIMEMultipart("alternative")
    part.attach(MIMEText(message_text, "plain"))
    part.attach(MIMEText(html, "html"))
    return part


def _set_recipients(message, to: str, cc: str | None) -> None:
    """Set To and Cc, leaving out an empty one (a draft may have no recipient yet)."""
    if to:
        message["to"] = to
    if cc:
        message["cc"] = cc


def create_message(
    sender: str,
    to: str,
    subject: str,
    message_text: str,
    message_html: str | None = None,
    cc: str | None = None,
):
    """
    Creates a message for an email.

    Args:
        sender: Email address of the sender.
        to: Email address of the receiver.
        subject: The subject of the email message.
        message_text: The message when no HTML is supplied. For a rich message
            the text alternative is generated from the HTML.
        message_html: Optional HTML body. Left out, the HTML part is the text
            as very plain HTML; either way the message is sent as
            ``multipart/alternative`` with both parts (see ``_build_mime``).
        cc: Optional Cc addresses, comma-separated.

    Returns:
        An object containing a base64url encoded email object.
    """
    message = _build_mime(message_text, message_html)
    _set_recipients(message, to, cc)
    message["from"] = sender
    message["subject"] = subject

    # Encode the message
    encoded_message = base64.urlsafe_b64encode(message.as_bytes()).decode()

    return {"raw": encoded_message}


def create_reply_message(
    sender: str,
    to: str,
    subject: str,
    message_text: str,
    in_reply_to: str,
    references: str,
    message_html: str | None = None,
    cc: str | None = None,
) -> dict:
    """Create a MIME message with threading headers for replying."""
    message = _build_mime(message_text, message_html)
    _set_recipients(message, to, cc)
    message["from"] = sender
    message["subject"] = subject
    message["In-Reply-To"] = in_reply_to
    message["References"] = references
    encoded_message = base64.urlsafe_b64encode(message.as_bytes()).decode()
    return {"raw": encoded_message}


async def send_email(
    to: str,
    subject: str,
    message_text: str,
    sender: str | None = None,
    credentials: Credentials | service_account.Credentials | None = None,
    thread_id: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
    message_html: str | None = None,
):
    """
    Sends an email using the Gmail API.

    Args:
        to: Email address of the receiver
        subject: The subject of the email message
        message_text: The message when no HTML is supplied. For a rich message
            the text alternative is generated from the HTML.
        sender: Optional email address of the sender. If None, uses the authenticated user's email
        credentials: Optional credentials object (service account or OAuth)
        thread_id: Optional Gmail thread ID to place the message in the same thread
        in_reply_to: Optional RFC 2822 Message-ID of the email being replied to
        references: Optional RFC 2822 References header chain
        message_html: Optional HTML body. Left out, the HTML part is the text
            as very plain HTML; either way the message is sent as
            ``multipart/alternative`` with both parts (see ``_build_mime``).
    """
    try:
        # Determine which credentials to use
        if credentials is None:
            credentials = get_service_credentials()

        service = get_gmail_service(credentials)

        # check if creds has the https://mail.google.com scope
        if "https://mail.google.com" not in credentials.scopes:
            raise HTTPException(
                status_code=400,
                detail="""
                Credentials do not have the https://mail.google.com scope.
                This is required for sending emails unfortunately.
                Please add the scope to the credentials and try again.
                """,
            )

        if not sender:
            # Get the authenticated user's email address
            profile = service.users().getProfile(userId="me").execute()
            sender = profile["emailAddress"]

        # Create the email message
        if in_reply_to and references:
            message = create_reply_message(
                sender,
                to,
                subject,
                message_text,
                in_reply_to,
                references,
                message_html=message_html,
            )
        else:
            message = create_message(sender, to, subject, message_text, message_html=message_html)

        if thread_id:
            message["threadId"] = thread_id

        # Send the email
        sent_message = service.users().messages().send(userId="me", body=message).execute()

        return sent_message

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to send email: {str(e)}")


async def save_draft(
    to: str,
    subject: str,
    message_text: str,
    sender: str,
    credentials: Credentials | service_account.Credentials,
    cc: str | None = None,
    thread_id: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
    message_html: str | None = None,
    draft_id: str | None = None,
) -> dict:
    """Save an email as a draft in the mailbox the credentials are for. Nothing is sent.

    Share the connector's draft builder. A draft is editable in Gmail and
    retains the supplied plain text even if the HTML has no body.

    Args:
        to: Recipient addresses, comma-separated. May be empty.
        subject: The subject line.
        message_text: The plain-text body.
        sender: The mailbox's own address, used as From.
        credentials: Credentials for the mailbox that will hold the draft.
        cc: Optional Cc addresses, comma-separated.
        thread_id: Optional Gmail thread to keep the draft in. It is specific
            to the mailbox, so it must come from the same one.
        in_reply_to: Optional RFC 2822 Message-ID of the email being replied to.
        references: Optional RFC 2822 References header chain.
        message_html: Optional HTML body for the editable draft.
        draft_id: Optional ID of an existing draft. Given, that draft's whole
            content is replaced; left out, a new draft is created.

    Returns:
        Gmail's draft resource: ``{"id": <draft id>, "message": {"id", "threadId", ...}}``.

    Raises:
        googleapiclient.errors.HttpError: Gmail refused the request (404 when
            ``draft_id`` names no draft in this mailbox).
    """
    return await run_in_threadpool(
        save_draft_via_service,
        get_gmail_service(credentials),
        to=to,
        subject=subject,
        message_text=message_text,
        sender=sender,
        cc=cc,
        message_html=message_html,
        thread_id=thread_id,
        in_reply_to=in_reply_to,
        references=references,
        draft_id=draft_id,
    )


async def get_email_changes(gmail_service, history_id: str, user_id: str = "me"):
    """Read one bounded page AFTER a durable checkpoint, without polling empty history.

    A nextPageToken means more work remains. Checkpoint only the last record in
    this page, never the mailbox's latest historyId, until the final page. The
    next delivery resumes by that record ID rather than losing the remaining pages.
    """
    try:
        results = await run_in_threadpool(
            lambda: (
                gmail_service.users()
                .history()
                .list(userId=user_id, startHistoryId=history_id, maxResults=50)
                .execute()
            )
        )
        history = results.get("history", [])
        has_more = bool(results.get("nextPageToken"))
        if has_more and not history:
            raise ValueError("Gmail history page has no checkpointable records")
        checkpoint = str(history[-1]["id"] if has_more else results["historyId"])
        if not checkpoint.isdecimal() or int(checkpoint) < int(history_id):
            raise ValueError("Gmail returned an invalid history checkpoint")
        if has_more and int(checkpoint) <= int(history_id):
            raise ValueError("Gmail history page did not advance")
        message_ids: set[str] = set()
        added_ids: set[str] = set()
        message_history: dict[str, list[dict]] = {}
        for record in history:
            touched = {m["id"]: m for m in record.get("messages", [])}
            for field in ("messagesAdded", "messagesDeleted", "labelsAdded", "labelsRemoved"):
                touched.update(
                    {item["message"]["id"]: item["message"] for item in record.get(field, [])}
                )
            for mid, message in touched.items():
                message_history.setdefault(mid, []).append(
                    {
                        "history_id": str(record["id"]),
                        "thread_id": message.get("threadId"),
                        "event_types": [
                            field
                            for field in (
                                "messagesAdded",
                                "messagesDeleted",
                                "labelsAdded",
                                "labelsRemoved",
                            )
                            if any(item["message"]["id"] == mid for item in record.get(field, []))
                        ],
                        "label_ids": message.get("labelIds", []),
                    }
                )
            message_ids.update(m["id"] for m in record.get("messages", []))
            # Gmail recommends the specific change fields rather than messages.
            for field in ("messagesAdded", "messagesDeleted", "labelsAdded", "labelsRemoved"):
                message_ids.update(item["message"]["id"] for item in record.get(field, []))
            added_ids.update(item["message"]["id"] for item in record.get("messagesAdded", []))
        return {
            "status": "success" if message_ids else "no_messages",
            "email_message_ids": sorted(message_ids),
            "added_message_ids": sorted(added_ids),
            "message_history": message_history,
            "checkpoint": checkpoint,
            "has_more": has_more,
            "reason": "Gmail history page retrieved" if history else "No changes after checkpoint",
        }
    except Exception as error:
        status = getattr(getattr(error, "resp", None), "status", None)
        # An expired checkpoint requires an explicitly reviewed full sync. A newer
        # notification is not a replacement for the unprocessed history range.
        retry_reason = "gmail_history_expired" if status == 404 else "gmail_history_failed"
        logfire.warning("Gmail history read failed", http_status=status, retry_reason=retry_reason)
        return {
            "status": "retry_needed",
            "email_message_ids": [],
            "added_message_ids": [],
            "retry_reason": retry_reason,
            "reason": "Gmail history checkpoint expired; reconciliation required"
            if status == 404
            else "Gmail history read failed; checkpoint retained",
        }


async def get_email_content(service, message_id: str, user_id: str = "me"):
    """
    Get the full content of an email message by its ID.

    Args:
        service: Gmail API service instance
        message_id: The ID of the message to retrieve

    Returns:
        The full message content as a dictionary

    Raises:
        HttpError: If the API request fails for reasons other than 404 Not Found
    """
    try:
        # Get the email message
        message = await run_in_threadpool(
            lambda: (
                service.users()
                .messages()
                .get(userId=user_id, id=message_id, format="full")
                .execute()
            )
        )

        return message
    except googleapiclient.errors.HttpError as error:
        if error.resp.status == 404:
            # Message not found - this can happen if it was deleted
            logfire.warn(f"Message {message_id} not found (may have been deleted)")
            return None
        # Re-raise other errors
        raise


def extract_email_body(message: dict[str, Any]) -> dict[str, str]:
    """
    Extracts both plain text and HTML body from a Gmail message.

    The body can be in the payload directly or nested in parts (multipart emails).
    We need to recursively check parts to find all content types.

    Args:
        message: The full message from Gmail API

    Returns:
        Dict with 'text' and 'html' keys containing the respective body content
    """

    def decode_body(data: str) -> str:
        """Helper to decode base64url encoded body"""
        try:
            # Add padding if needed
            padded = data + "=" * (4 - len(data) % 4)
            return base64.urlsafe_b64decode(padded).decode("utf-8")
        except Exception as e:
            logfire.error(f"Failed to decode body: {str(e)}")
            return ""

    def extract_parts(payload: dict[str, Any]) -> dict[str, str]:
        """Recursively extract body parts"""
        body = {"text": "", "html": ""}

        # Check for body in the current payload
        if "body" in payload and "data" in payload["body"]:
            mime_type = payload.get("mimeType", "")
            if mime_type == "text/plain":
                body["text"] = decode_body(payload["body"]["data"])
            elif mime_type == "text/html":
                body["html"] = decode_body(payload["body"]["data"])

        # Check for nested parts
        if "parts" in payload:
            for part in payload["parts"]:
                part_body = extract_parts(part)
                # Combine with any existing content
                if part_body["text"]:
                    body["text"] += part_body["text"]
                if part_body["html"]:
                    body["html"] += part_body["html"]

        return body

    payload = message.get("payload", {})
    return extract_parts(payload)


async def process_single_message(message: dict[str, Any]) -> dict[str, Any]:
    """
    Process a single Gmail message into our standard format.

    Args:
        message: Raw Gmail API message

    Returns:
        Processed message data ready for database storage
    """
    try:
        # Extract headers for easier access
        headers = {
            h["name"].lower(): h["value"] for h in message.get("payload", {}).get("headers", [])
        }

        # Extract body content
        body = extract_email_body(message)

        # Parse the date using email.utils since Gmail uses RFC 2822 format
        date_str = headers.get("date")
        if not date_str:
            logfire.error("No date header found in message")
            raise ValueError("No date header found in message")

        try:
            parsed_date = parsedate_to_datetime(date_str)
        except Exception as e:
            logfire.error(f"Failed to parse date '{date_str}': {e}")
            raise ValueError(f"Could not parse date '{date_str}'") from e

        # Create a processed message object
        return {
            "message_id": message["id"],
            "thread_id": message.get("threadId"),
            "label_ids": message.get("labelIds"),
            "subject": headers.get("subject"),
            "from_address": headers.get("from"),  # Aligned with model's from_address field
            "to_address": headers.get("to"),  # Aligned with model's to_address field
            "date": parsed_date.isoformat(),  # Convert to ISO format for consistency
            "body_text": body["text"],
            "body_html": body["html"],
            "raw_payload": message,  # Aligned with model's raw_payload field
        }

    except Exception as e:
        logfire.error(f"Failed to process message: {str(e)}")
        raise


def stop_gmail_watch(user_id: str = "me"):
    """
    Stops Gmail API push notifications.
    """
    try:
        credentials = get_delegated_credentials(
            user_email=GMAIL_WATCH_MAILBOX,
            scopes=["https://www.googleapis.com/auth/gmail.readonly"],
        )
        service = get_gmail_service(credentials)
        service.users().stop(userId=user_id).execute()
        logfire.info("✓ Stopped existing Gmail watch")
        return True
    except Exception as e:
        logfire.error(f"❌ Failed to stop Gmail watch: {str(e)}")
        return False


def setup_gmail_watch(
    user_id: str = "me",
    topic_name: str = "projects/portfolio-450200/topics/gmail-notifications",
):
    """
    Creates or renews Gmail push notifications without stopping an existing watch.

    Args:
        user_id: The user's email address or 'me' for authenticated user
        topic_name: The full resource name of the Pub/Sub topic

    Returns:
        The watch response from Gmail API
    """
    try:
        # Get delegated credentials with necessary scopes
        credentials = get_delegated_credentials(
            user_email=GMAIL_WATCH_MAILBOX,
            scopes=[
                "https://www.googleapis.com/auth/gmail.readonly",
                "https://www.googleapis.com/auth/pubsub",
            ],
        )
        logfire.info(
            "✓ Using service account: portfolio-app-service-account@portfolio-450200.iam.gserviceaccount.com"
        )

        # Create Gmail service
        service = get_gmail_service(credentials)
        logfire.info("✓ Created Gmail service")

        # Set up the watch request
        request = {
            "labelIds": ["INBOX", "Label_5289438082921996324"],  # INBOX and Zillow listings
            "topicName": topic_name,
            "labelFilterAction": "include",
        }

        # Renew directly: stopping first would remove coverage if this request fails.
        # The Google client retries 5xx, 429, rate-limit 403s and transport failures
        # with randomized exponential backoff (three retries, four attempts total).
        response = service.users().watch(userId=user_id, body=request).execute(num_retries=3)
        return response

    except Exception as e:
        logfire.error(f"\n❌ Watch setup failed: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to set up Gmail watch: {str(e)}")
