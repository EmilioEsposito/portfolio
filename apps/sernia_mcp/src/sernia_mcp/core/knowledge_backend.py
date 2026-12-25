"""Optional application binding for the connector's existing resource routes."""

from typing import Protocol


class KnowledgeBackend(Protocol):
    async def context(self) -> str: ...

    async def read(self, uri: str) -> str: ...

    async def propose(
        self,
        uri: str,
        content: str,
        *,
        actor: str,
        old: str | None = None,
        replace_all: bool = False,
    ) -> str: ...


# Installed by the host before catalog construction. Standalone fixture servers
# have no API dependency and operate on their own local test directories.
store: KnowledgeBackend | None = None
