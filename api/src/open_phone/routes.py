import base64
import hmac
import os
import re
import time
from datetime import date, datetime
from pprint import pprint

import logfire
import requests
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.routing import APIRoute
from pydantic import BaseModel
from sernia_mcp.clients.tls import observe_tls
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from starlette.datastructures import Headers
from starlette.types import Message, Receive, Scope, Send

from api.src.contact.service import get_contact_by_slug
from api.src.database.database import DBSession
from api.src.open_phone.escalation_delivery import (
    enqueue_assessment,
    process_request,
    set_backstop,
)
from api.src.open_phone.models import OpenPhoneEvent
from api.src.open_phone.schema import OpenPhoneWebhookPayload
from api.src.open_phone.service import (
    can_sync_contact,
    get_contacts_by_external_ids,
    get_contacts_sheet_as_json,
    invalidate_contact_cache,
    send_message,
)
from api.src.sernia_ai.config import QUO_SERNIA_AI_PHONE_ID
from api.src.sernia_ai.triggers.ai_sms_event_trigger import handle_ai_sms_event
from api.src.utils.clerk import verify_serniacapital_user


# ---------------------------------------------------------------------------
# Cached AI phone number lookup (circular trigger guard)
# ---------------------------------------------------------------------------
async def _get_ai_phone_number() -> str | None:
    """Look up the AI phone's actual number (process-cached).

    Thin wrapper kept for webhook-routing readability — the cached lookup
    lives in ``open_phone.service.get_ai_phone_number`` so the AI SMS
    trigger can share it without importing this routes module.
    """
    from api.src.open_phone.service import get_ai_phone_number

    return await get_ai_phone_number()


router = APIRouter(
    prefix="/open_phone",
    tags=["open_phone"],
)


emoji_pattern = re.compile(
    r"["
    r"\U0001F300-\U0001F5FF"  # Misc Symbols & Pictographs
    r"\U0001F600-\U0001F64F"  # Emoticons
    r"\U0001F680-\U0001F6FF"  # Transport & Map
    r"\U0001F700-\U0001F77F"  # Alchemical Symbols
    r"\U0001F780-\U0001F7FF"  # Geometric Symbols
    r"\U0001F800-\U0001F8FF"  # Supplemental Arrows
    r"\U0001F900-\U0001F9FF"  # Supplemental Symbols and Pictographs
    r"\U0001FA00-\U0001FA6F"  # Chess, Xiangqi, etc.
    r"\U0001FA70-\U0001FAFF"  # Symbols & Pictographs Extended-A
    r"\U00002702-\U000027B0"  # Dingbats
    r"\U000024C2-\U0001F251"  # Enclosed characters
    r"]+",
    flags=re.UNICODE,
)


async def contains_emoji(text):
    return bool(emoji_pattern.search(text))


# Quo includes dialogue entries in call transcript events.
MAX_WEBHOOK_BYTES = 1024 * 1024


class OpenPhoneWebhookRoute(APIRoute):
    """Bound the body before FastAPI reads JSON or resolves signature dependencies."""

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self.methods and scope["method"] not in self.methods:
            return await super().handle(scope, receive, send)

        length = Headers(scope=scope).get("content-length")
        if length is not None:
            try:
                declared_bytes = int(length)
            except ValueError:
                raise HTTPException(400, "Invalid Content-Length") from None
            if declared_bytes > MAX_WEBHOOK_BYTES:
                raise HTTPException(413, "Webhook body too large")

        received = 0

        async def bounded_receive() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > MAX_WEBHOOK_BYTES:
                raise HTTPException(413, "Webhook body too large")
            return message

        await super().handle(scope, bounded_receive, send)


async def verify_open_phone_signature(request: Request):
    # signing_key = os.getenv(env_var_name)
    signing_key = os.getenv("QUO_WEBHOOK_SECRET")
    if not signing_key:
        raise HTTPException(403, "QUO_WEBHOOK_SECRET not configured")
    # Parse the fields from the openphone-signature header.
    # Missing or malformed headers come from unsigned callers (scanners, rogue
    # clients); reject them as 403 rather than surfacing a 500 KeyError/IndexError.
    signature = request.headers.get("openphone-signature")
    if not signature:
        logfire.warn("OpenPhone webhook missing openphone-signature header")
        raise HTTPException(403, "Missing signature")
    fields = signature.split(";")
    if len(fields) < 4:
        logfire.warn("OpenPhone webhook malformed openphone-signature header")
        raise HTTPException(403, "Malformed signature")
    timestamp = fields[2]
    provided_digest = fields[3]

    # Compute the data covered by the signature as bytes.
    data = await request.body()
    signed_data_bytes = b"".join([timestamp.encode(), b".", data])

    # Convert the base64-encoded signing key to bytes.
    signing_key_bytes = base64.b64decode(signing_key)

    # Compute the SHA256 HMAC digest.
    # Obtain the digest in base64-encoded form for easy comparison with
    # the digest provided in the openphone-signature header.
    hmac_object = hmac.new(signing_key_bytes, signed_data_bytes, "sha256")
    computed_digest = base64.b64encode(hmac_object.digest()).decode()

    # Make sure the computed digest matches the digest in the openphone header.
    if hmac.compare_digest(provided_digest, computed_digest):
        logfire.info("signature verification succeeded")
        return True
    else:
        logfire.error("signature verification failed")
        raise HTTPException(403, "Signature verification failed")


def extract_event_data(payload: OpenPhoneWebhookPayload) -> dict:
    """Extract relevant fields from the event data based on event type"""
    # Convert the payload to dict first
    payload_dict = payload.model_dump()

    # Convert any datetime objects to ISO format strings in the payload_dict
    def convert_datetime_to_str(obj):
        if isinstance(obj, dict):
            return {k: convert_datetime_to_str(v) for k, v in obj.items()}
        elif isinstance(obj, list):
            return [convert_datetime_to_str(item) for item in obj]
        elif isinstance(obj, datetime):
            return obj.isoformat()
        else:
            return obj

    # Apply the conversion to the entire payload dict
    payload_dict = convert_datetime_to_str(payload_dict)

    event_data = {
        "event_type": payload.type,
        "event_id": payload.id,
        "event_data": payload_dict,  # Use the converted dict
        "event_timestamp": payload.createdAt,  # Changed from created_at to event_timestamp
    }

    # Extract common fields (if they exist on the data_object)
    data_object = payload.data.object
    event_data.update(
        {
            "conversation_id": getattr(data_object, "conversationId", None),
            "user_id": getattr(data_object, "userId", None),
            "phone_number_id": getattr(data_object, "phoneNumberId", None),
        }
    )

    # Extract type-specific fields
    if hasattr(data_object, "from_"):
        event_data["from_number"] = data_object.from_
    if hasattr(data_object, "to"):
        event_data["to_number"] = data_object.to
    if hasattr(data_object, "body"):
        event_data["message_text"] = data_object.body

    return event_data


async def webhook(
    payload: OpenPhoneWebhookPayload, background_tasks: BackgroundTasks, session: DBSession
):
    try:
        # Extract event data
        logfire.info(f"OpenPhone webhook received. type={payload.type} event_id={payload.id} ")

        event_data = extract_event_data(payload)

        sernia_contact = await get_contact_by_slug("sernia")

        if not sernia_contact:
            logfire.error("Sernia contact not found for slug 'sernia'")
            raise HTTPException(500, "Sernia contact not found")

        # Eligibility and the outbox entry commit with the unique webhook. A
        # crash after commit can be recovered without replaying old events.
        team_message = payload.type == "message.received" and sernia_contact.phone_number in (
            event_data.get("to_number") or []
        )
        eligible = False
        if team_message:
            ai_phone = await _get_ai_phone_number()
            eligible = not (
                (ai_phone and event_data.get("from_number") == ai_phone)
                or await contains_emoji((event_data.get("message_text") or "")[:3])
            )
        inserted = (
            await session.execute(
                insert(OpenPhoneEvent)
                .values(**event_data)
                .on_conflict_do_nothing(index_elements=["event_id"])
                .returning(OpenPhoneEvent.id)
            )
        ).scalar_one_or_none()
        if inserted is None:
            await session.rollback()
            return {"message": "Event already processed"}
        request_id = await enqueue_assessment(session, event_data) if eligible else None
        await session.commit()
        logfire.info(f"Successfully recorded OpenPhone event: {payload.type}")
        if request_id:
            # The assessment runs at once after the response. The backstop
            # wake-up retries it if this server stops first.
            await set_backstop()
            background_tasks.add_task(process_request, request_id)
        if not team_message:
            # AI SMS conversation: messages to the AI's phone number directly
            if (
                payload.type == "message.received"
                and event_data.get("phone_number_id") == QUO_SERNIA_AI_PHONE_ID
            ):
                background_tasks.add_task(handle_ai_sms_event, event_data)
            else:
                logfire.info(
                    f"AI Assessment Skipped. to_number: {event_data.get('to_number', [])} payload_type: {payload.type}"
                )

        return {"message": "Event recorded successfully"}

    except IntegrityError as e:
        await session.rollback()
        event_id_for_log = payload.id if hasattr(payload, "id") else "unknown"

        # Check if this is a duplicate key violation on event_id (race condition)
        # PostgreSQL unique_violation error code is '23505'
        is_duplicate_event = (
            hasattr(e, "orig")
            and hasattr(e.orig, "pgcode")
            and e.orig.pgcode == "23505"
            and "event_id" in str(e)
        )

        if is_duplicate_event:
            # Race condition: another request already inserted this event
            logfire.info(
                f"Event {event_id_for_log} already processed (duplicate key race condition), skipping"
            )
            return {"message": "Event already processed"}

        # For other IntegrityErrors, log it as an error with traceback and then raise HTTPException
        log_message = f"Unhandled IntegrityError processing event_id {event_id_for_log}. Full payload: {payload}. Database Error: {e}"
        logfire.exception(log_message)

        raise HTTPException(
            status_code=500,
            detail=f"A database integrity error occurred processing event {event_id_for_log}. Please refer to server logs for details.",
        )
    except Exception as e:
        detailed_error_message = (
            f"Error processing OpenPhone webhook. Full payload: {str(payload)}. Error: {str(e)}"
        )
        logfire.exception(detailed_error_message)
        await session.rollback()
        raise HTTPException(status_code=500, detail=detailed_error_message)


router.add_api_route(
    "/webhook",
    webhook,
    methods=["POST"],
    dependencies=[Depends(verify_open_phone_signature)],
    route_class_override=OpenPhoneWebhookRoute,
)


class SendMessageRequest(BaseModel):
    message: str
    to_phone_number: str
    from_phone_number: str


@router.post("/send_message", dependencies=[Depends(verify_serniacapital_user)])
async def send_message_endpoint(body: SendMessageRequest):
    """Send a single SMS message via OpenPhone."""
    response = await send_message(body.message, body.to_phone_number, body.from_phone_number)
    return {"message": "Message sent", "open_phone_response": response.json()}


@router.get("/contacts", dependencies=[Depends(verify_serniacapital_user)])
async def route_get_contacts_by_external_ids(
    external_ids: list[str] = Query(...),
    sources: list[str] | None = Query(default=None),
    page_token: str | None = None,
):
    return await get_contacts_by_external_ids(external_ids, sources, page_token)


# Working!
@router.post("/create_contacts_in_openphone", dependencies=[Depends(verify_serniacapital_user)])
async def create_contacts_in_openphone(overwrite=False, source_name=None):

    headers = {
        "Authorization": os.getenv("QUO_API_KEY_PORTFOLIO"),
        "Content-Type": "application/json",
    }

    url = "https://api.openphone.com/v1/contact-custom-fields"
    headers = {
        "Authorization": f"{os.getenv('QUO_API_KEY_PORTFOLIO')}",
        "Content-Type": "application/json",
    }
    with observe_tls("quo"):
        custom_fields_raw = requests.get(url, headers=headers, timeout=15).json()["data"]

    custom_field_key_to_name = {field["key"]: field["name"] for field in custom_fields_raw}

    contacts = get_contacts_sheet_as_json()

    response_codes = []
    responses = []

    # The source name needs a timestamp, otherwise API will return 500 error on re-creation
    if not source_name:
        source_name = f"API-Emilio-{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"

    for contact in contacts:
        print(contact["external_id"])

        contact["Lease Start Date"] = contact["Lease Start Date"][:10] + "T00:00:00.000Z"
        contact["Lease End Date"] = contact["Lease End Date"][:10] + "T00:00:00.000Z"

        data = {
            "defaultFields": {
                "company": contact["Company"],
                "emails": [{"name": " Email", "value": contact["Email"]}],
                "firstName": contact["First Name"],
                "lastName": contact["Last Name"],
                "phoneNumbers": [{"name": "Phone", "value": contact["Phone Number"]}],
                "role": contact["Role"],
            },
            "createdByUserId": "USXAiFJxgv",  # Emilio
            "source": source_name,
            "externalId": contact[
                "external_id"
            ],  # "e" + contact["Phone Number"],   # contact["external_id"]
            "customFields": [
                {"key": key, "value": contact[field_name]}
                for key, field_name in custom_field_key_to_name.items()
            ],
        }
        # pprint(data)

        # get contact by external id
        existing_contacts = await get_contacts_by_external_ids(
            external_ids=[contact["external_id"]]
        )
        if not can_sync_contact(contact["Company"], existing_contacts["data"]):
            logfire.warn("Skipping protected Quo contact in spreadsheet import")
            continue
        skip = False
        if len(existing_contacts["data"]) > 0:
            if overwrite:
                print("Contact already exists, deleting...")
                # delete contact(s)
                for existing_contact in existing_contacts["data"]:
                    url = f"https://api.openphone.com/v1/contacts/{existing_contact['id']}"
                    with observe_tls("quo"):
                        response = requests.delete(url, headers=headers, timeout=15)
                    invalidate_contact_cache()
                    pprint(response)
            else:
                print("Contact already exists, skipping...")
                skip = True

        if not skip:
            time.sleep(1)
            with observe_tls("quo"):
                response = requests.post(
                    "https://api.openphone.com/v1/contacts", headers=headers, json=data, timeout=15
                )
            invalidate_contact_cache()
            response_codes.append(response.status_code)
            pprint(response.json())
            pprint(response.status_code)
            responses.append(response.json())

    assert set(response_codes) == set([201]) or response_codes == []


@router.get("/tenants", dependencies=[Depends(verify_serniacapital_user)])
async def get_tenant_data():
    """
    Fetch tenant contact data from the Google Sheet.
    Adds an 'Active Lease' boolean field based on Lease Start/End Dates.
    Requires the user to be authenticated with a @serniacapital.com email.
    """
    try:
        logfire.info("Fetching tenant contacts from Google Sheet for SerniaCapital user")
        tenant_data = get_contacts_sheet_as_json()
        logfire.info(f"Retrieved {len(tenant_data)} total tenant contacts from sheet")

        # Add 'Active Lease' field
        today = date.today()
        processed_data = []
        for tenant in tenant_data:
            try:
                start_date_str = tenant.get("Lease Start Date")
                end_date_str = tenant.get("Lease End Date")

                is_active = False
                if start_date_str and end_date_str:
                    # Attempt to parse YYYY-MM-DD format (or first 10 chars)
                    start_date = date.fromisoformat(start_date_str[:10])
                    end_date = date.fromisoformat(end_date_str[:10])
                    if start_date <= today <= end_date:
                        is_active = True

                tenant["Active Lease"] = is_active
                processed_data.append(tenant)
            except (ValueError, TypeError) as date_err:
                logfire.warn(
                    f"Could not parse dates for tenant {tenant.get('external_id', '<no_id>')}: {date_err}. Setting Active Lease to False."
                )
                tenant["Active Lease"] = False  # Default to False if dates are invalid
                processed_data.append(tenant)

        return processed_data
    except Exception as e:
        logfire.exception(f"Failed to fetch or process tenant contacts: {str(e)}")
        raise HTTPException(
            status_code=500, detail=f"Failed to fetch or process tenant contacts: {str(e)}"
        )
