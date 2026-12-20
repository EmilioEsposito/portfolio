"""Narrow approval-free send path. Free-form send tools keep their HITL gates."""

import httpx
import logfire
from pydantic import TypeAdapter
from pydantic_ai import FunctionToolset, RunContext
from sernia_mcp.core import team_reads
from sernia_mcp.core.message_templates import (
    Delivery,
    MessageTemplate,
    TemplateId,
    TemplateRequest,
    TemplateSendResult,
    deliver_template,
    list_templates,
)

from api.src.google.common.config import SHARED_EXTERNAL_EMAIL
from api.src.google.common.service_account_auth import get_delegated_credentials
from api.src.google.gmail.service import send_email
from api.src.sernia_ai.config import QUO_SHARED_EXTERNAL_PHONE_ID
from api.src.sernia_ai.deps import SerniaDeps
from api.src.sernia_ai.tools import local_mcp
from api.src.sernia_ai.tools.quo_tools import _build_quo_client

# Separate toolset: never mutates deps or approval state on the general send tools.
templated_message_toolset = FunctionToolset()


@templated_message_toolset.tool
async def list_message_templates(ctx: RunContext[SerniaDeps]) -> tuple[MessageTemplate, ...]:
    """List deployed, fixed external message templates and when to use them.

    These exact SMS/email messages can be sent without HITL using
    send_templated_message. Includes lease-end USPS mail-forwarding reminders.
    """
    if "list_message_templates" not in local_mcp.ENABLED:
        return list_templates()
    # MCP serializes models as JSON. Keep the agent's typed tuple return value.
    result = await local_mcp.call_read(ctx, team_reads.list_message_templates)
    return TypeAdapter(tuple[MessageTemplate, ...]).validate_python(result)


@templated_message_toolset.tool_plain
async def send_templated_message(
    template_id: TemplateId,
    contact_id: str,
    delivery: Delivery,
) -> TemplateSendResult:
    """Send a hard-coded external reminder by SMS, email, or both, without HITL.

    Scheduled checks already handle routine USPS texts. Do not send a second one.
    Read list_message_templates first. contact_id is an existing Quo contact ID,
    never a phone/address. Fresh lease dates must establish eligibility. Each
    requested channel needs exactly one stored destination. Check history first:
    once per lease; never automatically retry accepted/unknown channel results.
    No custom message, subject, sender, attachments, or reply headers accepted.
    """
    request = TemplateRequest(template_id=template_id, contact_id=contact_id, delivery=delivery)
    async with _build_quo_client() as client:
        response = await client.get(f"/v1/contacts/{request.contact_id}")
        response.raise_for_status()
        contact = response.json()["data"]

        return await deliver_contact_template(request, contact, client)


async def deliver_contact_template(
    request: TemplateRequest, contact: dict, client: httpx.AsyncClient
) -> TemplateSendResult:
    """The tool and scheduled checks share the exact policy and provider calls."""

    async def sms(recipient: str, body: str) -> str | None:
        result = await client.post(
            "/v1/messages",
            json={
                "to": [recipient],
                "from": QUO_SHARED_EXTERNAL_PHONE_ID,
                "content": body,
            },
        )
        result.raise_for_status()
        return result.json().get("data", {}).get("id")

    async def email(recipient: str, subject: str, body: str) -> str | None:
        credentials = get_delegated_credentials(
            user_email=SHARED_EXTERNAL_EMAIL,
            scopes=["https://mail.google.com"],
        )
        result = await send_email(
            to=recipient,
            subject=subject,
            message_text=body,
            sender=SHARED_EXTERNAL_EMAIL,
            credentials=credentials,
        )
        return result.get("id")

    result = await deliver_template(request, contact, sms, email)
    logfire.info("templated external message result", result=result.model_dump())
    return result
