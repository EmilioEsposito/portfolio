"""Model-written HTML email goes out as body content only, like mail written in Gmail.

A model tends to write a whole page with a padded, styled ``<body>``. Gmail
keeps those body styles on a box around the message, so the email arrived
indented and in the model's font.
"""

import base64
import email

import pytest
from fastapi import HTTPException

from api.src.google.gmail.content import email_body_html
from api.src.google.gmail.service import create_message, create_reply_message

# The shape of a leasing checklist Sernia AI sent, with made-up words.
PAGE = (
    "<!DOCTYPE html>\n"
    "<html><head><meta charset='utf-8'><title>Checklist</title>"
    "<style>p { color: red; }</style></head>\n"
    '<body style="margin:0; padding:24px 32px; font-family:Arial, Helvetica, sans-serif; '
    'color:#202124; background:#ffffff; font-size:14px; line-height:1.55;">\n'
    "<!-- greeting -->\n"
    '<p style="margin:0 0 14px;">Hi Jane!</p>\n'
    '<ol style="margin:6px 0 18px; padding-left:28px;">'
    '<li style="padding-left:6px;"><strong>Pay the deposit</strong></li></ol>\n'
    "</body></html>"
)


def _html_part(raw: dict) -> str:
    message = email.message_from_bytes(base64.urlsafe_b64decode(raw["raw"]))
    html = [p for p in message.get_payload() if p.get_content_type() == "text/html"]
    return html[0].get_payload(decode=True).decode()


def test_a_whole_page_becomes_the_body_content_alone():
    assert email_body_html(PAGE) == (
        '<p style="margin:0 0 14px;">Hi Jane!</p>\n'
        '<ol style="margin:6px 0 18px; padding-left:28px;">'
        '<li style="padding-left:6px;"><strong>Pay the deposit</strong></li></ol>'
    )


def test_a_fragment_is_returned_exactly_as_given():
    fragment = (
        '<p>Hi Jane,</p><ul><li>Keys at <a href="https://example.com">the office</a><br></li></ul>'
    )
    assert email_body_html(fragment) is fragment


def test_a_wrapper_around_the_whole_message_loses_its_frame_and_keeps_the_rest():
    html = (
        '<div dir="ltr" align="center" style="max-width:600px; margin:0 auto; padding:20px; '
        "font-family:Georgia; font-size:15px; color:#333; background-color:#f6f6f6; "
        'border:1px solid #ddd; direction:ltr">'
        "<p>Hi Jane,</p><p>See you Monday.</p></div>"
    )
    assert email_body_html(html) == (
        '<div dir="ltr" style="direction:ltr"><p>Hi Jane,</p><p>See you Monday.</p></div>'
    )


def test_nested_wrappers_each_lose_their_frame():
    html = (
        '<div style="background:#eee; padding:24px">'
        '<div style="max-width:560px; margin:0 auto; background:#fff; padding:16px">'
        "<p>Hi</p></div></div>"
    )
    assert email_body_html(html) == "<div><div><p>Hi</p></div></div>"


def test_a_center_wrapper_is_removed():
    assert email_body_html("<center><p>Hi</p></center>") == "<p>Hi</p>"


def test_a_box_beside_other_content_is_part_of_the_message_and_stays():
    html = '<p>Hi Jane,</p><div style="padding:8px; background:#fff3cd">Rent is due Friday.</div>'
    assert email_body_html(html) is html


def test_a_table_keeps_its_borders_and_padding():
    html = (
        "<html><body>"
        '<table style="border-collapse:collapse; width:100%">'
        '<tr><td style="border:1px solid #ccc; padding:6px">1A</td></tr></table>'
        "</body></html>"
    )
    assert email_body_html(html) == (
        '<table style="border-collapse:collapse; width:100%">'
        '<tr><td style="border:1px solid #ccc; padding:6px">1A</td></tr></table>'
    )


def test_an_email_is_sent_with_the_body_content_only():
    raw = create_message("team@example.com", "jane@example.com", "Checklist", "Hi Jane!", PAGE)
    html = _html_part(raw)
    assert html == email_body_html(PAGE)
    assert "<body" not in html and "padding:24px" not in html and "font-family" not in html


def test_a_reply_is_sent_with_the_body_content_only():
    raw = create_reply_message(
        "team@example.com",
        "jane@example.com",
        "Re: Checklist",
        "Hi Jane!",
        "<a@x>",
        "<a@x>",
        message_html=PAGE,
    )
    assert _html_part(raw) == email_body_html(PAGE)


@pytest.mark.parametrize(
    "html",
    [
        "<html><head><style>p{}</style></head><body></body></html>",
        "<!-- empty -->",
        "  \t",
        "<ol><li></li></ol>",
        "<p>&nbsp;<br></p>",
    ],
)
def test_an_empty_rich_message_cannot_switch_to_plain_text(html):
    with pytest.raises(HTTPException) as error:
        create_message("team@example.com", "jane@example.com", "Hello", "Other words", html)
    assert error.value.status_code == 422


@pytest.mark.parametrize(
    "html",
    [
        "<head><p>Hello</p><p>Jane</p>",
        "<p>Hello</p><head><p>Jane</p>",
        "<html><head><title>Title</title></head><body><p>Hello</p><p>Jane</p></body></html>",
    ],
)
def test_only_the_rich_message_supplies_both_parts(html):
    raw = create_message("team@example.com", "jane@example.com", "Notice", "Other words", html)
    assert _html_part(raw) == "<p>Hello</p><p>Jane</p>"
    plain, _ = email.message_from_bytes(base64.urlsafe_b64decode(raw["raw"])).get_payload()
    assert plain.get_payload(decode=True).decode().split() == ["Hello", "Jane"]


def test_rich_reply_preserves_links_lists_tables_and_quoted_mail():
    html = (
        '<p>See <a href="https://example.com/a?b=1&amp;c=2">the plan</a>.</p>'
        '<ol start="3"><li>First <b>step</b></li><li>Next step</li></ol>'
        "<table><tr><td>Unit</td><td>3</td></tr><tr><td>Floor</td><td>2</td></tr></table>"
        "<blockquote>Forwarded message<br>From Pat<br>Monday at <i>noon</i>.</blockquote>"
    )
    raw = create_reply_message(
        "a@example.com",
        "b@example.com",
        "Re: Hi",
        "Other words",
        "<first@x>",
        "<first@x>",
        message_html=html,
    )
    msg = email.message_from_bytes(base64.urlsafe_b64decode(raw["raw"]))
    plain = msg.get_payload()[0].get_payload(decode=True).decode()
    assert msg["In-Reply-To"] == "<first@x>"
    assert _html_part(raw) == html
    assert "Other words" not in plain
    assert "the plan" in plain and "https://example.com/a?b=1&c=2" in plain
    assert "3. First step\n4. Next step" in plain
    assert "Unit | 3" in plain and "Floor | 2" in plain
    assert "> Forwarded message\n> From Pat\n> Monday at noon." in plain
