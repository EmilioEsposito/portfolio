"""Shared recipient rules for the API and connector."""

import pytest

from sernia_mcp.core.errors import ValidationError
from sernia_mcp.core.google.recipients import all_internal_emails, validate_recipients


def test_all_must_be_bare_addresses_at_the_exact_domain():
    to = ["first.last+tag@example.test", "ops@EXAMPLE.TEST"]
    validate_recipients(to)
    assert all_internal_emails(to, "Example.Test")
    assert not all_internal_emails(to, "")
    for outside in ["outside@example.test.invalid", "out@sub.example.test", "out@other.test"]:
        validate_recipients([outside])
        assert not all_internal_emails([outside, *to], "example.test")


@pytest.mark.parametrize(
    "to",
    [
        [],
        [""],
        ["@example.test"],
        ["=?utf-8?Q?name?=@example.test"],
        ["user@example.test", ""],
        ["first..last@example.test"],
        ["a" * 65 + "@example.test"],
        ["<user@example.test>"],
        ["Name <outside@other.test> user@example.test"],
        ["outside@other.test,user@example.test"],
        ["outside@other.test;user@example.test"],
        ["outside@other.test\nBcc:user@example.test"],
        ["outside@other.test@example.test"],
        ["outside@other.test (user@example.test)"],
        ["user@example.test\r"],
        ["user@-example.test"],
        ["user@\uff45xample.test"],
        ["user@examplE.test."],
    ],
)
def test_malformed_recipients_are_never_internal(to):
    assert not all_internal_emails(to, "example.test")
    with pytest.raises(ValidationError):
        validate_recipients(to)
