"""Verified Sernia team identity shared by operational routers."""

from clerk_backend_api import User
from fastapi import HTTPException, Request

from api.src.utils.clerk import verified_domain_email, verify_serniacapital_user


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
    if email := verified_domain_email(user, "@serniacapital.com"):
        return email
    raise HTTPException(403, "A verified Sernia Capital email is required.")


def is_team_admin(user: User) -> bool:
    """The team administrator must have a verified primary staff address."""
    return any(
        email.id == user.primary_email_address_id
        and email.email_address.lower() == "emilio@serniacapital.com"
        and email.verification
        and email.verification.status == "verified"
        for email in user.email_addresses
    )
