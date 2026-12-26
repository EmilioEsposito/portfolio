"""Narrow approval-free send path. Free-form send tools keep their HITL gates."""

import httpx
from pydantic_ai import FunctionToolset, RunContext
from sernia_mcp.core import team_reads
from sernia_mcp.core.message_templates import (
    Delivery,
    MessageTemplate,
    TemplateDelivery,
    TemplateId,
    TemplateRequest,
    TemplateSendResult,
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
    return await local_mcp.call_tool(ctx, team_reads.list_message_templates)


@templated_message_toolset.tool
async def send_templated_message(
    ctx: RunContext[SerniaDeps],
    template_id: TemplateId,
    contact_id: str,
    delivery: Delivery,
) -> TemplateSendResult | str:
    """Send a hard-coded external reminder by SMS, email, or both, without HITL.

    Scheduled checks already handle routine USPS texts. Do not send a second one.
    Read list_message_templates first. contact_id is an existing Quo contact ID,
    never a phone/address. Fresh lease dates must establish eligibility. Each
    requested channel needs exactly one stored destination. Check history first:
    once per lease; never automatically retry accepted/unknown channel results.
    No custom message, subject, sender, attachments, or reply headers accepted.
    """
    if getattr(ctx.deps, "scheduled_inbox", False) and template_id == "lease_end_mail_forwarding":
        # The deterministic job has already run. The model must not bypass
        # that job's history check and one-per-lease reservation on a retry.
        return "No additional send. The scheduled lease job handles USPS reminders automatically."
    return await local_mcp.call_tool(
        ctx,
        _delivery().send_templated_message,
        template_id=template_id,
        contact_id=contact_id,
        delivery=delivery,
    )


async def deliver_contact_template(
    request: TemplateRequest, contact: dict, client: httpx.AsyncClient
) -> TemplateSendResult:
    """The tool and scheduled checks share the exact policy and provider calls."""

    return await _delivery().for_contact(request, contact, client)


def _delivery() -> TemplateDelivery:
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

    return TemplateDelivery(_build_quo_client, QUO_SHARED_EXTERNAL_PHONE_ID, email)
