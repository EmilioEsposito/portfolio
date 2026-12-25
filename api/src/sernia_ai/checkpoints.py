"""Inspection and recovery evidence for background sweeps, never automatic replay."""

from contextlib import asynccontextmanager

from pydantic_ai_harness.step_persistence import PostgresStepStore, StepPersistence

from api.src.database.database import engine


class _Pool:
    """Borrow one connection per operation. The store opens its own transaction."""

    @asynccontextmanager
    async def acquire(self):
        async with engine.connect() as connection:
            yield (await connection.get_raw_connection()).driver_connection


store = PostgresStepStore(
    pool=_Pool(), table="sernia_sweep", media_store=None, max_snapshots_per_run=2
)


def checkpoint(conversation_id: str) -> StepPersistence:
    # Give each run a fresh ID. A later approval is a distinct execution and
    # may reuse the provider's call ID. The delivery ledger spans both runs.
    return StepPersistence(store=store, metadata={"conversation_id": conversation_id})
