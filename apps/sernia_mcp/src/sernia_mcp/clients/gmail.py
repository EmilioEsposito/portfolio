"""Minimal Gmail send/draft/search/read primitives over the v1 API.

Vendored from api/src/google/gmail/service.py. Trimmed to send + draft + get +
body extraction — drops the watch-/history-driven webhook plumbing the FastAPI
monorepo uses for inbound triggers. The draft helpers also carry
``plain_text_as_html`` and ``email_body_html`` from
api/src/google/gmail/content.py and the reply lookup from
api/src/google/gmail/threading.py.
"""

from __future__ import annotations

import base64
import html as html_lib
import re
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

import googleapiclient.errors
from bs4 import BeautifulSoup, Comment, Doctype, NavigableString, Tag
from google.oauth2 import service_account
from googleapiclient.discovery import build

GMAIL_SCOPES = [
    "https://mail.google.com/",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
]


def get_gmail_service(credentials: service_account.Credentials):
    """Build a Gmail API client from delegated credentials."""
    return build("gmail", "v1", credentials=credentials)


def _create_message(sender: str, to: str, subject: str, message_text: str) -> dict:
    msg = MIMEText(message_text)
    msg["to"] = to
    msg["from"] = sender
    msg["subject"] = subject
    return {"raw": base64.urlsafe_b64encode(msg.as_bytes()).decode()}


async def send_email_via_service(
    service,
    *,
    to: str,
    subject: str,
    message_text: str,
    sender: str,
) -> dict:
    """Send an email through an already-built Gmail service."""
    body = _create_message(sender, to, subject, message_text)
    return service.users().messages().send(userId="me", body=body).execute()


_URL = re.compile(r"https?://[^\s<>\"]+")
# Punctuation that ends a sentence, not a link.
_AFTER_URL = ".,;:!?'"


def _linked(line: str) -> str:
    """One line of text as HTML, with each web address made a link."""
    out: list[str] = []
    at = 0
    for match in _URL.finditer(line):
        url = match.group(0).rstrip(_AFTER_URL)
        # "(see https://example.com/page)" closes the sentence's bracket, not the link's.
        while url.endswith(")") and url.count(")") > url.count("("):
            url = url[:-1].rstrip(_AFTER_URL)
        out.append(html_lib.escape(line[at : match.start()], quote=False))
        out.append(f'<a href="{html_lib.escape(url)}">{html_lib.escape(url, quote=False)}</a>')
        at = match.start() + len(url)
    out.append(html_lib.escape(line[at:], quote=False))
    return "".join(out)


def plain_text_as_html(text: str) -> str:
    """The same words as very plain HTML, the shape Gmail's own compose sends.

    One ``<br>`` per line break and nothing else. Indentation is kept, and a
    web address becomes a link.
    """
    lines = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        body = line.lstrip(" \t")
        indent = line[: len(line) - len(body)].replace("\t", "    ")
        lines.append("&nbsp;" * len(indent) + _linked(body))
    return '<div dir="ltr">' + "<br>\n".join(lines) + "</div>"


# What only a web page has. Gmail drops or ignores all of it except the body's
# styles, which it keeps on a box around the message.
_PAGE_ONLY = ["head", "title", "meta", "link", "style", "script"]
# Elements a model wraps a whole email in, to give it a frame.
_WRAPPERS = {"div", "section", "article", "main", "center"}
# Settings that frame the whole email rather than format part of it.
_FRAMING = re.compile(
    r"(?:margin|padding|background|border|font|box-shadow)(?:-[a-z-]+)?"
    r"|(?:min-|max-)?width|line-height|color|text-align"
)
_FRAMING_ATTRIBUTES = ("align", "width", "bgcolor", "background")


def _without_framing(tag: Tag) -> bool:
    """Drop the framing settings from ``tag``; True when anything was dropped."""
    changed = False
    for name in _FRAMING_ATTRIBUTES:
        if tag.has_attr(name):
            del tag[name]
            changed = True
    if not tag.has_attr("style"):
        return changed
    declarations = [d.strip() for d in str(tag["style"]).split(";") if d.strip()]
    kept = [d for d in declarations if not _FRAMING.fullmatch(d.split(":", 1)[0].strip().lower())]
    if len(kept) == len(declarations):
        return changed
    if kept:
        tag["style"] = "; ".join(kept)
    else:
        del tag["style"]
    return True


def _sole_wrapper(node: Tag) -> Tag | None:
    """The one element ``node`` holds, when it is a wrapper and nothing sits beside it."""
    content = [c for c in node.children if not (isinstance(c, NavigableString) and not c.strip())]
    if len(content) == 1 and isinstance(content[0], Tag) and content[0].name in _WRAPPERS:
        return content[0]
    return None


def email_body_html(html: str) -> str:
    """Model-written HTML cut down to what goes inside an email's body.

    Gmail keeps a ``<body>``'s styles on a box around the message, so a page a
    model wrote arrives indented and in its font, unlike mail written in Gmail.
    This keeps the body's content, drops page-only markup and takes spacing,
    width, background, border, font and colour off an element that wraps the
    whole message. HTML that needs none of this is returned exactly as given.
    """
    soup = BeautifulSoup(html, "html.parser")
    changed = False
    for node in soup.find_all(string=lambda s: isinstance(s, (Comment, Doctype))):
        node.extract()
        changed = True
    for tag in soup.find_all(_PAGE_ONLY):
        tag.decompose()
        changed = True
    for tag in soup.find_all(["html", "body"]):
        tag.unwrap()
        changed = True

    node: Tag = soup
    while (wrapper := _sole_wrapper(node)) is not None:
        if wrapper.name == "center":
            wrapper.unwrap()
            changed = True
            continue
        changed = _without_framing(wrapper) or changed
        node = wrapper

    return str(soup).strip() if changed else html


def get_threading_headers(service, message_id: str) -> dict[str, str] | None:
    """What a reply to ``message_id`` needs: thread_id, in_reply_to, references.

    None when this mailbox has no such message (or it carries no Message-ID).
    ``thread_id`` means something only in the mailbox it was read from.
    """
    try:
        msg = (
            service.users()
            .messages()
            .get(
                userId="me",
                id=message_id,
                format="metadata",
                metadataHeaders=["Message-ID", "References"],
            )
            .execute()
        )
    except googleapiclient.errors.HttpError as error:
        if error.resp.status in (400, 404):
            return None
        raise
    headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
    rfc_message_id = headers.get("message-id", "")
    thread_id = msg.get("threadId")
    if not rfc_message_id or not thread_id:
        return None
    return {
        "thread_id": thread_id,
        "in_reply_to": rfc_message_id,
        "references": f"{headers.get('references', '')} {rfc_message_id}".strip(),
    }


def save_draft_via_service(
    service,
    *,
    to: str,
    subject: str,
    message_text: str,
    sender: str,
    cc: str | None = None,
    message_html: str | None = None,
    thread_id: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
    draft_id: str | None = None,
) -> dict:
    """Save an email as a draft in the service's mailbox. Nothing is sent.

    The body is ``multipart/alternative``: the text, then an HTML part (the
    text as very plain HTML when none is given), as the API's Gmail service
    builds it. Given HTML is cut down to the body's content first
    (``email_body_html``). With ``draft_id`` that draft's whole content is
    replaced. Returns Gmail's draft resource: ``{"id", "message": {"id", "threadId"}}``.
    """
    html = email_body_html(message_html) if message_html else ""
    msg = MIMEMultipart("alternative")
    msg.attach(MIMEText(message_text, "plain"))
    msg.attach(MIMEText(html or plain_text_as_html(message_text), "html"))
    if to:
        msg["to"] = to
    if cc:
        msg["cc"] = cc
    msg["from"] = sender
    msg["subject"] = subject
    if in_reply_to and references:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = references
    message: dict[str, str] = {"raw": base64.urlsafe_b64encode(msg.as_bytes()).decode()}
    if thread_id:
        message["threadId"] = thread_id

    drafts = service.users().drafts()
    body = {"message": message}
    if draft_id:
        return drafts.update(userId="me", id=draft_id, body=body).execute()
    return drafts.create(userId="me", body=body).execute()


def get_message(service, message_id: str) -> dict | None:
    """Fetch a Gmail message by ID. Returns None for 404s (deleted)."""
    try:
        return service.users().messages().get(userId="me", id=message_id, format="full").execute()
    except googleapiclient.errors.HttpError as error:
        if error.resp.status == 404:
            return None
        raise


def extract_body(message: dict[str, Any]) -> dict[str, str]:
    """Recursively extract text/html bodies from a Gmail message payload."""

    def decode(data: str) -> str:
        padded = data + "=" * (4 - len(data) % 4)
        try:
            return base64.urlsafe_b64decode(padded).decode("utf-8")
        except Exception:
            return ""

    def walk(payload: dict[str, Any]) -> dict[str, str]:
        out = {"text": "", "html": ""}
        body = payload.get("body", {})
        if "data" in body:
            mime = payload.get("mimeType", "")
            if mime == "text/plain":
                out["text"] = decode(body["data"])
            elif mime == "text/html":
                out["html"] = decode(body["data"])
        for part in payload.get("parts", []) or []:
            sub = walk(part)
            if sub["text"]:
                out["text"] += sub["text"]
            if sub["html"]:
                out["html"] += sub["html"]
        return out

    return walk(message.get("payload", {}))
