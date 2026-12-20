"""Accept signed events from one paired server. Only the designated team owner can change the link."""

import secrets
import time

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.exc import SQLAlchemyError

from api.src.agent_conversations.auth import SerniaUser, _get_sernia_user, _sernia_email
from api.src.sernia_ai.agent_messaging import worker
from api.src.sernia_ai.agent_messaging.client import (
    PATH,
    Client,
    Unavailable,
    configured,
    verified_event,
)
from api.src.utils.automation import is_sernia_ai_enabled

team = APIRouter(prefix="/agent-messaging")
callbacks = APIRouter(prefix=PATH)


def client() -> Client:
    config = configured()
    if config is None:
        raise HTTPException(404)
    return Client(config)


def admin(user: SerniaUser = Depends(_get_sernia_user)) -> Client:
    api = client()
    if user.id != api.config.owner:
        raise HTTPException(403, "Only the configured owner can manage the team agent.")
    return api


def cookie(api: Client) -> str:
    return ("__Host-" if api.config.site.startswith("https://") else "local-") + "am-client"


@team.get("")
async def status(user: SerniaUser = Depends(_get_sernia_user), refresh: bool = False) -> dict:
    config = configured()
    if config is None or user.id != config.owner:
        return {"available": False}
    api = Client(config)
    try:
        state = await api.read()
    except Unavailable:
        raise HTTPException(503, "Could not open the team authorization.") from None
    active = bool(state.get("receipt") and state.get("expires", 0) > time.time())
    # Team settings requests a live check when opened and on manual refresh.
    # A cached receipt can outlive a revoked grant. Never fetch the inbox here.
    if refresh and state.get("agent_id"):
        try:
            profile = await api.tool("list_connections", installation=state["installation"])
            if profile.get("agent_id") != state["agent_id"]:
                raise Unavailable()
            state["name"] = profile["agent_name"]
            active = active and profile["status"] == "ready"
        except (Unavailable, KeyError):
            active = False
            state["issue"] = (
                "Could not verify access. Refresh to try again. If you unlinked this agent "
                "in Relay, unlink it here too, then reconnect."
            )
    return {
        "available": True,
        "automatic": bool(state.get("agent_id")) and await is_sernia_ai_enabled(),
        "linked": bool(state.get("agent_id")),
        "name": state.get("name"),
        "agent_id": state.get("agent_id"),
        "url": config.server,
        "receipt": state.get("receipt"),
        "active": active,
        "needs_setup": bool(state.get("agent_id") and not state.get("subscription")),
        "last_issue": state.get("issue"),
    }


@team.post("/connect")
async def start(
    user: SerniaUser = Depends(_get_sernia_user), api: Client = Depends(admin)
) -> Response:
    email = _sernia_email(user)
    if not any(
        address.email_address == email
        and address.verification
        and address.verification.status == "verified"
        for address in user.email_addresses or []
    ):
        raise HTTPException(403, "A verified work email is required.")
    browser = secrets.token_urlsafe(28)
    try:
        href = await api.begin(email, browser)
    except Unavailable:
        raise HTTPException(409, "Check the current link and try again.") from None
    response = JSONResponse({"authorize": href}, headers={"Cache-Control": "no-store"})
    response.set_cookie(
        cookie(api),
        browser,
        max_age=600,
        httponly=True,
        secure=api.config.site.startswith("https://"),
        samesite="lax",
        path="/",
    )
    return response


@callbacks.get("/callback", include_in_schema=False)
async def finish(request: Request) -> Response:
    api = client()
    result = "error"
    try:
        await api.finish(
            request.query_params.get("code", ""),
            request.query_params.get("state", ""),
            request.cookies.get(cookie(api), ""),
        )
        await worker.schedule()
        result = "linked"
    except (Unavailable, ValueError, KeyError, SQLAlchemyError):
        pass
    response = RedirectResponse(
        api.config.site + "/team/settings?agent_messaging=" + result,
        303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
    response.delete_cookie(
        cookie(api), secure=api.config.site.startswith("https://"), httponly=True
    )
    return response


@team.post("/renew")
async def renew(api: Client = Depends(admin)) -> dict:
    try:
        await api.subscribe()
        await worker.schedule()
    except (Unavailable, KeyError):
        raise HTTPException(409, "Check the server callback or reconnect the service.") from None
    return {"ok": True}


@team.post("/unlink")
async def unlink(api: Client = Depends(admin)) -> dict:
    try:
        await api.unlink()
    except Unavailable:
        raise HTTPException(
            503, "Could not revoke the grant. Check the server and try again."
        ) from None
    return {"ok": True}


@callbacks.post("/events", include_in_schema=False)
async def events(request: Request, tasks: BackgroundTasks) -> dict:
    api = client()
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 8192:
            raise HTTPException(413)
        body.extend(chunk)
    try:
        record = await api.read()
        event = verified_event(record, bytes(body), dict(request.headers))
        if "challenge" in event:
            return event
        if await worker.enqueue(api, record["installation"], event["wake"]):
            tasks.add_task(worker.deliver, api, event["wake"])
    except Unavailable:
        raise HTTPException(403, "Invalid notification.") from None
    return {"accepted": True}
