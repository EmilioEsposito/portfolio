"""MCP wrappers for Google read tools and the Gmail draft tool (domain-wide delegation).

Send tools live in ``approvals.py``. A draft has no card: it reaches nobody
until a person sends it from Gmail, and it can be edited or discarded there.
"""

from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from sernia_mcp.core.errors import CoreError
from sernia_mcp.core.google.calendar import list_calendar_events_core
from sernia_mcp.core.google.drive import (
    read_drive_pdf_core,
    read_google_doc_core,
    read_google_sheet_core,
    search_drive_core,
)
from sernia_mcp.core.google.gmail import (
    read_email_core,
    read_email_thread_core,
    save_email_draft_core,
    search_emails_core,
)
from sernia_mcp.identity import resolve_user_email_for_request
from sernia_mcp.server import mcp

# What a client is told about the draft tool, so its permission settings can
# tell it from a send: it writes, but only to the team's own mailbox.
_SAVES_A_DRAFT = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)


@mcp.tool
async def google_search_emails(query: str, max_results: int = 10) -> str:
    """Search Gmail using full Gmail search syntax.

    Examples: ``from:john subject:rent``, ``in:inbox is:unread``, ``newer_than:7d``.
    Returns message IDs, thread IDs, and snippets.
    """
    try:
        return await search_emails_core(
            query,
            user_email=resolve_user_email_for_request(),
            max_results=max_results,
        )
    except CoreError as e:
        raise ToolError(f"google_search_emails failed: {e}") from e


@mcp.tool
async def google_read_email(message_id: str) -> str:
    """Read a full email by its Gmail message ID.

    Args:
        message_id: Gmail message ID (from ``google_search_emails`` output).
    """
    try:
        return await read_email_core(
            message_id,
            user_email=resolve_user_email_for_request(),
        )
    except CoreError as e:
        raise ToolError(f"google_read_email failed: {e}") from e


@mcp.tool
async def google_search_drive(query: str, max_results: int = 20) -> str:
    """Search Google Drive for files and folders.

    The query matches both file names and full-text content. Returns
    formatted results with the file ID needed by ``google_read_sheet``,
    ``google_read_doc``, ``google_read_pdf``, etc.

    Args:
        query: Search text. Matches file names AND content.
        max_results: Maximum results to return (default 20).
    """
    try:
        return await search_drive_core(
            query,
            user_email=resolve_user_email_for_request(),
            max_results=max_results,
        )
    except CoreError as e:
        raise ToolError(f"google_search_drive failed: {e}") from e


@mcp.tool
async def google_read_sheet(
    file_id: str,
    sheet_name: str | None = None,
    range: str | None = None,
) -> str:
    """Read values from a Google Sheet.

    Output is a pipe-delimited table capped at 100 data rows / 8000 chars.
    For larger sheets, pass ``range`` to slice (e.g. ``"A1:D200"``). On an
    invalid sheet name or range, the tool falls back to listing the
    available sheet names so you can retry without guessing.

    Args:
        file_id: Drive file ID (from ``google_search_drive``).
        sheet_name: Optional tab name. Defaults to the first sheet.
        range: Optional A1 range (e.g. ``"A1:D20"``). Without it, reads the full
            tab if its grid fits 50,000 rows and 1,000,000 cells. Each read must
            fit 8 MiB. If too large, request smaller ranges.
    """
    try:
        return await read_google_sheet_core(
            file_id,
            user_email=resolve_user_email_for_request(),
            sheet_name=sheet_name,
            range=range,
        )
    except CoreError as e:
        raise ToolError(f"google_read_sheet failed: {e}") from e


@mcp.tool
async def google_read_doc(file_id: str) -> str:
    """Read the text content of a Google Doc.

    Args:
        file_id: The Google Drive file ID (from ``google_search_drive``).
    """
    try:
        return await read_google_doc_core(
            file_id,
            user_email=resolve_user_email_for_request(),
        )
    except CoreError as e:
        raise ToolError(f"google_read_doc failed: {e}") from e


@mcp.tool
async def google_read_pdf(file_id: str) -> str:
    """Read text from a Drive PDF up to 25 MiB. Extraction stops at 100 pages
    or 8,000 characters.

    If the file ID actually points at a Google Doc (not a PDF), the call
    transparently falls back to ``google_read_doc``. Image-based PDFs
    return a "no extractable text" notice — pypdf does not OCR.

    Args:
        file_id: The Google Drive file ID (from ``google_search_drive``).
    """
    try:
        return await read_drive_pdf_core(
            file_id,
            user_email=resolve_user_email_for_request(),
        )
    except CoreError as e:
        raise ToolError(f"google_read_pdf failed: {e}") from e


@mcp.tool
async def google_read_email_thread(thread_id: str) -> str:
    """Read all messages in a Gmail thread, in chronological order.

    Each message is rendered with From / To / Date / Subject and its
    Message ID — pass that ID as ``reply_to_message_id`` to
    ``google_save_email_draft`` to draft a reply within the thread.

    Args:
        thread_id: Gmail thread ID (from ``google_search_emails`` or
            ``google_read_email`` output).
    """
    try:
        return await read_email_thread_core(
            thread_id,
            user_email=resolve_user_email_for_request(),
        )
    except CoreError as e:
        raise ToolError(f"google_read_email_thread failed: {e}") from e


@mcp.tool(annotations=_SAVES_A_DRAFT)
async def google_save_email_draft(
    to: list[str],
    subject: str,
    body: str,
    body_html: str = "",
    cc: list[str] | None = None,
    reply_to_message_id: str = "",
    draft_id: str = "",
) -> str:
    """Save an email as a draft in Gmail for a person to review and send. Nothing is sent.

    Use this when asked for a draft in Gmail, or when the person wants to
    send the email themselves. There is no approval card, for any recipient.
    To send the email now, use ``google_send_email`` instead.

    A new email is saved in Gmail Drafts. A reply is saved in the thread of
    the message it answers. Tell the person which mailbox the draft is in and
    give them the link from the result.

    Args:
        to: Recipient email addresses. May be an empty list, to leave the
            recipient for the person to fill in.
        subject: Email subject. For a reply, use the original subject with
            "Re: " in front, or Gmail will not keep it in the thread.
        body: Plain-text body. Always required.
        body_html: Optional HTML body, for rich formatting (tables, links,
            headings, lists). Inline CSS only. Always also give a sensible
            plain-text ``body``.
        cc: Optional Cc email addresses.
        reply_to_message_id: Optional Gmail message ID to reply to (from
            ``google_search_emails``, ``google_read_email`` or
            ``google_read_email_thread``).
        draft_id: Optional draft ID from an earlier ``google_save_email_draft``
            result. Given, that draft is replaced whole, so pass every field
            again, not only what changed. Use it to revise a draft instead of
            leaving a second one beside it.
    """
    try:
        draft = await save_email_draft_core(
            to=to,
            subject=subject,
            body=body,
            user_email=resolve_user_email_for_request(),
            body_html=body_html or None,
            cc=cc,
            reply_to_message_id=reply_to_message_id or None,
            draft_id=draft_id or None,
        )
    except CoreError as e:
        raise ToolError(f"google_save_email_draft failed: {e}") from e
    return (
        f"Draft {'replaced' if draft.replaced else 'saved'} in {draft.mailbox} "
        f"(draft ID: {draft.draft_id or 'unknown'}). Nothing was sent.\n"
        f"{'It is at the bottom of the thread' if draft.in_thread else 'It is in Drafts'}: "
        f"{draft.link}"
    )


@mcp.tool
async def google_list_calendar_events(
    days_ahead: int = 7,
    days_behind: int = 0,
) -> str:
    """List the user's primary-calendar events around now.

    Always includes today (window starts at midnight ET of
    ``today - days_behind``, ends at ``now + days_ahead``).

    Args:
        days_ahead: Days forward from now (default 7).
        days_behind: Days backward from today's midnight (default 0 — today only).
    """
    try:
        return await list_calendar_events_core(
            user_email=resolve_user_email_for_request(),
            days_ahead=days_ahead,
            days_behind=days_behind,
        )
    except CoreError as e:
        raise ToolError(f"google_list_calendar_events failed: {e}") from e
