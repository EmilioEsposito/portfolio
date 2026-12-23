"""Single inference gateway. Never fall back to a direct provider key."""

from functools import cache

from openai import AsyncOpenAI, OpenAI
from pydantic_ai.providers.openrouter import OpenRouterProvider

from api import HOSTED_API, operational_openrouter_key

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


async def _async_operational_key() -> str:
    return operational_openrouter_key()


def operational_openrouter_provider() -> OpenRouterProvider:
    if HOSTED_API:
        return OpenRouterProvider(api_key=operational_openrouter_key())
    # Import-time agents also serve offline commands. The SDK calls this supplier
    # before sending a request, so a missing local key disables inference only.
    return OpenRouterProvider(
        openai_client=AsyncOpenAI(base_url=OPENROUTER_BASE_URL, api_key=_async_operational_key)
    )


@cache
def async_openrouter_client() -> AsyncOpenAI:
    return AsyncOpenAI(
        api_key=operational_openrouter_key(),
        base_url=OPENROUTER_BASE_URL,
        timeout=30,
        max_retries=0,
    )


@cache
def openrouter_client() -> OpenAI:
    return OpenAI(
        api_key=operational_openrouter_key(),
        base_url=OPENROUTER_BASE_URL,
        timeout=30,
        max_retries=0,
    )
