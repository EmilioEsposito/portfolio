"""Unsigned Clerk webhook requests are rejected without error-level logs."""

from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from api.src.user import routes


@pytest.mark.asyncio
async def test_missing_svix_headers_rejected_at_warning_level(monkeypatch):
    fake_logfire = MagicMock()
    monkeypatch.setattr(routes, "logfire", fake_logfire)
    monkeypatch.setattr(routes, "webhook", MagicMock())

    with pytest.raises(HTTPException) as exc_info:
        await routes.handle_clerk_webhook(
            request=MagicMock(),
            db=MagicMock(),
            svix_id=None,
            svix_timestamp=None,
            svix_signature=None,
        )

    assert exc_info.value.status_code == 400
    fake_logfire.warn.assert_called_once_with("Missing Svix headers")
    fake_logfire.error.assert_not_called()
