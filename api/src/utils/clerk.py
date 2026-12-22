import asyncio
import os
import time
from typing import Annotated, Any

import logfire
from clerk_backend_api import AuthenticateRequestOptions, Clerk, RequestState, Session, User
from fastapi import Depends, HTTPException, Request, status
from sernia_mcp.core.identity import is_clerk_test_email

# Initialize Clerk client
clerk_secret_key = os.getenv("CLERK_SECRET_KEY")
if not clerk_secret_key:
    raise ValueError("CLERK_SECRET_KEY is not set")

clerk_client = Clerk(bearer_auth=clerk_secret_key)

# Documentation: https://github.com/clerk/clerk-sdk-python?tab=readme-ov-file#sdk-installation

# TTL cache for Clerk user lookups — avoids hitting Clerk API on every request.
# Key: user_id, Value: {"user": User, "ts": float}
_user_cache: dict[str, dict[str, Any]] = {}
_USER_CACHE_TTL = 300  # 5 minutes


def _get_cached_user(user_id: str) -> User | None:
    entry = _user_cache.get(user_id)
    if entry and (time.time() - entry["ts"]) < _USER_CACHE_TTL:
        return entry["user"]
    return None


def _set_cached_user(user_id: str, user: User) -> None:
    _user_cache[user_id] = {"user": user, "ts": time.time()}


async def get_auth_state(request: Request) -> RequestState:
    """
    FastAPI dependency that returns the authenticated state from Clerk.
    authenticate_request has no async variant, so we run it in a thread
    to avoid blocking the event loop.

    Only browser session tokens are accepted. Clerk's default also verifies
    OAuth access tokens, API keys and machine tokens; those come back here as
    signed out, so every caller answers them with a 401. The one OAuth path
    is ``verify_serniacapital_oauth_user``.
    """
    auth_state = await asyncio.to_thread(
        clerk_client.authenticate_request,
        request,
        AuthenticateRequestOptions(accepts_token=["session_token"]),
    )
    return auth_state


async def is_signed_in(request: Request) -> bool:
    """
    FastAPI dependency that checks if the user is signed in.
    """
    auth_state = await get_auth_state(request)

    if not auth_state.is_signed_in:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User is not signed in.",
        )
    return auth_state.is_signed_in


async def get_auth_session(request: Request) -> Session:
    """
    FastAPI dependency that validates the JWT token and returns the Clerk session.
    Raises 401 if token is invalid or missing.
    """
    auth_state = await get_auth_state(request)

    if not auth_state.is_signed_in:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User is not signed in.",
        )

    session_id = auth_state.payload["sid"]
    session = await clerk_client.sessions.get_async(session_id=session_id)
    return session


async def get_auth_user(request: Request) -> User:
    """
    FastAPI dependency that returns the authenticated user from Clerk.
    Uses a TTL cache to avoid hitting Clerk API on every request.
    """
    auth_state = await get_auth_state(request)

    if not auth_state.is_signed_in:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User is not signed in.",
        )

    user_id = auth_state.payload["sub"]

    cached = _get_cached_user(user_id)
    if cached:
        return cached

    user = await clerk_client.users.get_async(user_id=user_id)
    if user:
        _set_cached_user(user_id, user)
    return user


# Type alias for dependency injection - use this in route handlers:
#   async def my_route(user: AuthUser):
AuthUser = Annotated[User, Depends(get_auth_user)]


def verified_domain_email(user: User, domain: str) -> str | None:
    """Select a verified mailbox only for accounts without a verified test alias.

    A second sign-in address authenticates the same account. Check all of them
    even when the first one already matches the team domain.
    """
    match = None
    for address in user.email_addresses or []:
        if getattr(getattr(address, "verification", None), "status", None) != "verified":
            continue
        email = address.email_address
        if is_clerk_test_email(email):
            return None
        if match is None and email.endswith(domain):
            match = email
    return match


def _require_verified_domain(user: User, domain: str) -> User:
    """``user`` if they have a verified email at ``domain``, otherwise 401."""
    if verified_domain_email(user, domain):
        logfire.info(f"User {user.id} successfully verified for domain '{domain}'.")
        return user
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=f"User is not authorized to access this resource. Please use a verified {domain} email.",
    )


async def verify_serniacapital_oauth_user(request: Request, *, client_id: str) -> User:
    """The user behind a Clerk OAuth access token issued to one OAuth client.

    For a service that holds a signed-in user's OAuth token and calls this API
    on their behalf (the Sernia MCP service). Clerk verifies the token, which
    must have been issued to ``client_id``; a token any other OAuth client was
    given is refused. The user must have a verified @serniacapital.com email,
    the same as for a browser session.

    Only OAuth access tokens are accepted here: a session token, API key or
    machine token is refused.
    """
    if not client_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="OAuth access tokens are not accepted here.",
        )
    auth_state = await asyncio.to_thread(
        clerk_client.authenticate_request,
        request,
        AuthenticateRequestOptions(accepts_token=["oauth_token"]),
    )
    payload = auth_state.payload or {}
    if not auth_state.is_signed_in or payload.get("client_id") != client_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This OAuth access token is not accepted here.",
        )
    user_id = payload.get("subject")
    if not isinstance(user_id, str) or not user_id.startswith("user_"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This OAuth access token does not belong to a user.",
        )
    user = _get_cached_user(user_id)
    if user is None:
        # Only a fresh lookup is cached, so a cached profile still expires
        # however often the caller comes back, as in ``get_auth_user``.
        user = await clerk_client.users.get_async(user_id=user_id)
        if user:
            _set_cached_user(user_id, user)
    return _require_verified_domain(user, "@serniacapital.com")


async def verify_domain(request: Request, domain: str) -> User:
    """
    FastAPI dependency that verifies if the user has a verified email from a specific domain.

    Args:
        request: FastAPI request object
        domain: Domain to verify (e.g. "@serniacapital.com")

    Returns:
        The authenticated User if authorized. Raises HTTPException with status 401 if not authorized.
    """
    user: User = await get_auth_user(request)
    return _require_verified_domain(user, domain)


async def verify_serniacapital_user(request: Request) -> User:
    """
    FastAPI dependency that verifies if the user has a verified email from @serniacapital.com.
    Returns the authenticated User object.
    """
    return await verify_domain(request, "@serniacapital.com")


# Type alias for Sernia Capital authenticated users - combines auth + domain verification in one call
SerniaUser = Annotated[User, Depends(verify_serniacapital_user)]
