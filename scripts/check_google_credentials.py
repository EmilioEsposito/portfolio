"""Validate Google credentials offline with pnpm api:python -m scripts.check_google_credentials."""

import os

from api.src.google.common.service_account_auth import (
    get_delegated_credentials,
    get_service_credentials,
)


def main() -> None:
    """Check construction only. Do not log the account, delegated identity or provider errors."""
    try:
        get_service_credentials()
        if email := os.getenv("TEST_DELEGATION_EMAIL"):
            get_delegated_credentials(email)
    except Exception:
        raise SystemExit(
            "Google credential validation failed. Check the backend settings."
        ) from None
    print("Google credentials loaded" + (" with delegation" if email else ""))


if __name__ == "__main__":
    main()
