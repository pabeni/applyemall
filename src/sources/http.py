"""Shared httpx client with the external-write guard and a request log."""

from __future__ import annotations

import httpx

from .. import __version__, safety

USER_AGENT = f"applyemall/{__version__}"


class RequestLog:
    """Keeps (method, url) of every request, for the dry-run audit."""

    def __init__(self, limit: int = 2000):
        self.entries: list[tuple[str, str]] = []
        self.limit = limit

    def add(self, method: str, url: str) -> None:
        self.entries.append((method, url))
        del self.entries[: -self.limit]

    def non_get(self) -> list[tuple[str, str]]:
        return [e for e in self.entries if e[0] not in ("GET", "HEAD")]


def make_client(log: RequestLog | None = None,
                transport: httpx.AsyncBaseTransport | None = None,
                timeout: float = 60.0) -> httpx.AsyncClient:
    async def on_request(request: httpx.Request) -> None:
        safety.check_http(request.method, str(request.url))
        if log is not None:
            log.add(request.method, str(request.url))

    return httpx.AsyncClient(
        timeout=timeout, follow_redirects=True, transport=transport,
        headers={"User-Agent": USER_AGENT},
        event_hooks={"request": [on_request]},
    )
