"""Two deterministic passes of the existing scheduled check, independent of the LLM."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
from html import escape
from zoneinfo import ZoneInfo

import httpx
import logfire
from sernia_mcp.core.message_templates import (
    REMINDER_DAYS,
    TemplateRequest,
    lease_date,
    prepare_destinations,
)
from sqlalchemy import select

from api.src.agent_conversations.delivery import (
    AutoApprovedSend,
    claim_auto_approved_sends,
)
from api.src.database.database import AsyncSessionFactory
from api.src.google.common.config import GOOGLE_DELEGATION_EMAIL, SHARED_EXTERNAL_EMAIL
from api.src.google.common.service_account_auth import get_delegated_credentials
from api.src.google.gmail.service import send_email
from api.src.open_phone.service import BUILDIUM_EXPORT_ID, get_all_contacts
from api.src.open_phone.tenants import get_contact_unit, is_internal_contact
from api.src.sernia_ai.config import (
    QUO_SERNIA_AI_PHONE_ID,
    QUO_SHARED_EXTERNAL_PHONE_ID,
    QUO_SHARED_TEAM_CONTACT_ID,
    SMS_SPLIT_THRESHOLD,
)
from api.src.sernia_ai.tools.quo_tools import _build_quo_client, _get_contact_by_id
from api.src.sernia_ai.tools.templated_message_tools import deliver_contact_template
from api.src.utils.phone_config import team_phone

ET = ZoneInfo("America/New_York")
REVIEW_DAYS = 50
SHEET = f"https://docs.google.com/spreadsheets/d/{BUILDIUM_EXPORT_ID}/edit#gid=1991003226"
SMS_INTRO = (
    "Please confirm these lease expirations in Buildium and correct any errors. "
    "Update Lease End Date on every tenant's Quo contact, including renewals. "
    f"Quo triggers the USPS text {REMINDER_DAYS} days before lease end.\n\n"
)


@dataclass(frozen=True)
class Lease:
    contact_id: str
    unit: str
    name: str
    start: date
    end: date

    @property
    def resident_key(self) -> str:
        return f"lease-usps:contact:{self.end}:{self.contact_id}"

    @property
    def review_key(self) -> str:
        # Roommates on the same lease share a line. Conflicting dates stay visible.
        return f"{self.end}:{self.unit or self.contact_id}"


def due_lease(contact: dict, today: date) -> Lease | None:
    fields = contact.get("defaultFields") or {}
    role = (fields.get("role") or "").strip().lower()
    if not contact.get("id") or is_internal_contact(contact) or role not in ("", "tenant"):
        return None
    try:
        start = lease_date(contact, "Lease Start Date")
        end = lease_date(contact, "Lease End Date")
    except ValueError:
        if role == "tenant":
            logfire.warn(
                "lease review: missing or ambiguous tenant dates", contact_id=contact["id"]
            )
        return None
    if not start <= today <= end <= today + timedelta(days=REVIEW_DAYS):
        return None
    parts = get_contact_unit(contact)
    unit = " ".join("-".join(parts).split())[:64] if parts else ""
    name = " ".join(f"{fields.get('firstName') or ''} {fields.get('lastName') or ''}".split())
    return Lease(contact["id"], unit, name[:100] or contact["id"], start, end)


def _review_rows(leases: list[Lease]) -> dict[str, list[Lease]]:
    rows = defaultdict(list)
    for lease in sorted(leases, key=lambda x: (x.end, x.unit, x.name)):
        rows[lease.review_key].append(lease)
    return dict(rows)


def _summary(row: list[Lease]) -> str:
    lease = row[0]
    return f"{lease.end}  {lease.unit or lease.name} ({len(row)} {'contact' if len(row) == 1 else 'contacts'})"


def _sms_batches(rows: dict[str, list[Lease]]) -> list[dict[str, list[Lease]]]:
    """Keep each unit intact, even when the first catch-up spans several texts."""
    batches: list[dict[str, list[Lease]]] = []
    size = 0
    for key, row in rows.items():
        length = len(_summary(row)) + 1
        if not batches or size + length > SMS_SPLIT_THRESHOLD:
            batches.append({})
            size = len(SMS_INTRO)
        batches[-1][key] = row
        size += length
    return batches


def _email_bodies(rows: list[list[Lease]]) -> tuple[str, str]:
    intro = (
        "Please check these upcoming Quo lease expirations against the signed leases and renewals."
    )
    lines = [f"{_summary(row)}  {', '.join(lease.name for lease in row)}" for row in rows]
    steps = [
        "Confirm the lease end dates in Buildium and correct any errors.",
        "Update Lease End Date on every tenant's Quo contact, including roommates and renewals.",
        "Refresh the raw_buildium_export tab in the Google Sheet.",
    ]
    note = (
        f"Quo dates trigger an automatic USPS forwarding text {REMINDER_DAYS} days before "
        "lease end, even without a move-out notice."
    )
    plain = "\n\n".join(
        [
            intro,
            "\n".join(lines),
            "\n".join(f"{i}. {step}" for i, step in enumerate(steps, 1)),
            SHEET,
            note,
        ]
    )
    items = "".join(f"<li>{escape(line)}</li>" for line in lines)
    steps_html = "".join(f"<li>{escape(step)}</li>" for step in steps)
    html = (
        f"<p>{intro}</p><ul>{items}</ul><ol>{steps_html}</ol>"
        f'<p><a href="{SHEET}">Open the Google Sheet</a></p><p>{note}</p>'
    )
    return plain, html


async def _claim_rows(
    rows: dict[str, list[Lease]], channel: str, conversation_id: str
) -> list[list[Lease]]:
    keyed = {f"lease-review:{channel}:{key}": row for key, row in rows.items()}
    claimed = await claim_auto_approved_sends(
        list(keyed), tool_name=f"lease_review_{channel}", conversation_id=conversation_id
    )
    return [row for key, row in keyed.items() if key in claimed]


async def _team_review(
    client: httpx.AsyncClient, contacts: list[dict], leases: list[Lease], conversation_id: str
) -> None:
    rows = _review_rows(leases)
    # Validate both the configured destination and Quo's internal team identity.
    try:
        number = team_phone()
        team = next(c for c in contacts if c["id"] == QUO_SHARED_TEAM_CONTACT_ID)
        if not is_internal_contact(team) or [
            p["value"] for p in team["defaultFields"]["phoneNumbers"]
        ] != [number]:
            raise ValueError("Shared team contact does not match the configured team line")
        for batch in _sms_batches(rows):
            if due := await _claim_rows(batch, "sms", conversation_id):
                response = await client.post(
                    "/v1/messages",
                    json={
                        "from": QUO_SERNIA_AI_PHONE_ID,
                        "to": [number],
                        "content": SMS_INTRO + "\n".join(map(_summary, due)),
                    },
                )
                response.raise_for_status()
                logfire.info("lease review: team SMS accepted", count=len(due))
    except Exception:
        logfire.exception(
            "lease review: check team SMS history before retrying", conversation_id=conversation_id
        )

    try:
        if due := await _claim_rows(rows, "email", conversation_id):
            plain, html = _email_bodies(due)
            credentials = get_delegated_credentials(
                user_email=GOOGLE_DELEGATION_EMAIL, scopes=["https://mail.google.com"]
            )
            await send_email(
                to=SHARED_EXTERNAL_EMAIL,
                sender=GOOGLE_DELEGATION_EMAIL,
                credentials=credentials,
                subject="Please confirm upcoming lease expirations",
                message_text=plain,
                message_html=html,
            )
            logfire.info("lease review: team email accepted", count=len(due))
    except Exception:
        logfire.exception(
            "lease review: check sent email before retrying", conversation_id=conversation_id
        )


def _is_reminder(text: str) -> bool:
    normalized = text.lower().replace("-", " ")
    return "moversguide.usps.com" in normalized or (
        "mail forwarding" in normalized and "usps" in normalized
    )


async def _already_texted(client: httpx.AsyncClient, phone: str, since: datetime) -> bool:
    """Include earlier manual and MCP reminders. Incomplete history blocks the send."""
    params = {
        "phoneNumberId": QUO_SHARED_EXTERNAL_PHONE_ID,
        "participants": phone,
        "createdAfter": since.astimezone(UTC).isoformat(),
        "maxResults": "100",
    }
    seen = set()
    while True:
        response = await client.get("/v1/messages", params=params)
        response.raise_for_status()
        payload = response.json()
        for message in payload["data"]:
            if message["direction"] == "outgoing" and _is_reminder(
                message.get("text") or message.get("body") or ""
            ):
                return True
        token = payload.get("nextPageToken")
        if not token:
            return False
        if token in seen:
            raise ValueError("Quo returned a repeated message cursor")
        seen.add(token)
        params["pageToken"] = token


async def _reserve_reminders(
    client: httpx.AsyncClient,
    recipients: list[tuple[Lease, str]],
    today: date,
    conversation_id: str,
    tool_name: str,
) -> bool:
    """The fixed text and an approved older draft compete for the same delivery."""
    since = datetime.combine(today - timedelta(days=REVIEW_DAYS), time.min, ET)
    keys = []
    for lease, phone in recipients:
        if await _already_texted(client, phone, since):
            return False
        # A contact can change numbers and two contacts can share a phone.
        phone_key = f"lease-usps:phone:{lease.end}:{sha256(phone.encode()).hexdigest()}"
        keys.extend((lease.resident_key, phone_key))
    # History alone cannot see a concurrent send or an uncertain provider response.
    claimed = await claim_auto_approved_sends(
        keys, tool_name=tool_name, conversation_id=conversation_id, require_all=True
    )
    return bool(claimed)


async def reserve_reviewed_reminder(
    client: httpx.AsyncClient,
    message: str,
    phones: tuple[str, ...],
    contact_ids: tuple[str | None, ...],
    conversation_id: str,
) -> str | None:
    """Return a reason to block an approved inbox SMS if it would repeat a reminder."""
    if not _is_reminder(message):
        return None
    today = datetime.now(ET).date()
    recipients = []
    try:
        for phone, contact_id in zip(phones, contact_ids, strict=True):
            if not contact_id:
                return "Blocked: missing Quo contact for a USPS reminder."
            request = TemplateRequest(
                template_id="lease_end_mail_forwarding", contact_id=contact_id, delivery="sms"
            )
            contact = await _get_contact_by_id(client, contact_id)
            lease = due_lease(contact, today)
            if not lease:
                return "Blocked: the tenant is no longer due for a USPS reminder."
            _, current_phone = prepare_destinations(request, contact)[0]
            if current_phone != phone:
                return "Blocked: the tenant's phone number changed. Check the contact in Quo."
            recipients.append((lease, phone))
        if not await _reserve_reminders(client, recipients, today, conversation_id, "quo_send_sms"):
            return (
                "Blocked: a USPS reminder was already sent or reserved. Check Quo before retrying."
            )
    except ValueError:
        return "Blocked: invalid lease, contact or message history. Check Quo."
    except Exception:
        logfire.exception(
            "lease reminder: could not verify reviewed SMS", conversation_id=conversation_id
        )
        return "Blocked: could not verify the lease or prior USPS delivery. Check Quo."
    return None


async def _resident_sms(
    client: httpx.AsyncClient,
    lease: Lease,
    conversation_id: str,
) -> None:
    request = TemplateRequest(
        template_id="lease_end_mail_forwarding", contact_id=lease.contact_id, delivery="sms"
    )
    contact = await _get_contact_by_id(client, request.contact_id)
    # A renewal or reassignment between the list and detail reads waits for a
    # new scan. The template revalidates dates and the destination at delivery.
    today = datetime.now(ET).date()
    if due_lease(contact, today) != lease:
        return
    _, phone = prepare_destinations(request, contact)[0]
    if not await _reserve_reminders(
        client, [(lease, phone)], today, conversation_id, "send_templated_message"
    ):
        return
    result = await deliver_contact_template(request, contact, client)
    if result.results[0].status != "accepted":
        logfire.error(
            "lease reminder: check uncertain SMS in Quo",
            contact_id=lease.contact_id,
            conversation_id=conversation_id,
        )


async def run_lease_reminders(conversation_id: str) -> None:
    """Run after the scheduler's production, enablement and cooldown checks."""
    today = datetime.now(ET).date()
    async with _build_quo_client() as client:
        contacts = await get_all_contacts(client)
        leases = [lease for c in contacts if (lease := due_lease(c, today))]
        if not leases:
            return
        await _team_review(client, contacts, leases, conversation_id)
        residents = [lease for lease in leases if (lease.end - today).days <= REMINDER_DAYS]
        if not residents:
            return
        # Skip history scans on later runs. Only the atomic claim authorizes a send.
        async with AsyncSessionFactory() as session:
            claimed = set(
                await session.scalars(
                    select(AutoApprovedSend.idempotency_key).where(
                        AutoApprovedSend.idempotency_key.in_([r.resident_key for r in residents])
                    )
                )
            )
        residents = [r for r in residents if r.resident_key not in claimed]
        if not residents:
            return
        # Unsent drafts never hold up the fixed text. Check them at approval time.
        for lease in residents:
            try:
                await _resident_sms(client, lease, conversation_id)
            except Exception:
                logfire.exception(
                    "lease reminder: resident SMS blocked",
                    contact_id=lease.contact_id,
                    conversation_id=conversation_id,
                )
