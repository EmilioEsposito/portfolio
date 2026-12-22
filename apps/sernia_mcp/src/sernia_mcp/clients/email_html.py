"""Format plain text and remove page framing from Gmail drafts for both callers."""

from __future__ import annotations

import html as html_lib
import re

from bs4 import BeautifulSoup, Comment, Doctype, NavigableString, Tag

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
_PAGE_ONLY = ["title", "meta", "link", "base", "style", "script"]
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
    # A browser implicitly closes <head> when the body starts. html.parser
    # can nest the message inside it, so remove metadata above and retain
    # the contents of the wrapper even when its closing tag was omitted.
    for tag in soup.find_all(["html", "head", "body"]):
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
