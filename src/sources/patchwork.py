"""Minimal async patchwork REST client."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import httpx

from ..config import PatchworkCfg


class PatchworkError(Exception):
    pass


@dataclass
class StateResult:
    patch_id: int
    ok: bool
    message: str = ""


class Patchwork:
    def __init__(self, cfg: PatchworkCfg, client: httpx.AsyncClient, dry_run: bool,
                 audit: Callable[[str], None] | None = None):
        self.cfg = cfg
        self.client = client
        self.dry_run = dry_run
        self.audit = audit or (lambda msg: None)
        self._token: str | None = None
        self._series_cache: dict[int, dict] = {}

    async def _get(self, url: str) -> dict | list:
        if not url.startswith("http"):
            url = f"{self.cfg.api}/{url.lstrip('/')}"
        r = await self.client.get(url)
        if r.status_code >= 400:
            raise PatchworkError(f"GET {url}: HTTP {r.status_code}")
        return r.json()

    async def get_text(self, url: str) -> str:
        r = await self.client.get(url)
        if r.status_code >= 400:
            raise PatchworkError(f"GET {url}: HTTP {r.status_code}")
        return r.text

    async def get_series(self, series_id: int, cached: bool = True) -> dict:
        if cached and series_id in self._series_cache:
            return self._series_cache[series_id]
        data = await self._get(f"series/{series_id}/")
        self._series_cache[series_id] = data
        return data

    async def get_patch(self, patch_id: int) -> dict:
        return await self._get(f"patches/{patch_id}/")

    async def get_cover(self, cover_id: int) -> dict:
        return await self._get(f"covers/{cover_id}/")

    async def get_checks(self, patch_id: int) -> list:
        return await self._get(f"patches/{patch_id}/checks/")

    async def get_comments(self, patch_id: int) -> list:
        return await self._get(f"patches/{patch_id}/comments/")

    def _auth(self) -> dict:
        if self._token is None:
            self._token = self.cfg.get_token()
        if not self._token:
            raise PatchworkError("no patchwork token (set patchwork.token or token_cmd)")
        return {"Authorization": f"Token {self._token}"}

    async def set_series_state(self, series_id: int, state: str) -> list[StateResult]:
        """Set every patch of the series to a state. Never raises per patch."""
        series = await self.get_series(series_id, cached=False)
        results: list[StateResult] = []
        for p in series.get("patches", []):
            pid = p["id"]
            if self.dry_run:
                msg = f"dry-run: would PATCH patch {pid} state={state}"
                self.audit(msg)
                results.append(StateResult(pid, True, msg))
                continue
            try:
                r = await self.client.patch(f"{self.cfg.api}/patches/{pid}/",
                                            json={"state": state}, headers=self._auth())
                if r.status_code >= 400:
                    results.append(StateResult(pid, False, f"HTTP {r.status_code}: {r.text[:200]}"))
                else:
                    results.append(StateResult(pid, True, "ok"))
            except Exception as e:  # noqa: BLE001 - report, keep going
                results.append(StateResult(pid, False, str(e)))
        return results
