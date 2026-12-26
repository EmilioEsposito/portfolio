from __future__ import annotations

import asyncio
import logging
import os
import warnings
from collections.abc import Callable
from contextvars import ContextVar

import logfire
from logfire import LogfireLoggingHandler
from logfire.sampling import TailSamplingSpanInfo
from logfire.types import ExceptionCallbackHelper
from opentelemetry import trace as otel_trace
from opentelemetry.propagate import set_global_textmap
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from api.src.utils.llm_cost_breakdown import BilledCostSpanProcessor, CostBreakdownSpanProcessor

_CONFIGURED: bool = False
_CONFIGURED_MODE: str | None = None  # e.g. "prod", "test"


# ---------------------------------------------------------------------------
# Log Level Escalation Rules
# ---------------------------------------------------------------------------
# Each rule: (substring_to_match, target_level)
# First matching rule wins. Add new rules as needed.
_LOG_LEVEL_RULES: list[tuple[str, int]] = [
    ("was missed by", logging.ERROR),  # APScheduler misfires → ERROR
    ("Failed to retrieve history after", logging.INFO),  # downgrade pubsub retries to INFO
    # ("rate limit", logging.WARNING),  # Example: API rate limiting
]


class _RuleBasedLoggingHandler(LogfireLoggingHandler):
    """LogfireLoggingHandler that applies log level rules before forwarding to Logfire."""

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        for pattern, level in _LOG_LEVEL_RULES:
            if pattern in msg:
                record.levelno = level
                record.levelname = logging.getLevelName(level)
                break  # First match wins
        super().emit(record)


# Set around work that makes up for some cancellations by itself. Asked when one happens,
# it says whether that is one of them, so nobody has to act on it.
cancellation_is_routine: ContextVar[Callable[[], bool] | None] = ContextVar(
    "cancellation_is_routine", default=None
)


def _lower_routine_cancellation(helper: ExceptionCallbackHelper) -> None:
    """Every span that a cancellation passes through would otherwise be an error."""
    is_routine = cancellation_is_routine.get()
    if is_routine and isinstance(helper.exception, asyncio.CancelledError) and is_routine():
        helper.level = "warning"


def _drop_dbos_sqlalchemy_sys_traces(span_info: TailSamplingSpanInfo) -> float:
    """
    Tail-sampling callback to drop 90% of DBOS SQLAlchemy internal DB chatter (`*_dbos_sys`) while preserving other traces.
    """
    attrs = span_info.span.attributes or {}
    db_name = attrs.get("db.name") or attrs.get("db.instance")
    span_name = (getattr(span_info.span, "name", "") or "").lower()
    statement = attrs.get("db.statement")
    statement_l = str(statement).lower() if statement is not None else ""

    is_dbos_sys = (
        (db_name is not None and "dbos_sys" in str(db_name))
        or ("dbos_sys" in span_name)
        or ("dbos_sys" in statement_l)
    )
    if is_dbos_sys:
        return 0.10  # 10% chance of keeping DBOS internal DB chatter

    # Buffer until end so we can decide with full attributes, then include.
    return 1.0 if span_info.event == "end" else 0.0


def resolve_environment(environment: str | None = None) -> str:
    """Resolve the Logfire `environment` label, treating empty as unset.

    `RAILWAY_ENVIRONMENT_NAME` is *absent* on a bare local checkout but is set to an
    empty string by the worktree launcher (`scripts/worktree.py`) to mean "not hosted" —
    app code elsewhere tests it for truthiness, so both spellings mean local. A `getenv`
    default only fires when the variable is absent, so an empty value used to reach
    Logfire as `environment=""` and be stored as NULL. The "Error-level records
    (non-local)" alert counts a NULL environment as non-local, so local dev errors
    fired it. Collapse both spellings of unset to "local" instead.
    """
    return environment or os.getenv("RAILWAY_ENVIRONMENT_NAME") or "local"


def ensure_logfire_configured(
    *,
    mode: str = "prod",
    service_name: str = "fastapi",
    environment: str | None = None,
) -> None:
    """
    Configure Logfire exactly once per process.

    - **prod mode**: send traces/logs to Logfire (default behavior in app runtime)
    - **test mode**: do not send to Logfire; show console output

    This exists because different entrypoints (FastAPI app, migrations, standalone scripts/tests)
    may import different modules first, but we only want one Logfire initialization per boot.
    """
    global _CONFIGURED, _CONFIGURED_MODE
    if _CONFIGURED:
        return

    # OpenTelemetry can emit a noisy warning when some instrumentations try to set attributes
    # on spans after they've been ended (common with buffering/dropping processors).
    warnings.filterwarnings("ignore", message=r".*Setting attribute on ended span\..*")

    # In some environments this message is emitted via stdlib logging with a minimal formatter
    # so it shows up as a bare line. Filter it at the root logger to keep other warnings intact.
    class _DropEndedSpanNoise(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
            msg = record.getMessage()
            return msg.strip() != "Setting attribute on ended span."

    _noise_filter = _DropEndedSpanNoise()
    logging.getLogger().addFilter(_noise_filter)
    logging.getLogger("opentelemetry.sdk.trace").addFilter(_noise_filter)

    env_name = resolve_environment(environment)

    # Do not read a caller's `baggage` header. Logfire would copy it onto our records, and
    # the software factory passes some attributes on to a public place. This has to come
    # before `logfire.configure`, which wraps it so that a caller's trace ID does not count.
    set_global_textmap(TraceContextTextMapPropagator())

    if mode == "test":
        logfire.configure(
            send_to_logfire=False,
            console=logfire.ConsoleOptions(colors="auto"),
            sampling=logfire.SamplingOptions(head=1.0, tail=_drop_dbos_sqlalchemy_sys_traces),
        )
    else:
        logfire.configure(
            service_name=service_name,
            environment=env_name,
            # Railway's image has no Git history, which Logfire would read this from. With it,
            # the software factory knows if an error still happens after its fix.
            service_version=os.getenv("RAILWAY_GIT_COMMIT_SHA") or None,
            # "if-token-present": identical to True wherever LOGFIRE_TOKEN is
            # set (Railway, local dev), but doesn't raise in tokenless
            # environments like GitHub Actions — send_to_logfire=True crashes
            # at import time there ("You are not logged into Logfire").
            send_to_logfire="if-token-present",
            distributed_tracing=False,
            advanced=logfire.AdvancedOptions(exception_callback=_lower_routine_cancellation),
            sampling=logfire.SamplingOptions(head=1.0, tail=_drop_dbos_sqlalchemy_sys_traces),
        )

    # Capture Python standard library logging (includes APScheduler, third-party libs, etc.)
    # Uses custom handler that applies log level rules (see _LOG_LEVEL_RULES above)
    logging.getLogger().addHandler(_RuleBasedLoggingHandler(level=logging.INFO))

    # Make a gateway's billed cost win over pydantic-ai's list-price estimate
    # on `operation.cost`, then enrich LLM call spans with per-token-bucket
    # cost attributes so the Logfire "Cost By Token Type" panel can sum them
    # directly without a hard-coded per-model pricing table in SQL. Order
    # matters: the breakdown reads `operation.cost`.
    tracer_provider = otel_trace.get_tracer_provider()
    if hasattr(tracer_provider, "add_span_processor"):
        tracer_provider.add_span_processor(BilledCostSpanProcessor())
        tracer_provider.add_span_processor(CostBreakdownSpanProcessor())

    _CONFIGURED = True
    _CONFIGURED_MODE = mode
