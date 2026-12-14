"""Async git / b4 helpers."""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
from email.utils import parseaddr
from pathlib import Path

from . import safety
from .config import TreeCfg


class GitError(Exception):
    def __init__(self, argv: list[str], rc: int | None, output: str):
        self.argv, self.rc, self.output = argv, rc, output
        super().__init__(f"{' '.join(argv[:4])} failed ({rc}): {output.strip()[-600:]}")


class PushRejected(GitError):
    pass


async def run(argv: list[str], cwd: Path | None = None, env: dict | None = None,
              input: bytes | None = None, check: bool = True,
              timeout: float = 900) -> tuple[int, str]:
    full_env = None
    if env:
        full_env = dict(os.environ)
        full_env.update(env)
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=str(cwd) if cwd else None, env=full_env,
        stdin=asyncio.subprocess.PIPE if input is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(input), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise GitError(argv, None, "timed out")
    text = out.decode("utf-8", "replace")
    if check and proc.returncode != 0:
        raise GitError(argv, proc.returncode, text)
    return proc.returncode, text


class Git:
    def __init__(self, path: Path):
        self.path = Path(path)

    async def __call__(self, *args: str, env: dict | None = None, input: bytes | None = None,
                       timeout: float = 900) -> str:
        return (await run(["git", *args], cwd=self.path, env=env, input=input, timeout=timeout))[1]

    async def rc(self, *args: str, env: dict | None = None, timeout: float = 900) -> tuple[int, str]:
        return await run(["git", *args], cwd=self.path, env=env, check=False, timeout=timeout)

    async def rev_parse(self, ref: str) -> str:
        return (await self("rev-parse", "--verify", "-q", f"{ref}^{{commit}}")).strip()

    async def commits(self, base: str, head: str) -> list[tuple[str, str]]:
        out = await self("log", "--reverse", "--format=%H%x00%s", f"{base}..{head}")
        return [tuple(line.split("\0", 1)) for line in out.splitlines() if line]

    async def patch_ids(self, base: str, head: str) -> list[str]:
        log = await self("log", "--reverse", "-p", "--format=commit %H", f"{base}..{head}")
        if not log.strip():
            return []
        out = await self("patch-id", "--stable", input=log.encode())
        by_commit = {}
        for line in out.splitlines():
            pid, _, sha = line.partition(" ")
            by_commit[sha] = pid
        return [by_commit.get(sha, "") for sha, _ in await self.commits(base, head)]


class Worktree(Git):
    """A detached worktree used only for applying patches (no builds)."""

    @classmethod
    async def ensure(cls, repo: Git, path: Path, start: str) -> "Worktree":
        path = Path(path)
        if (path / ".git").exists():
            return cls(path)
        await repo.rc("worktree", "prune")
        path.parent.mkdir(parents=True, exist_ok=True)
        await repo("worktree", "add", "--detach", "-f", str(path), start)
        return cls(path)

    async def abort_ops(self) -> None:
        gitdir = Path((await self("rev-parse", "--git-dir")).strip())
        if not gitdir.is_absolute():
            gitdir = self.path / gitdir
        if (gitdir / "rebase-apply").exists():
            await self.rc("am", "--abort")
        if (gitdir / "CHERRY_PICK_HEAD").exists() or (gitdir / "sequencer").exists():
            await self.rc("cherry-pick", "--abort")
        if (gitdir / "MERGE_HEAD").exists():
            await self.rc("merge", "--abort")

    async def reset(self, sha: str) -> None:
        await self.abort_ops()
        await self("checkout", "-q", "-f", "--detach", sha)
        await self("reset", "-q", "--hard", sha)
        await self("clean", "-fdq")

    async def head(self) -> str:
        return await self.rev_parse("HEAD")

    async def am(self, mbox: Path) -> tuple[bool, str]:
        rc, out = await self.rc("am", str(mbox))
        if rc:
            await self.rc("am", "--abort")
        return rc == 0, out

    async def cherry_pick(self, base: str, head: str) -> tuple[bool, str]:
        if base == head:
            return True, ""
        rc, out = await self.rc("cherry-pick", "--allow-empty", f"{base}..{head}")
        if rc:
            await self.rc("cherry-pick", "--abort")
        return rc == 0, out

    async def merge(self, tip: str, message: str) -> tuple[bool, str]:
        with tempfile.NamedTemporaryFile("w", prefix="applyemall-merge-", delete=False) as f:
            f.write(message)
            name = f.name
        try:
            rc, out = await self.rc("merge", "--no-ff", "--signoff", "--no-edit", "-q",
                                    "-F", name, tip)
        finally:
            os.unlink(name)
        if rc:
            await self.rc("merge", "--abort")
        return rc == 0, out


async def fetch_upstream(repo: Git, tree: TreeCfg, do_fetch: bool = True) -> str:
    """Return the upstream tip, fetching it into a private ref first."""
    ref = f"refs/applyemall/upstream/{tree.name}"
    if do_fetch:
        await repo("fetch", "--no-tags", "-q", tree.remote, f"+refs/heads/{tree.branch}:{ref}",
                   timeout=600)
        return await repo.rev_parse(ref)
    for cand in (ref, f"{tree.remote}/{tree.branch}", tree.branch):
        rc, out = await repo.rc("rev-parse", "--verify", "-q", f"{cand}^{{commit}}")
        if rc == 0:
            return out.strip()
    raise GitError(["rev-parse", ref], 1, "no upstream ref found")


async def resolve_push_url(repo: Git, target: str) -> str:
    if "/" in target or ":" in target:
        return target
    rc, out = await repo.rc("remote", "get-url", "--push", target)
    if rc:
        raise GitError(["remote", "get-url", target], rc, out)
    return out.strip()


async def push(repo: Git, target: str, sha: str, ref: str, force: bool = False) -> str:
    url = await resolve_push_url(repo, target)
    safety.check_git_target(url)
    args = ["push", "-q", "--no-verify"] + (["-f"] if force else []) + [target, f"{sha}:{ref}"]
    rc, out = await repo.rc(*args, timeout=600)
    if rc:
        argv = ["git", *args]
        if re.search(r"non-fast-forward|\[rejected\]|fetch first", out):
            raise PushRejected(argv, rc, out)
        raise GitError(argv, rc, out)
    return out


async def b4_am(cwd: Path, msgid: str, outdir: Path, name: str, args: list[str],
                linkmask: str = "", version: int | None = None) -> Path:
    outdir.mkdir(parents=True, exist_ok=True)
    env = {}
    if linkmask:
        env = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "b4.linkmask",
               "GIT_CONFIG_VALUE_0": linkmask}
    argv = ["b4", "am", "-o", str(outdir), "-n", name, *args]
    if version:
        argv += ["-v", str(version)]
    argv.append(msgid.strip("<>"))
    _, out = await run(argv, cwd=cwd, env=env, timeout=300)
    mbox = outdir / f"{name}.mbx"
    if not mbox.exists() or mbox.stat().st_size == 0:
        raise GitError(argv, 0, f"b4 produced no mbox: {out[-600:]}")
    return mbox


# -- merge commit message, following ~/devel/pw/pw-apply ----------------------

SHORTLOG_RE = re.compile(r"^[A-Za-z. ]* \([0-9]+\):$")


def cover_slug(name: str) -> str:
    s = re.sub(r"^\s*(\[[^\]]*\]\s*)+", "", name)
    s = re.sub(r"[^a-z0-9_-]+", "-", s.lower())
    return re.sub(r"-+", "-", s).strip("-") or "series"


def cover_subject(name: str) -> str:
    return re.sub(r"^\s*(\[[^\]]*\]\s*)+", "", name).strip()


def cover_body(text: str) -> str:
    """Cover letter body up to the shortlog, like pw-apply's awk script."""
    lines = text.replace("\r\n", "\n").split("\n")
    out = []
    for line in lines:
        if SHORTLOG_RE.match(line):
            break
        out.append(line)
    body = "\n".join(out)
    idx = body.rfind("\n-- \n")
    if idx >= 0:
        body = body[:idx]
    return body.strip("\n")


def cover_author(from_header: str) -> str:
    name, addr = parseaddr(from_header)
    return name or addr


def merge_message(slug: str, author: str, subject: str, body: str, msgid: str) -> str:
    return (f"Merge branch '{slug}'\n\n{author} says:\n\n====================\n"
            f"{subject}\n\n{body}\n====================\n\n"
            f"Link: https://patch.msgid.link/{msgid.strip('<>')}\n")
