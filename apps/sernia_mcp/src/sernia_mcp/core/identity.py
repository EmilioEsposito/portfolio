"""Clerk identity rules shared by the API and standalone connector."""


def is_clerk_test_email(email: str) -> bool:
    """Clerk reserves this marker anywhere in an address, including suffixed tags."""
    return "+clerk_test" in email.casefold()
