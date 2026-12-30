"""A single-use review card for the administrator's own team playbook drafts."""

from typing import Annotated, Literal

from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_access_token
from prefab_ui import PrefabApp
from prefab_ui.components import Card, CardContent, CardFooter, CardHeader, CardTitle, Code, Text
from pydantic import Field

from sernia_mcp.core import knowledge_backend
from sernia_mcp.tools.approvals import (
    _decision_buttons,
    _queue,
    _signed_in_user,
    _take,
    approvals_app,
    client_draws_cards,
)
from sernia_mcp.tools.context import _published

_KIND = "publish_playbook"


def _connection() -> tuple[knowledge_backend.PlaybookReviewBackend, str, str]:
    backend = knowledge_backend.playbook_review
    token = get_access_token()
    if not backend or not token or not token.token:
        raise ToolError("Use the signed-in team connector to review a playbook.")
    return backend, token.token, _signed_in_user()


@approvals_app.ui()
async def publish_playbook(
    revision_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")],
) -> PrefabApp:
    """Request a Publish or Cancel card for your own pending team playbook.

    Only when the administrator explicitly asks to publish, pass the revision ID from
    the draft review link. Show the card and wait for the person to decide. A preview
    is not publication. Without cards, return the original Team Knowledge review link.
    Other documents, private playbooks and other authors require Team Knowledge.
    """
    if not client_draws_cards():
        raise ToolError(
            "Publishing requires an approval card and this client cannot show one. Nothing queued. "
            "Use the original Team Knowledge review link."
        )
    backend, token, owner = _connection()
    review = await _published(backend.preview(token, owner, revision_id))
    if len(review) > 32000:
        raise ToolError("Review this long draft in Team Knowledge. Nothing queued.")
    pending_id = await _queue(_KIND, revision_id=revision_id, review=review)
    with Card(css_class="max-w-2xl") as view:
        with CardHeader():
            CardTitle("Publish this playbook to the team?")
        with CardContent():
            Text("Staff and Sernia AI will use this version. Review the complete text below.")
            # Bind content as data. Never interpret draft text as Markdown or Prefab expressions.
            Code("{{ review }}", language="text")
        with CardFooter():
            _decision_buttons(
                "_confirm_publish_playbook",
                pending_id,
                approve="Publish to team",
                done="Playbook published",
                failed="Publication was not confirmed",
                reject="Cancel",
                rejected="Draft kept",
            )
    return PrefabApp(view=view, state={"decided": False, "review": review})


@approvals_app.tool()
async def _confirm_publish_playbook(pending_id: str, decision: Literal["approve", "reject"]) -> str:
    """Apply the card decision once. Cancellation leaves the original draft intact."""
    pending = await _take(pending_id, _KIND, "playbook review")
    if decision == "reject":
        return "Cancelled. The draft remains in Team Knowledge."
    backend, token, owner = _connection()
    return await _published(
        backend.publish(token, owner, pending["revision_id"], pending["review"])
    )
