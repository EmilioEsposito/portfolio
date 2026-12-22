"""The preview startup contract and fictional data, on local Postgres only."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.src.database import preview_seed
from api.src.database.database import engine
from api.src.showing_bookings import open_times, settings


def target(mode: str = "isolated") -> dict[str, str]:
    host = "ep-fake.region.neon.tech"
    return {
        "PORTFOLIO_PREVIEW_MODE": mode,
        "RAILWAY_ENVIRONMENT_NAME": "integration" if mode == "integration" else "portfolio-pr-42",
        "INFORMATIONAL_NEON_BRANCH_NAME": "integration"
        if mode == "integration"
        else "preview-pr-42",
        "PR_DATABASE_HOST": host,
        "DATABASE_URL": f"postgresql://neondb_owner:fixture@{host.replace('.', '-pooler.', 1)}/neondb",
        "DATABASE_URL_UNPOOLED": f"postgresql://neondb_owner:fixture@{host}/neondb",
        "RAILWAY_GIT_COMMIT_SHA": "a" * 40,
        "PR_DATABASE_COMMIT": "a" * 40,
    }


@pytest.mark.parametrize("mode", ["isolated", "integration"])
def test_seed_requires_matching_binding(mode):
    valid = target(mode)
    preview_seed.check_target(valid)
    for changes in (
        {"RAILWAY_ENVIRONMENT_NAME": "production"},
        {"RAILWAY_ENVIRONMENT_NAME": "development"},
        {"PORTFOLIO_PREVIEW_MODE": ""},
        {"PORTFOLIO_PREVIEW_MODE": "integration" if mode == "isolated" else "isolated"},
        {"INFORMATIONAL_NEON_BRANCH_NAME": "preview-pr-99"},
        {"PR_DATABASE_COMMIT": "b" * 40},
        {"RAILWAY_GIT_COMMIT_SHA": ""},
        {"DATABASE_REQUIRE_SSL": "false"},
        {"BACKGROUND_AUTOMATION_ENABLED": "true"},
        {"DATABASE_URL": ""},
        {"PR_DATABASE_HOST": "ep-other.region.neon.tech"},
        {"DATABASE_URL_UNPOOLED": valid["DATABASE_URL"]},
    ):
        with pytest.raises(ValueError):
            preview_seed.check_target(valid | changes)


def test_preview_commit_and_number_must_match():
    valid = target()
    preview_seed.check_target(valid | {"RAILWAY_ENVIRONMENT_NAME": "pr-42-suffix"})
    for changes in ({"PR_DATABASE_COMMIT": "b" * 40}, {"RAILWAY_ENVIRONMENT_NAME": "pr-43"}):
        with pytest.raises(ValueError):
            preview_seed.check_target(valid | changes)


@pytest.mark.asyncio
async def test_preview_starts_once_and_offers_sample_times(monkeypatch):
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "integration")
    # Shadow the public tables on this connection so even existing test rows
    # stay intact. Savepoints let the listing service commit normally.
    async with engine.connect() as conn:
        for table in (
            "contacts",
            "users",
            "agent_conversations",
            "open_phone_events",
            "email_messages",
            "rental_listings",
            "rental_listing_changes",
            "showing_agents",
            "calendar_connections",
            "app_settings",
            "showings",
            "showing_attendees",
        ):
            await conn.execute(
                text(
                    f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING DEFAULTS) ON COMMIT DROP"
                )
            )
        async with AsyncSession(
            conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
        ) as db:
            await db.execute(text("INSERT INTO app_settings (key, value) VALUES ('other', '{}')"))
            with pytest.raises(ValueError, match="empty"):
                await preview_seed._seed(db)
            await db.execute(text("DELETE FROM app_settings WHERE key = 'other'"))
            await preview_seed._seed(db)
            await preview_seed._seed(db)
            assert await db.scalar(text("SELECT count(*) FROM showing_agents")) == 2
            assert await db.scalar(text("SELECT count(*) FROM rental_listing_changes")) == 1
            config = await settings.read_settings(db)
            assert config.send_mode == "capture" and config.public_booking_enabled
            result = await open_times.open_times(now=datetime.now(UTC), session=db)
            assert len(result.units) == 1
            assert result.units[0].unit == preview_seed.UNIT and result.units[0].offers
            await db.execute(
                text(
                    "UPDATE app_settings SET value = jsonb_build_object('send_mode', 'live') WHERE key = :key"
                ),
                {"key": settings.SETTINGS_KEY},
            )
            with pytest.raises(ValueError, match="capture"):
                await preview_seed._seed(db)
