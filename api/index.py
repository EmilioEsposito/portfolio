import asyncio
import os

import logfire

# NOTE: the SERNIA_ANTHROPIC_API_KEY -> ANTHROPIC_API_KEY bridge lives in
# api/__init__.py so every entry point (app, pytest, scripts) gets it.
from api.src.utils.logfire_config import ensure_logfire_configured, resolve_environment

ensure_logfire_configured(mode="prod", service_name="fastapi")
logfire.info("STARTUP0: FastAPI index.py starting...")

# --- Logfire Instrumentation ---
# AI/LLM Instrumentation
logfire.instrument_pydantic_ai()  # PydanticAI agent tracing
logfire.instrument_openai()  # Direct OpenAI SDK calls (completions, embeddings, etc.)

# HTTP Client Instrumentation
logfire.instrument_httpx()  # Async HTTP client used throughout the app
logfire.instrument_requests()  # Sync requests library (used by Google APIs, etc.)

# Database Instrumentation
# asyncpg instrumentation is noisy with DBOS; rely on SQLAlchemy instead
# logfire.instrument_asyncpg()  # Low-level asyncpg driver tracing
# SQLAlchemy instrumentation for query-level tracing (app engines only)
with logfire.span("Database"):
    from api.src.database.database import check_database_connections, sync_engine
    from api.src.database.database import engine as async_engine

    engines_to_instrument = [async_engine]
    if sync_engine is not None:
        engines_to_instrument.append(sync_engine)

    logfire.instrument_sqlalchemy(engines=engines_to_instrument)

# Validation Instrumentation
# logfire.instrument_pydantic()  # Pydantic model validation tracing. Commented out because it's very verbose.

logfire.info("Logfire configured with comprehensive instrumentation")

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sernia_mcp.request_limits import DEFAULT_BODY_BYTES, RequestBodyLimit
from starlette.middleware.sessions import SessionMiddleware
from starlette.types import Scope

from api.src.portfolio.public_ai_guard import PUBLIC_PATHS, PublicAIGuard
from api.src.utils.automation import background_automation_enabled

logfire.info("STARTUP1")

# Import from api.src
with logfire.span("Creating AI Agent Routes"):
    from api.src.portfolio.routes import router as portfolio_router
    from api.src.sernia_ai.routes import router as sernia_ai_router
from api.src.agent_conversations.routes import router as agent_conversations_router
from api.src.apscheduler_service.routes import router as apscheduler_router
from api.src.apscheduler_service.service import (
    get_scheduler,
    register_hello_apscheduler_jobs,
    remove_retired_jobs,
)
from api.src.clickup.service import register_clickup_apscheduler_jobs
from api.src.contact.routes import router as contact_router
from api.src.cron import router as cron_router
from api.src.google.common.routes import router as google_router
from api.src.open_phone import routes as open_phone_routes
from api.src.push.routes import router as push_router
from api.src.rental_listings.routes import router as rental_listings_router
from api.src.schedulers.routes import router as schedulers_router
from api.src.sernia_ai.agent_messaging.routes import callbacks as agent_messaging_callbacks
from api.src.sernia_ai.config import WORKSPACE_PATH

# DBOS DISABLED: $75/month DB keep-alive costs too high for hobby project.
# See api/src/schedulers/README.md for re-enabling instructions.
# from api.src.dbos_service.routes import router as dbos_router
# from api.src.dbos_service.dbos_config import launch_dbos, shutdown_dbos
# from api.src.dbos_service.dbos_scheduler import capture_scheduled_workflows
# from api.src.clickup.service import register_clickup_dbos_jobs
from api.src.sernia_ai.memory import initialize_workspace
from api.src.sernia_ai.tools.code_tools import shutdown_code_sandbox, warm_code_sandbox
from api.src.sernia_ai.triggers.scheduled_triggers import register_scheduled_triggers
from api.src.sernia_mcp_host.host import with_mcp_host
from api.src.showing_bookings.calendar_callback import (
    CALLBACK_URL_PATTERN as SHOWING_CALLBACK_URL_PATTERN,
)
from api.src.showing_bookings.calendar_callback import (
    callback_router as showing_bookings_callback_router,
)
from api.src.showing_bookings.mcp_routes import mcp_router as showing_bookings_mcp_router
from api.src.showing_bookings.public_routes import (
    public_router as showing_bookings_public_router,
)
from api.src.showing_bookings.routes import router as showing_bookings_router
from api.src.team_tasks.routes import router as team_tasks_router
from api.src.user.routes import router as user_router
from api.src.zillow_leads.inbox import router as zillow_leads_inbox_router
from api.src.zillow_leads.settings import router as zillow_leads_router

# from api.src.future_features.schema import Query as FutureQuery, Mutation as FutureMutation
# from api.src.another_feature.schema import Query as AnotherQuery, Mutation as AnotherMutation


# Verify critical environment variables
required_env_vars = {
    "SESSION_SECRET_KEY": (
        "Required for secure session handling. Generate unique values for each environmen!:\n"
    ),
    "GOOGLE_OAUTH_CLIENT_ID": ("Required for Google OAuth. Set up in Google Cloud Console.\n"),
    "GOOGLE_OAUTH_CLIENT_SECRET": ("Required for Google OAuth. Set up in Google Cloud Console.\n"),
    "GOOGLE_OAUTH_REDIRECT_URI": (
        "Required for Google OAuth. Must match the URIs configured in Google Cloud Console.\n"
    ),
    "SERNIA_TEAM_PHONE": (
        "The Sernia Capital Team line in E.164, shown to Zillow leads. Kept out of the repo.\n"
    ),
    "TWILIO_ESCALATION_FROM_NUMBER": (
        "Caller ID for emergency escalation calls, in E.164. Kept out of the repo.\n"
    ),
}
# Environments without a Quo subscription can still run. The webhook handler
# rejects requests with 403 when its signing key is absent.

missing_vars = []
for var, description in required_env_vars.items():
    if not os.getenv(var):
        missing_vars.append(f"- {var}:\n{description}\n")

if missing_vars:
    raise ValueError("Missing required environment variables:\n\n" + "\n".join(missing_vars))

# --- Lifespan Event Handler ---

# DBOS DISABLED: $75/month DB keep-alive costs too high for hobby project.
# See api/src/schedulers/README.md for re-enabling instructions.
# def _dbos_startup_sync() -> None:
#     """
#     Start DBOS without blocking FastAPI startup.
#
#     NOTE: This runs in a background thread via asyncio.to_thread(), because DBOS
#     startup is expected to take a while and is synchronous.
#     """
#     try:
#         with logfire.span("dbos_startup"):
#             with logfire.span("launch_dbos"):
#                 launch_dbos()
#             with logfire.span("register_clickup_dbos_jobs"):
#                 register_clickup_dbos_jobs()  # just make sure the service module is imported
#
#         # Keep existing behavior, but run it after DBOS is up and off the main startup path.
#         logfire.info("DBOS background startup completed successfully.")
#     except Exception as e:
#         # Don't take down the API if DBOS fails to launch; log loudly instead.
#         logfire.exception(f"DBOS background startup failed: {e}")


async def _apscheduler_startup_async() -> None:
    """
    Start APScheduler without blocking FastAPI startup.

    NOTE: APScheduler is an AsyncIO scheduler, so we keep this on the main event loop
    (do NOT run it in a background thread).
    """
    try:
        with logfire.span("apscheduler_startup"):
            apscheduler = get_scheduler()
            register_hello_apscheduler_jobs()
            # Register production scheduled jobs (moved from DBOS)
            register_clickup_apscheduler_jobs()
            await register_scheduled_triggers()
            from api.src.zillow_leads.queue import (
                register_zillow_email_queue,
            )

            register_zillow_email_queue()
            from api.src.open_phone.escalation_delivery import register_escalation_recovery

            register_escalation_recovery()
            from api.src.showing_bookings.holds import register_job as register_showing_notices

            register_showing_notices()
            from api.src.showing_bookings.lead_contacts import (
                register_job as register_lead_contacts,
            )

            register_lead_contacts()
            from api.src.sernia_ai.agent_messaging.worker import (
                register as register_agent_messaging,
            )

            register_agent_messaging()
            from api.src.apscheduler_service.wakeups import register_catch_up

            register_catch_up()

        # Start the scheduler AFTER the span closes and with a clean OTel context.
        # APScheduler's internal event loop inherits the current trace context —
        # if started inside a span, all its internal DB polling (job store SELECTs/UPDATEs)
        # become children of that span forever, producing orphaned spans in Logfire.
        from opentelemetry import context as otel_context

        token = otel_context.attach(otel_context.Context())
        try:
            if not apscheduler.running:
                apscheduler.start()
        finally:
            otel_context.detach(token)
        remove_retired_jobs(apscheduler)

        logfire.info("APScheduler background startup completed successfully.")
    except Exception as e:
        logfire.exception(f"APScheduler background startup failed: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup logic
    with logfire.span("LIFESPAN: FastAPI index.py"):
        try:
            await initialize_workspace(WORKSPACE_PATH)
            # The harness `Skills` capability reads the workspace skills at the
            # start of every agent run, so no explicit post-sync reload is needed.

            # Clean up stale DuckDB/CSV data from previous conversations
            from api.src.sernia_ai.tools.duckdb_tools import cleanup_stale_data

            cleanup_stale_data(max_age_hours=24)

            # Skip DB connection test in local dev to speed up hot reloads.
            # Each test opens a fresh TCP+TLS connection to Neon (~1-2s each, run
            # sequentially for sync + async engines = ~3-5s blocked startup).
            # On Railway the test still runs so a bad deploy fails the health check.
            if is_hosted:
                await check_database_connections()
            else:
                logfire.info("Skipping DB connection test (local dev)")

            # Sernia AI's run_python sandbox runs a bundled worker binary. Prove it
            # runs in this image on Railway so a bad deploy fails the health check;
            # locally the pool starts on first use.
            if is_hosted:
                await warm_code_sandbox()

            # Start APScheduler in the background so FastAPI can begin serving immediately.
            if background_automation_enabled():
                app.state.apscheduler_startup_task = asyncio.create_task(
                    _apscheduler_startup_async()
                )
            else:
                logfire.info(
                    "Background automation disabled; recurring jobs and startup catch-up skipped"
                )

            # DBOS DISABLED: $75/month DB keep-alive costs too high for hobby project.
            # See api/src/schedulers/README.md for re-enabling instructions.
            # # IMPORTANT: Capture scheduled workflow info BEFORE launch_dbos().
            # # Keep this synchronous so the /dbos endpoints can respond immediately.
            # with logfire.span("capture_scheduled_workflows"):
            #     capture_scheduled_workflows()
            #
            # # Start DBOS in the background so FastAPI can begin serving immediately.
            # # Store task so we can introspect it later if needed.
            # app.state.dbos_startup_task = asyncio.create_task(asyncio.to_thread(_dbos_startup_sync))

            logfire.info("LIFESPAN: FastAPI index.py startup completed successfully.")
        except Exception as e:
            logfire.exception(f"Error during startup: {e}")
            raise

    yield  # Application runs here

    # Shutdown logic
    logfire.info("Application shutdown...")
    from api.src.sernia_ai.chat_runs import shutdown_chat_runs

    await shutdown_chat_runs()

    # Cancel background startup tasks if still running
    for task_name in ("apscheduler_startup_task",):  # DBOS disabled
        task = getattr(app.state, task_name, None)
        if task and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=0.5)
            except (TimeoutError, asyncio.CancelledError):
                pass

    # Stop the run_python sandbox's worker subprocesses
    try:
        await asyncio.wait_for(shutdown_code_sandbox(), timeout=3.0)
    except Exception as e:
        logfire.warn(f"Code sandbox shutdown error: {e}")

    # Shutdown APScheduler
    logfire.info("Shutting down APScheduler...")
    try:
        scheduler = (
            get_scheduler() if getattr(app.state, "apscheduler_startup_task", None) else None
        )
        if scheduler is not None and scheduler.running:
            scheduler.shutdown(wait=False)  # Don't wait for jobs to complete
    except Exception as e:
        logfire.warn(f"APScheduler shutdown error: {e}")

    # DBOS DISABLED: Shutdown code preserved for re-enabling.
    # # Shutdown DBOS in a thread with a hard timeout to avoid blocking hot reload.
    # # DBOS workflows are durable, so pending workflows will resume on restart.
    # logfire.info("Shutting down DBOS...")
    # dbos_shutdown_timed_out = False
    # try:
    #     await asyncio.wait_for(
    #         asyncio.to_thread(shutdown_dbos, workflow_completion_timeout_sec=1),
    #         timeout=3.0  # Hard timeout - don't block hot reload
    #     )
    # except asyncio.TimeoutError:
    #     dbos_shutdown_timed_out = True
    #     logfire.warn("DBOS shutdown timed out - will force exit (workflows recover on restart)")

    logfire.info("Application shutdown completed successfully.")

    # DBOS DISABLED: Force exit code no longer needed.
    # # DBOS spawns non-daemon threads that block process exit even after destroy() times out.
    # # Force exit to allow hot reload to work. This is safe because:
    # # 1. DBOS workflows are durable and will recover from the database on restart
    # # 2. We've already completed our graceful shutdown logic above
    # if dbos_shutdown_timed_out:
    #     import os
    #     os._exit(0)


app = FastAPI(docs_url="/api/docs", openapi_url="/api/openapi.json", lifespan=lifespan)

# Both OAuth callbacks carry a one-time code and state. Request spans record
# the full query. Leave these callbacks out of tracing.
# Exclusions set in the environment still apply.
_untraced_urls = [
    os.getenv("OTEL_PYTHON_FASTAPI_EXCLUDED_URLS") or os.getenv("OTEL_PYTHON_EXCLUDED_URLS"),
    SHOWING_CALLBACK_URL_PATTERN,
    r"/(?:authorize|auth/callback|consent|register|token|revoke)(?:[/?]|$)",
    agent_messaging_callbacks.prefix + "/callback",
]
logfire.instrument_fastapi(app, excluded_urls=",".join(url for url in _untraced_urls if url))


def _request_body_limit(scope: Scope) -> int | None:
    path = scope["path"]
    if path == "/api/open_phone/webhook":
        # The webhook answers unsupported methods with 405 without reading.
        return open_phone_routes.MAX_WEBHOOK_BYTES if scope["method"] == "POST" else None
    if scope["method"] == "POST":
        # PublicAIGuard owns demo budgets. Staff chat reads attachments only
        # after authentication and enforces its own 16 MiB / 15 second limit.
        if path.rstrip("/") in PUBLIC_PATHS or path == "/api/sernia-ai/chat":
            return None
        if path == agent_messaging_callbacks.prefix + "/events":
            return 8192
    if path.startswith("/api" + showing_bookings_public_router.prefix + "/"):
        return 32 * 1024
    return DEFAULT_BODY_BYTES


# --- Middleware Registration ---
app.add_middleware(PublicAIGuard)
app.add_middleware(RequestBodyLimit, limit=_request_body_limit)

is_hosted = len(os.getenv("RAILWAY_ENVIRONMENT_NAME", "")) > 0

# Add session middleware - MUST be added before CORS middleware
app.add_middleware(
    SessionMiddleware,
    secret_key=os.getenv("SESSION_SECRET_KEY"),  # Will raise error if not set
    same_site="lax",  # Required for OAuth redirects
    # TODO: Set secure=True for production based on env var? Needs testing.
    # secure=os.getenv("RAILWAY_ENVIRONMENT_NAME") == "production", # Enable for production HTTPS only
    https_only=is_hosted,
)

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://eesposito.com",
        "https://dev.eesposito.com",
    ],
    # Railway PR environments + localhost on any port (for worktrees)
    allow_origin_regex=r"https://.*\.up\.railway\.app|http://localhost:\d+",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include all routers
app.include_router(portfolio_router, prefix="/api")
app.include_router(sernia_ai_router, prefix="/api")
app.include_router(agent_messaging_callbacks)
app.include_router(agent_conversations_router, prefix="/api/agent-conversations")
# Existing clients retain their conversation URLs; both mounts share auth and handlers.
app.include_router(agent_conversations_router, prefix="/api/sernia-ai")
app.include_router(zillow_leads_router, prefix="/api")
app.include_router(zillow_leads_inbox_router, prefix="/api")
app.include_router(team_tasks_router, prefix="/api")
app.include_router(open_phone_routes.router, prefix="/api")
app.include_router(cron_router, prefix="/api")
app.include_router(google_router, prefix="/api")
app.include_router(push_router, prefix="/api")
app.include_router(user_router, prefix="/api")
app.include_router(contact_router, prefix="/api")
app.include_router(rental_listings_router, prefix="/api")
app.include_router(showing_bookings_router, prefix="/api")
# Google's OAuth callback: the module's one route without the Sernia sign-in.
app.include_router(showing_bookings_callback_router, prefix="/api")
# The public booking API: no sign-in, everything under /api/showing-bookings/public/,
# and a 404 on every route while public booking is switched off.
app.include_router(showing_bookings_public_router, prefix="/api")
# What the Sernia MCP service may do to showings: only its own OAuth token is accepted,
# everything under /api/showing-bookings/mcp/.
app.include_router(showing_bookings_mcp_router, prefix="/api")
app.include_router(apscheduler_router, prefix="/api")
# DBOS DISABLED: See api/src/schedulers/README.md for re-enabling instructions.
# app.include_router(dbos_router, prefix="/api")
app.include_router(schedulers_router, prefix="/api")
# app.include_router(clickup_router, prefix="/api")


@app.get("/api/hello")
async def hello_fast_api():
    logfire.info("Hello from FastAPI")
    return {"message": "Hello from FastAPI"}


@app.get("/api/health")
async def health_check():
    return {"status": "healthy"}


@app.get("/api/error", include_in_schema=False)
async def error_500_check():
    """Deliberately emit an error-level log and a 500, to test error alerting.

    Disabled in production and left out of /api/openapi.json. Scanners that
    walk the public schema and replay every path tripped the "Error-level
    records (non-local)" Logfire alert with this fake error, first in
    production (2026-10-09, 2026-10-12) and then in development once
    production returned 404 (2026-12-20). The route still works by direct
    request in development and PR previews, which remain the place to exercise
    the alert pipeline end to end.
    """
    if resolve_environment() == "production":
        raise HTTPException(status_code=404, detail="Not Found")

    logfire.error("Raising 500 error for testing")

    # raise a 500 error
    raise HTTPException(status_code=500, detail="Test error message")


# Select the dedicated MCP host outside FastAPI and its request instrumentation.
app = with_mcp_host(app, WORKSPACE_PATH)


# =============================================================================
# Local Development Entry Point
# =============================================================================
# Run directly with: python api/index.py
# - Reads PORT from environment (default: 8000)
# - Enables hot reload for development
#
# Production (Railway) uses api/start.sh instead, which:
# - Waits for database, runs migrations
# - Uses Hypercorn with IPv6 binding for Railway Private Networking
# =============================================================================
if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "8000"))
    if os.getenv("SERNIA_MCP_HOSTNAME"):
        uvicorn.run(app, host="127.0.0.1", port=port, access_log=False)
    else:
        uvicorn.run("api.index:app", host="0.0.0.0", port=port, reload=True)
