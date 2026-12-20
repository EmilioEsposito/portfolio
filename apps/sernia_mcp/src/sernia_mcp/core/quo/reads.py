"""Quo reads on the caller's configured client, without registration side effects."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass

import httpx

from sernia_mcp.core.quo import tasks


@dataclass(frozen=True)
class QuoTaskReads:
    client: httpx.AsyncClient

    async def quo_list_tasks(
        self, max_results: tasks.PageSize = 25, page_token: str | None = None
    ) -> dict:
        """List one page of Quo tasks, including task IDs and the next page token."""
        return await tasks.list_tasks(self.client, max_results, page_token)

    async def quo_get_task(self, task_id: tasks.TaskId) -> dict:
        """Read a Quo task by its TK ID, including current title and description."""
        return await tasks.get_task(self.client, task_id)


def _format_call_timestamp(seconds: float | int | None) -> str:
    """Render dialogue offsets as ``M:SS`` (or ``H:MM:SS`` for long calls)."""
    if not isinstance(seconds, (int, float)):
        return "?:??"
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


@dataclass(frozen=True)
class QuoContactReads:
    client: httpx.AsyncClient
    contacts: Callable[[httpx.AsyncClient], Awaitable[list[dict]]]
    fuzzy: Callable[..., str]
    phone_map: Callable[[list[dict]], dict[str, str]]
    timestamp: Callable[[str], str]
    call_tool_name: str = "quo_get_call_details"
    # Missing call summaries and transcripts are normal. The agent suppresses
    # tracing these three requests to keep expected 404s out of API alerts.
    trace_context: Callable[[], AbstractContextManager] = nullcontext

    async def quo_search_contacts(self, query: str) -> str:
        """Fuzzy-search Quo contacts by name, phone, or company."""
        contacts = await self.contacts(self.client)
        return self.fuzzy(contacts, query, top_n=5)

    async def quo_get_call_details(self, call_id: str, transcript_max_chars: int = 4000) -> str:
        """Read a call's metadata, summary, next steps and transcript."""

        async def fetch(resource: str) -> dict | None:
            with self.trace_context():
                try:
                    resp = await self.client.get(f"/v1/{resource}/{call_id}")
                    resp.raise_for_status()
                    return resp.json().get("data")
                except httpx.HTTPError:
                    return None

        call, summary, transcript = await asyncio.gather(
            fetch("calls"), fetch("call-summaries"), fetch("call-transcripts")
        )

        if call is None and summary is None and transcript is None:
            return f"No call found with ID {call_id} (or transcript/summary not yet ready)."

        # Build phone → name map for speaker attribution.
        try:
            contacts = await self.contacts(self.client)
            phone_map = self.phone_map(contacts)
        except httpx.HTTPError:
            phone_map = {}

        parts: list[str] = [f"# Call {call_id}\n"]

        # --- Call metadata ---
        if call:
            meta_bits = []
            direction = call.get("direction")
            if direction:
                meta_bits.append(f"**Direction:** {direction}")
            duration = call.get("duration")
            if isinstance(duration, int):
                meta_bits.append(f"**Duration:** {duration}s")
            status = call.get("status")
            if status:
                meta_bits.append(f"**Status:** {status}")
            created = call.get("createdAt")
            if created:
                meta_bits.append(f"**Created:** {self.timestamp(created)}")
            participants = call.get("participants") or []
            if participants:
                named = [
                    f"{phone_map.get(p, p)} ({p})" if phone_map.get(p, p) != p else p
                    for p in participants
                ]
                meta_bits.append(f"**Participants:** {', '.join(named)}")
            if meta_bits:
                parts.append("\n".join(meta_bits) + "\n")

        # --- Summary section ---
        parts.append("## Summary\n")
        if summary:
            bullets = summary.get("summary") or []
            if bullets:
                parts.append("\n".join(f"- {b}" for b in bullets))
            else:
                parts.append("_(no summary text available)_")

            next_steps = summary.get("nextSteps") or []
            if next_steps:
                parts.append("\n\n### Next Steps\n")
                parts.append("\n".join(f"- {s}" for s in next_steps))
            parts.append("\n")
        else:
            parts.append("_(summary not available — Quo may still be generating it)_\n")

        # --- Transcript section ---
        parts.append("## Transcript\n")
        if transcript:
            dialogue = transcript.get("dialogue") or []
            if not dialogue:
                parts.append("_(transcript empty)_")
            else:
                lines: list[str] = []
                running = 0
                truncated = False
                for turn in dialogue:
                    ts = _format_call_timestamp(turn.get("start"))
                    speaker_phone = turn.get("identifier") or "?"
                    speaker_name = phone_map.get(speaker_phone, speaker_phone)
                    team_tag = " (team)" if turn.get("userId") else ""
                    content = (turn.get("content") or "").strip()
                    line = f"[{ts}] {speaker_name}{team_tag}: {content}"
                    if running + len(line) + 1 > transcript_max_chars:
                        truncated = True
                        break
                    lines.append(line)
                    running += len(line) + 1
                parts.append("\n".join(lines))
                if truncated:
                    parts.append(
                        f"\n\n_(transcript truncated at {transcript_max_chars} chars; "
                        f"call ``{self.call_tool_name}`` with a larger ``transcript_max_chars`` "
                        f"to see more)_"
                    )
        else:
            parts.append("_(transcript not available — Quo may still be generating it)_")

        return "\n".join(parts)
