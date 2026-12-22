"""Initialize a verified, isolated Railway database with fictional public showings."""

import argparse
import asyncio
import os
import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from api.src.database.preview_binding import check_preview_database, check_urls

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

MARKER = "isolated_preview_seed"
UNIT = "900-01"


def check_target(env: Mapping[str, str]) -> None:
    """Run before importing the database module, both before and after migrations."""
    name = env.get("RAILWAY_ENVIRONMENT_NAME", "")
    mode = env.get("PORTFOLIO_PREVIEW_MODE")
    if env.get("DATABASE_REQUIRE_SSL", "true").lower() != "true" or env.get(
        "BACKGROUND_AUTOMATION_ENABLED", "false"
    ).lower() not in {"false", "0"}:
        raise ValueError("Isolated previews require TLS and disabled background automation")
    if mode == "isolated" and re.fullmatch(r"(?:portfolio-)?pr-[1-9][0-9]*(?:-[\w-]+)?", name):
        check_preview_database(env)  # includes the PR number, commit and both URLs
    elif (
        mode == "integration"
        and name == "integration"
        and env.get("INFORMATIONAL_NEON_BRANCH_NAME") == "integration"
        and re.fullmatch("[0-9a-f]{40}", env.get("RAILWAY_GIT_COMMIT_SHA", ""))
        and env.get("RAILWAY_GIT_COMMIT_SHA") == env.get("PR_DATABASE_COMMIT")
    ):
        check_urls(
            env.get("PR_DATABASE_HOST", ""),
            env.get("DATABASE_URL", ""),
            env.get("DATABASE_URL_UNPOOLED", ""),
        )
    else:
        raise ValueError("Preview mode does not match the Railway environment and branch")


async def _seed(session: "AsyncSession") -> None:
    from sqlalchemy import text

    from api.src.database.app_settings import AppSetting
    from api.src.rental_listings import service
    from api.src.rental_listings.schema import RentalListing
    from api.src.showing_bookings.models import ShowingAgentRecord
    from api.src.showing_bookings.seed import SAMPLE_AGENTS, TIMEZONE
    from api.src.showing_bookings.settings import SETTINGS_KEY, ShowingBookingSettings

    # Concurrent replicas serialize the initial seed. save_listing commits
    # the whole transaction, including its history, agents and seed marker.
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext('isolated_preview_seed'))"))
    marker = await session.get(AppSetting, MARKER)
    if marker:
        if marker.value != {"version": 1}:
            raise ValueError("Unknown preview seed version")
        settings = await session.get(AppSetting, SETTINGS_KEY)
        if (
            not settings
            or ShowingBookingSettings.model_validate(settings.value).send_mode != "capture"
        ):
            raise ValueError("Preview bookings must remain in capture mode")
        return

    # Never adopt an existing business database or overwrite its settings.
    occupied = await session.scalar(
        text("""
        SELECT EXISTS (SELECT FROM contacts) OR EXISTS (SELECT FROM users)
            OR EXISTS (SELECT FROM agent_conversations) OR EXISTS (SELECT FROM open_phone_events)
            OR EXISTS (SELECT FROM email_messages) OR EXISTS (SELECT FROM rental_listings)
            OR EXISTS (SELECT FROM showing_agents) OR EXISTS (SELECT FROM calendar_connections)
            OR EXISTS (SELECT FROM app_settings WHERE key NOT IN ('model_config', 'triggers_enabled')
                OR (key = 'triggers_enabled' AND value <> 'false'::jsonb))
    """)
    )
    if occupied:
        raise ValueError("Synthetic seed requires an empty, migrated preview database")
    for agent in SAMPLE_AGENTS:
        session.add(ShowingAgentRecord(**agent.model_dump(mode="json")))
    settings = ShowingBookingSettings(send_mode="capture", public_booking_enabled=True)
    session.add(AppSetting(key=SETTINGS_KEY, value=settings.model_dump(mode="json")))
    session.add(AppSetting(key=MARKER, value={"version": 1}))
    first = (datetime.now(TIMEZONE).date().replace(day=1) + timedelta(days=62)).replace(day=1)
    await service.save_listing(
        session,
        RentalListing(
            unit=UNIT,
            address="900 Example Ave Apt 1",
            asking_rent=1450,
            next_lease_start_earliest=first,
            next_lease_start_latest=(first + timedelta(days=32)).replace(day=1),
            listing_description="Sample one-bedroom apartment with in-unit laundry and a shared courtyard.",
        ),
        changed_by="preview-seed",
        source="synthetic",
    )


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    check_target(os.environ)
    if args.check:
        return

    from api.src.database.database import AsyncSessionFactory, engine

    try:
        async with AsyncSessionFactory() as session:
            await _seed(session)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
