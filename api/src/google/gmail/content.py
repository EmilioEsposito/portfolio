"""Deterministic email cleanup shared by the general and Zillow agents."""

from email.utils import parseaddr

from bs4 import BeautifulSoup
from sernia_mcp.clients.email_html import email_body_html as email_body_html
from sernia_mcp.clients.email_html import plain_text_as_html as plain_text_as_html
from sernia_mcp.core.google import _email_cleanup

from api.src.google.common.config import INTERNAL_EMAIL_DOMAIN

_html_to_markdown = _email_cleanup.html_to_markdown
_clean_zillow_email = _email_cleanup.clean_zillow_email
_strip_quoted_replies = _email_cleanup.strip_quoted_replies


def plain_text_from_html(html: str) -> str:
    """Generate the alternative from the same cleaned HTML that Gmail receives."""
    soup = BeautifulSoup(html, "html.parser")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for image in soup.find_all("img"):
        image.replace_with(image.get("alt") or "")
    for link in soup.find_all("a", href=True):
        target = str(link["href"]).strip()
        if target.lower().startswith(("http://", "https://", "mailto:", "tel:")):
            if target != link.get_text().strip():
                link.append(f" ({target})")
    if not soup.get_text(strip=True):
        return ""
    for listing in soup.find_all(["ul", "ol"]):
        start = str(listing.get("start", "1")).strip()
        first = int(start) if len(start) <= 9 and start.isdecimal() else 1
        for index, item in enumerate(listing.find_all("li", recursive=False), first):
            item.insert(0, f"{index}. " if listing.name == "ol" else "- ")
    for block in soup.find_all(
        ["p", "div", "blockquote", "li", "pre", "h1", "h2", "h3", "h4", "h5", "h6"]
    ):
        block.insert_before("\n")
        block.insert_after("\n")
    for row in reversed(soup.find_all("tr")):
        cells = row.find_all(["td", "th"], recursive=False)
        if cells:
            row.replace_with("\n" + " | ".join(cell.get_text().strip() for cell in cells) + "\n")
    for quote in reversed(soup.find_all("blockquote")):
        lines = ["> " + line.strip() for line in quote.get_text().splitlines() if line.strip()]
        quote.replace_with("\n".join(lines))
    return "\n".join(line.rstrip() for line in soup.get_text().splitlines() if line.strip()).strip()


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
