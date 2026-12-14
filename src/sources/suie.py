"""Fetch and parse the Suie review queue page."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path

import httpx

from ..config import SuieCfg
from ..models import Series

MARKER = "const seriesData = "
GEN_RE = re.compile(r'const generatedAt = "([^"]+)"')


class SuieError(Exception):
    pass


@dataclass
class SuieSnapshot:
    series: list[Series]
    generated_at: str | None


def parse_html(html: str) -> SuieSnapshot:
    i = html.find(MARKER)
    if i < 0:
        raise SuieError("seriesData not found in the Suie page (format changed?)")
    start = i + len(MARKER)
    end = html.find("\n", start)
    raw = html[start:end if end >= 0 else None].strip().rstrip(";")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise SuieError(f"cannot decode seriesData: {e}") from e
    if not isinstance(data, list):
        raise SuieError("seriesData is not a list")
    m = GEN_RE.search(html)
    return SuieSnapshot([Series.from_json(d) for d in data], m.group(1) if m else None)


def filter_series(series: list[Series], cfg: SuieCfg, exclude: set[int] = frozenset(),
                  text: str = "") -> list[Series]:
    text = text.lower().strip()
    out = []
    for s in series:
        if s.id in exclude:
            continue
        if cfg.states and (s.state or "") not in cfg.states:
            continue
        if cfg.delegates and not any(d in cfg.delegates for d in s.delegates):
            continue
        if s.is_inactive and not cfg.show_inactive:
            continue
        if text and text not in f"{s.id} {s.title} {s.author} {s.tree}".lower():
            continue
        out.append(s)
    out.sort(key=lambda s: s.score)
    return out


class SuieClient:
    """Conditional GET with an on-disk cache of the last page."""

    def __init__(self, cfg: SuieCfg, client: httpx.AsyncClient, cache_dir: Path):
        self.cfg = cfg
        self.client = client
        self.cache_html = cache_dir / "suie.html"
        self.cache_meta = cache_dir / "suie.meta.json"

    async def fetch(self, force: bool = False) -> SuieSnapshot:
        headers = {}
        meta = {}
        if not force and self.cache_html.exists() and self.cache_meta.exists():
            try:
                meta = json.loads(self.cache_meta.read_text())
            except ValueError:
                meta = {}
            if meta.get("etag"):
                headers["If-None-Match"] = meta["etag"]
            if meta.get("last_modified"):
                headers["If-Modified-Since"] = meta["last_modified"]
        url = self.cfg.url
        if url.startswith("file://") or url.startswith("/"):
            html = Path(url.removeprefix("file://")).read_text()
        else:
            r = await self.client.get(url, headers=headers)
            if r.status_code == 304:
                html = self.cache_html.read_text()
            else:
                r.raise_for_status()
                html = r.text
                self.cache_html.parent.mkdir(parents=True, exist_ok=True)
                self.cache_html.write_text(html)
                self.cache_meta.write_text(json.dumps({
                    "etag": r.headers.get("etag"),
                    "last_modified": r.headers.get("last-modified"),
                }))
        return await asyncio.to_thread(parse_html, html)
