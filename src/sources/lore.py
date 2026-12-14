"""Fetch raw messages from lore.kernel.org."""

from __future__ import annotations

from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from urllib.parse import quote

import httpx

LORE = "https://lore.kernel.org/all"


class LoreError(Exception):
    pass


def parse_message(raw: bytes) -> EmailMessage:
    # lore /raw is an mbox with a leading "From " line.
    if raw.startswith(b"From "):
        raw = raw.split(b"\n", 1)[1]
    return BytesParser(policy=policy.default).parsebytes(raw)


class Lore:
    def __init__(self, client: httpx.AsyncClient, base: str = LORE):
        self.client = client
        self.base = base.rstrip("/")

    async def get_raw(self, msgid: str) -> bytes:
        msgid = msgid.strip().strip("<>")
        url = f"{self.base}/{quote(msgid, safe='@+')}/raw"
        r = await self.client.get(url)
        if r.status_code >= 400:
            raise LoreError(f"GET {url}: HTTP {r.status_code}")
        return r.content

    async def get_message(self, msgid: str) -> EmailMessage:
        return parse_message(await self.get_raw(msgid))
