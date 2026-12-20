"""Deterministic email cleanup shared by the general and Zillow agents."""

from email.utils import parseaddr

from sernia_mcp.clients.email_html import email_body_html as email_body_html
from sernia_mcp.clients.email_html import plain_text_as_html as plain_text_as_html
from sernia_mcp.core.google import _email_cleanup

from api.src.google.common.config import INTERNAL_EMAIL_DOMAIN

_html_to_markdown = _email_cleanup.html_to_markdown
_clean_zillow_email = _email_cleanup.clean_zillow_email
_strip_quoted_replies = _email_cleanup.strip_quoted_replies


def _is_zillow_content(from_addr: str = "", content: str = "") -> bool:
    """Return True if this email appears to be from Zillow.

    Never true for email we sent. Our replies quote the lead's Zillow message
    underneath, and the Zillow cleaner keeps only what follows the last
    "[Name] says:" line — in a reply that is the quoted history, so the reply
    itself would be thrown away.
    """
    if parseaddr(from_addr)[1].lower().endswith(f"@{INTERNAL_EMAIL_DOMAIN}"):
        return False
    return _email_cleanup.is_zillow_content(from_addr, content)
