"""Verified Sernia team identity shared by operational routers."""

from clerk_backend_api import User
from fastapi import HTTPException, Request

from api.src.utils.clerk import verify_serniacapital_user


async def _sernia_gate(request: Request) -> None:
    """Router-level dependency: verify @serniacapital.com and stash user."""
    user = await verify_serniacapital_user(request)
    request.state.sernia_user = user


async def _get_sernia_user(request: Request) -> User:
    """Per-endpoint dependency: retrieve user set by the router gate."""
    return request.state.sernia_user


SerniaUser = User  # plain type alias — resolved by _get_sernia_user dependency


def _display_name(user: User) -> str:
    return f"{user.first_name or ''} {user.last_name or ''}".strip() or "User"


def _sernia_email(user: User) -> str:
    """Bind tool and mailbox defaults to the address verified by the team gate."""
    for address in user.email_addresses or []:
        if (
            address.email_address.endswith("@serniacapital.com")
            and getattr(getattr(address, "verification", None), "status", None) == "verified"
        ):
            return address.email_address
    raise HTTPException(403, "A verified Sernia Capital email is required.")
