"""Fixed-template sends under the standard MCP authentication middleware."""

from sernia_mcp.clients.quo import build_quo_client
from sernia_mcp.config import QUO_SHARED_EXTERNAL_PHONE_ID
from sernia_mcp.core.google.gmail import send_email_core
from sernia_mcp.core.message_templates import (
    Delivery,
    TemplateDelivery,
    TemplateId,
    TemplateSendResult,
)
from sernia_mcp.core.message_templates import (
    list_templates as list_templates,
)
from sernia_mcp.core.team_reads import list_message_templates
from sernia_mcp.server import mcp

# Code-owned sender. No model-controlled identity or workspace configuration.
_TEMPLATE_EMAIL_SENDER = "all@serniacapital.com"


mcp.tool(list_message_templates)


@mcp.tool
async def send_templated_message(
    template_id: TemplateId,
    contact_id: str,
    delivery: Delivery,
) -> TemplateSendResult:
    """Send an approved hard-coded external reminder by sms, email, or both; no HITL.

    Read list_message_templates first. Use an existing Quo contact_id, not a raw
    address. Fresh lease dates must establish eligibility. Each requested channel
    needs exactly one stored destination. Check history first: once per lease.
    Never automatically retry accepted/unknown channels. No custom content,
    subject, sender, attachments, or reply headers are accepted.
    """
    async with build_quo_client() as client:

        async def email(recipient: str, subject: str, body: str) -> str | None:
            result = await send_email_core(
                to=[recipient],
                subject=subject,
                body=body,
                user_email=_TEMPLATE_EMAIL_SENDER,
                sender_override=_TEMPLATE_EMAIL_SENDER,
            )
            return result.message_id

        return await TemplateDelivery(
            client, QUO_SHARED_EXTERNAL_PHONE_ID, email
        ).send_templated_message(template_id, contact_id, delivery)
