"""Guard against writes to external resources.

When APPLYEMALL_NO_EXTERNAL_WRITES=1 is set, every code path that could change
something outside this machine raises ExternalWriteBlocked instead of acting:
non-GET HTTP requests, sending mail, git pushes and remote build jobs.
APPLYEMALL_ALLOWED_ROOTS (colon separated) lists the local directories that
git pushes and build jobs may still target, and only on localhost.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

ENV_GUARD = "APPLYEMALL_NO_EXTERNAL_WRITES"
ENV_ROOTS = "APPLYEMALL_ALLOWED_ROOTS"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class ExternalWriteBlocked(RuntimeError):
    pass


def guard_active() -> bool:
    return os.environ.get(ENV_GUARD, "") not in ("", "0")


def allowed_roots() -> list[Path]:
    raw = os.environ.get(ENV_ROOTS, "")
    return [Path(p).expanduser().resolve() for p in raw.split(":") if p]


def _under_allowed(path: str) -> bool:
    p = Path(path).expanduser().resolve()
    return any(p == r or r in p.parents for r in allowed_roots())


def split_git_target(target: str) -> tuple[str | None, str]:
    """Return (host, path) for a git URL; host None means a local path."""
    if "://" in target:
        u = urlsplit(target)
        if u.scheme == "file":
            return None, u.path
        return (u.hostname or ""), u.path
    if ":" in target and not target.startswith(("/", ".", "~")):
        hostpart, path = target.split(":", 1)
        return hostpart.rsplit("@", 1)[-1], path
    return None, target


def check_http(method: str, url: str) -> None:
    if guard_active() and method.upper() not in ("GET", "HEAD", "OPTIONS"):
        raise ExternalWriteBlocked(f"blocked {method} {url} ({ENV_GUARD} is set)")


def check_mail() -> None:
    if guard_active():
        raise ExternalWriteBlocked(f"blocked sending mail ({ENV_GUARD} is set)")


def check_git_target(target: str) -> None:
    """Called before any git push. A bare remote name is resolved by the caller."""
    if not guard_active():
        return
    host, path = split_git_target(target)
    if host is not None and host not in LOCAL_HOSTS:
        raise ExternalWriteBlocked(f"blocked push to {target}: not a local host")
    if not _under_allowed(path):
        raise ExternalWriteBlocked(f"blocked push to {target}: outside {ENV_ROOTS}")


def check_remote_host(host: str, path: str) -> None:
    """Called before running anything on the build host."""
    if not guard_active():
        return
    if host not in LOCAL_HOSTS or not _under_allowed(path):
        raise ExternalWriteBlocked(f"blocked remote job on {host}:{path}")
