"""Classify failed outbound certificate checks without logging request details."""

import ssl
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal

import logfire

type Provider = Literal["twilio_studio", "quo", "clickup"]


def report_certificate_failure(provider: Provider, error: Exception) -> None:
    # HTTPX chains ConnectError through httpcore. Requests can wrap the SSL
    # exception in urllib3's MaxRetryError.reason and SSLError.args instead.
    pending: list[BaseException] = [error]
    seen: set[int] = set()
    while pending:
        cause = pending.pop()
        if id(cause) in seen:
            continue
        seen.add(id(cause))
        if isinstance(cause, ssl.SSLCertVerificationError):
            logfire.error(
                "Outbound TLS certificate verification failed",
                provider=provider,
                failure_category="certificate_verification",
            )
            return
        nested = (cause.__cause__ or cause.__context__, getattr(cause, "reason", None), *cause.args)
        pending.extend(item for item in nested if isinstance(item, BaseException))


@contextmanager
def observe_tls(provider: Provider) -> Iterator[None]:
    """Leave the original exception and the caller's retry policy intact."""
    try:
        yield
    except Exception as exc:
        report_certificate_failure(provider, exc)
        raise
