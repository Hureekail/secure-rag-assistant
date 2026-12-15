"""Outbound HTTP: one client configuration, bearer headers and bounded reads.

Clients follow no redirects and ignore proxy variables of the environment, so a call goes only
where the code sends it. A response body is read up to a limit, never all of it.
"""

from typing import Any

import httpx2


def make_client(*, timeout: float, proxy: str | None = None, **options: Any) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        timeout=timeout, follow_redirects=False, trust_env=False, proxy=proxy, **options
    )


def bearer(token: str, accept: str = "application/json") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Accept": accept}


async def read_limited(response: httpx2.Response, limit: int) -> tuple[bytes, bool]:
    """At most ``limit`` bytes of the body, and whether that was all of it."""
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body += chunk
        if len(body) > limit:
            return bytes(body[:limit]), False
    return bytes(body), True
