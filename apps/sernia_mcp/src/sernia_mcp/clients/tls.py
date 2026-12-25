"""Classify failed outbound certificate checks without logging request details."""

import ssl
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Lock
from time import monotonic
from typing import Literal

import logfire

type Provider = Literal["twilio_studio", "quo", "clickup"]

# A Studio outage affects sends and reconciliation across many deliveries.
# Report it immediately, then at most once an hour per provider in this process.
_ALERT_INTERVAL = 60 * 60
_next_alert: dict[Provider, float] = {}
_alert_lock = Lock()


def report_certificate_failure(provider: Provider, error: Exception) -> bool:
    """Return True for certificate errors, including ones already reported."""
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
            with _alert_lock:
                now = monotonic()
                if provider in _next_alert and now < _next_alert[provider]:
                    return True
                _next_alert[provider] = now + _ALERT_INTERVAL
            logfire.error(
                "Outbound TLS certificate verification failed",
                provider=provider,
                failure_category="certificate_verification",
            )
            return True
        nested = (cause.__cause__ or cause.__context__, getattr(cause, "reason", None), *cause.args)
        pending.extend(item for item in nested if isinstance(item, BaseException))
    return False


@contextmanager
def observe_tls(provider: Provider) -> Iterator[None]:
    """Leave the original exception and the caller's retry policy intact."""
    try:
        yield
    except Exception as exc:
        report_certificate_failure(provider, exc)
        raise
