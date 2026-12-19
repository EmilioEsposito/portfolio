"""Plain-text email goes out with a matching, very plain HTML part.

Gmail re-wraps the text part of what it sends at about 70 columns; the HTML
part is what keeps a paragraph in one piece for the reader's mail client.
"""

import base64
import email

from api.src.google.gmail.content import plain_text_as_html
from api.src.google.gmail.service import create_message, create_reply_message

REPLY = (
    "Hi Jane,\n"
    "\n"
    "Quick clarification: your profile lists an August 1 move-in, but this apartment's lease "
    "starts September 1. Would you have flexibility to start on September 1?\n"
    "\n"
    "Click here to book an in-person showing: https://example.com/showings/101-02?t=abc&u=1\n"
    "\n"
    "Example Team\n"
    "team@example.com"
)


def _parts(raw: dict) -> dict[str, str]:
    """The decoded parts of a message as ``create_message`` returns it."""
    message = email.message_from_bytes(base64.urlsafe_b64decode(raw["raw"]))
    assert message.get_content_type() == "multipart/alternative"
    return {
        part.get_content_type(): part.get_payload(decode=True).decode()
        for part in message.get_payload()
    }


def test_each_line_break_is_one_br_and_nothing_else_is_added():
    assert plain_text_as_html("Hi Jane,\n\nSee you Monday.\nThanks") == (
        '<div dir="ltr">Hi Jane,<br>\n<br>\nSee you Monday.<br>\nThanks</div>'
    )


def test_a_paragraph_stays_on_one_line():
    html = plain_text_as_html(REPLY)
    paragraph = next(line for line in html.split("<br>\n") if "Quick clarification" in line)
    assert paragraph.endswith("start on September 1?")
    assert len(paragraph) > 150


def test_text_that_looks_like_markup_is_escaped():
    assert plain_text_as_html("Rent < $1,200 & pets <b>ok</b>") == (
        '<div dir="ltr">Rent &lt; $1,200 &amp; pets &lt;b&gt;ok&lt;/b&gt;</div>'
    )


def test_a_web_address_becomes_a_link():
    html = plain_text_as_html(REPLY)
    assert (
        '<a href="https://example.com/showings/101-02?t=abc&amp;u=1">'
        "https://example.com/showings/101-02?t=abc&amp;u=1</a>"
    ) in html
    # An email address is left as text; mail clients link those themselves.
    assert "<br>\nteam@example.com</div>" in html


def test_punctuation_after_a_web_address_is_not_part_of_the_link():
    assert plain_text_as_html("Book at https://example.com/a. Thanks!") == (
        '<div dir="ltr">Book at <a href="https://example.com/a">https://example.com/a</a>.'
        " Thanks!</div>"
    )
    assert plain_text_as_html("(see https://example.com/a_(b))") == (
        '<div dir="ltr">(see <a href="https://example.com/a_(b)">https://example.com/a_(b)</a>)'
        "</div>"
    )


def test_nested_bullets_keep_their_indent():
    html = plain_text_as_html("- Monday, March 9\n  - 10:00 AM\n\t- 2:00 PM")
    assert html == (
        '<div dir="ltr">- Monday, March 9<br>\n'
        "&nbsp;&nbsp;- 10:00 AM<br>\n"
        "&nbsp;&nbsp;&nbsp;&nbsp;- 2:00 PM</div>"
    )


def test_windows_line_endings_do_not_double_the_breaks():
    assert plain_text_as_html("one\r\ntwo") == '<div dir="ltr">one<br>\ntwo</div>'


def test_a_text_only_email_is_sent_with_both_parts():
    parts = _parts(create_message("team@example.com", "jane@example.com", "Hello", REPLY))
    assert parts["text/plain"] == REPLY
    assert parts["text/html"] == plain_text_as_html(REPLY)


def test_a_reply_keeps_its_thread_headers_and_gets_both_parts():
    raw = create_reply_message(
        "team@example.com", "jane@example.com", "Re: Hello", REPLY, "<a@x>", "<a@x>"
    )
    message = email.message_from_bytes(base64.urlsafe_b64decode(raw["raw"]))
    assert message["In-Reply-To"] == "<a@x>"
    assert message["References"] == "<a@x>"
    assert _parts(raw)["text/html"] == plain_text_as_html(REPLY)


def test_html_a_caller_wrote_is_sent_as_given():
    parts = _parts(
        create_message(
            "team@example.com", "jane@example.com", "Hello", "Hi", message_html="<p>Hi</p>"
        )
    )
    assert parts == {"text/plain": "Hi", "text/html": "<p>Hi</p>"}


def test_non_ascii_text_survives_in_both_parts():
    parts = _parts(create_message("team@example.com", "jane@example.com", "Hello", "Café’s open"))
    assert parts["text/plain"] == "Café’s open"
    assert parts["text/html"] == '<div dir="ltr">Café’s open</div>'
