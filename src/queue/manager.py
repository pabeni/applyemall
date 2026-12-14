"""Apply queue: stacking, remote build/check, apply and push."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from .. import gitops
from ..config import Config
from ..gitops import Git, PushRejected, Worktree
from ..mail import message_body
from ..models import Series
from ..sources.lore import parse_message
from ..sources.patchwork import Patchwork
from .remote import RemoteError, RemoteRunner, summarize
from .store import QueueEntry, Store


class QueueError(Exception):
    pass


@dataclass
class CoverInfo:
    slug: str
    author: str
    subject: str
    body: str
    msgid: str


class SeriesSource(Protocol):
    async def mbox(self, entry: QueueEntry, outdir: Path, cwd: Path) -> Path: ...
    async def cover(self, entry: QueueEntry) -> CoverInfo | None: ...


class B4PatchworkSource:
    """Production source: b4 for the mbox (trailers, Link:), patchwork for the cover."""

    def __init__(self, cfg: Config, pw: Patchwork):
        self.cfg, self.pw = cfg, pw

    async def mbox(self, entry: QueueEntry, outdir: Path, cwd: Path) -> Path:
        return await gitops.b4_am(cwd, entry.msgid, outdir, f"series-{entry.series_id}",
                                  self.cfg.git.b4_am_args, self.cfg.git.linkmask, entry.version)

    async def cover(self, entry: QueueEntry) -> CoverInfo | None:
        s = await self.pw.get_series(entry.series_id)
        c = s.get("cover_letter")
        if not c:
            return None
        msg = parse_message((await self.pw.get_text(c["mbox"])).encode())
        return CoverInfo(slug=gitops.cover_slug(c.get("name", "")),
                         author=gitops.cover_author(str(msg.get("From", ""))),
                         subject=gitops.cover_subject(c.get("name", "")),
                         body=gitops.cover_body(message_body(msg)),
                         msgid=c.get("msgid", ""))


@dataclass
class ApplyPreview:
    entry: QueueEntry
    commits: list[tuple[str, str]]
    earlier: list[QueueEntry]
    push_target: str
    branch: str
    base_is_upstream: bool


class QueueManager:
    def __init__(self, cfg: Config, store: Store, runner: RemoteRunner, source: SeriesSource,
                 on_change: Callable[[], None] | None = None,
                 log: Callable[[str], None] | None = None):
        self.cfg, self.store, self.runner, self.source = cfg, store, runner, source
        self.on_change = on_change or (lambda: None)
        self.log = log or (lambda msg: None)
        self._wake = asyncio.Event()
        self._locks: dict[str, asyncio.Lock] = {}
        self._stop = False

    # -- helpers ---------------------------------------------------------------
    def lock(self, tree: str) -> asyncio.Lock:
        return self._locks.setdefault(tree, asyncio.Lock())

    def repo(self, tree: str) -> Git:
        return Git(self.cfg.trees[tree].repo_path)

    async def worktree(self, tree: str, start: str) -> Worktree:
        return await Worktree.ensure(self.repo(tree), self.cfg.worktrees_dir / tree, start)

    def _changed(self) -> None:
        try:
            self.on_change()
        except Exception:  # noqa: BLE001 - UI callback must not kill the queue
            pass

    def _action(self, sid: int | None, action: str, detail: str, ok: bool = True,
                dry_run: bool = False) -> None:
        self.store.log_action(sid, action, detail, ok, dry_run)
        self.log(f"{action} {sid}: {detail}")

    # -- public API ------------------------------------------------------------
    def add(self, series: Series) -> QueueEntry:
        tree = series.tree or ""
        if tree not in self.cfg.trees:
            raise QueueError(f"no [trees.{tree}] section in the config")
        if not self.cfg.remote_build.configured:
            raise QueueError("remote_build is not configured")
        if self.store.get(series.id):
            raise QueueError("series is already in the queue")
        e = self.store.add(QueueEntry.for_series(series, tree))
        self._action(series.id, "queue-add", f"tree {tree}")
        self.wake()
        self._changed()
        return e

    def retest(self, sid: int) -> None:
        self.store.update(sid, state="queued", position=self.store.next_position(), error="",
                          results_json="", job_id="", step="", note="retest requested")
        self._action(sid, "queue-retest", "")
        self.wake()
        self._changed()

    def drop(self, sid: int) -> None:
        self.store.delete(sid)
        self._action(sid, "queue-drop", "")
        self._changed()

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop = True
        self._wake.set()

    # -- worker loop -----------------------------------------------------------
    async def run(self) -> None:
        await self._resume()
        while not self._stop:
            queued = self.store.list(states=("queued",))
            if not queued:
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=30)
                except asyncio.TimeoutError:
                    pass
                continue
            sid = queued[0].series_id
            try:
                await self.process(sid)
            except Exception as ex:  # noqa: BLE001
                if self.store.get(sid):
                    self.store.update(sid, state="failed", step="", error=f"internal error: {ex}")
                self._action(sid, "queue-error", str(ex), ok=False)
            self._changed()

    async def _resume(self) -> None:
        for e in self.store.list(states=("preparing",)):
            self.store.update(e.series_id, state="queued", step="")
        for e in self.store.list(states=("applying",)):
            self.store.update(e.series_id, state="ready",
                              note="apply was interrupted: check the upstream tree")
        for e in self.store.list(states=("building",)):
            if e.job_id:
                try:
                    await self._wait_job(e.series_id, e.job_id)
                    continue
                except Exception as ex:  # noqa: BLE001
                    self.log(f"resume {e.series_id}: {ex}")
            self.store.update(e.series_id, state="queued", step="", job_id="")
        self._changed()

    # -- stacking --------------------------------------------------------------
    async def restack(self, tree: str, upstream: str) -> str:
        """Make the ready entries of a tree a linear chain on upstream; return its tip."""
        wt = await self.worktree(tree, upstream)
        expected = upstream
        for e in self.store.list(tree=tree, states=("ready",)):
            if e.base_sha == expected and e.head_sha:
                expected = e.head_sha
                continue
            old_ids = await wt.patch_ids(e.base_sha, e.head_sha)
            await wt.reset(expected)
            ok, out = await wt.cherry_pick(e.base_sha, e.head_sha)
            if not ok:
                self.store.update(e.series_id, state="failed",
                                  error="no longer applies after the upstream or queue changed:\n"
                                        + out[-2000:])
                self._action(e.series_id, "queue-restack", "conflict", ok=False)
                continue
            new_head = await wt.head()
            if await wt.patch_ids(expected, new_head) != old_ids:
                self.store.update(e.series_id, state="queued", position=self.store.next_position(),
                                  base_sha="", head_sha="", job_id="",
                                  note="content changed when rebased: retesting")
                self._action(e.series_id, "queue-restack", "content changed, requeued")
                self.wake()
                continue
            self.store.update(e.series_id, base_sha=expected, head_sha=new_head,
                              upstream_sha=upstream,
                              note="rebased onto a new base (same patch-ids, not rebuilt)")
            expected = new_head
        return expected

    async def process(self, sid: int) -> None:
        e = self.store.get(sid)
        if e is None or e.state != "queued":
            return
        tree = self.cfg.trees.get(e.tree)
        if tree is None:
            self.store.update(sid, state="failed", error=f"tree {e.tree} is not configured")
            return
        repo = self.repo(e.tree)
        async with self.lock(e.tree):
            self.store.update(sid, state="preparing", step="fetch", error="")
            self._changed()
            upstream = await gitops.fetch_upstream(repo, tree, self.cfg.git.fetch)
            tip = await self.restack(e.tree, upstream)
            wt = await self.worktree(e.tree, upstream)
            await wt.reset(tip)
            self.store.update(sid, step="download")
            self._changed()
            mbox = Path(e.mbox_path) if e.mbox_path else None
            if mbox is None or not mbox.exists():
                try:
                    mbox = await self.source.mbox(e, self.cfg.mbox_dir, wt.path)
                except Exception as ex:  # noqa: BLE001
                    self.store.update(sid, state="failed", step="",
                                      error=f"cannot download the series: {ex}")
                    self._action(sid, "queue-prepare", "download failed", ok=False)
                    return
            self.store.update(sid, step="apply", mbox_path=str(mbox))
            ok, out = await wt.am(mbox)
            if not ok:
                self.store.update(sid, state="failed", step="", base_sha=tip, upstream_sha=upstream,
                                  error="does not apply on top of the queue:\n" + out[-3000:])
                self._action(sid, "queue-prepare", "does not apply", ok=False)
                return
            head = await wt.head()
            self.store.update(sid, base_sha=tip, head_sha=head, upstream_sha=upstream, step="push")
            self._changed()
        job_id = f"{sid}-{int(time.time())}"
        try:
            await self.runner.push(repo, head, f"{e.tree}/{sid}")
            await self.runner.start(job_id, tip, head)
        except (RemoteError, OSError) as ex:
            self.store.update(sid, state="failed", step="",
                              error=f"build host problem (not the series' fault, retest later): {ex}")
            self._action(sid, "queue-build", f"could not start: {ex}", ok=False)
            return
        self.store.update(sid, state="building", job_id=job_id, step="started")
        self._action(sid, "queue-build", f"job {job_id} started")
        self._changed()
        await self._wait_job(sid, job_id)

    async def _wait_job(self, sid: int, job_id: str) -> None:
        errors = 0
        last_step = None
        while True:
            try:
                st = await self.runner.poll(job_id)
                errors = 0
            except RemoteError as ex:
                errors += 1
                if errors >= 20:
                    self.store.update(sid, state="failed", step="",
                                      error=f"lost contact with the build host: {ex}")
                    return
                await asyncio.sleep(self.cfg.remote_build.poll_seconds)
                continue
            if self.store.get(sid) is None:
                return  # dropped meanwhile; leave the remote job alone
            if st.step != last_step:
                last_step = st.step
                self.store.update(sid, step=st.step)
                self._changed()
            if st.done or st.state == "dead":
                break
            if st.state == "missing":
                self.store.update(sid, state="queued", step="", job_id="",
                                  note="remote job vanished: requeued")
                return
            await asyncio.sleep(self.cfg.remote_build.poll_seconds)
        status = await self.runner.collect(job_id, self.cfg.logs_dir / job_id)
        if st.state == "dead" and not status.get("done"):
            status.setdefault("results", []).append(
                {"name": "job", "rc": 1, "status": "fail", "detail": "job died without a result"})
        ok, summary = summarize(status)
        if self.store.get(sid) is None:
            return
        self.store.update(sid, state="ready" if ok else "failed", step="",
                          results_json=json.dumps(status),
                          error="" if ok else summary, note=summary if ok else "")
        self._action(sid, "queue-result", summary, ok=ok)
        self._changed()

    # -- apply -----------------------------------------------------------------
    async def preview(self, sid: int) -> ApplyPreview:
        e = self.store.get(sid)
        if e is None:
            raise QueueError("not in the queue")
        tree = self.cfg.trees[e.tree]
        repo = self.repo(e.tree)
        commits = await repo.commits(e.base_sha, e.head_sha) if e.base_sha else []
        earlier = [x for x in self.store.list(tree=e.tree) if x.position < e.position]
        try:
            upstream = await gitops.fetch_upstream(repo, tree, do_fetch=False)
        except gitops.GitError:
            upstream = ""
        return ApplyPreview(e, commits, earlier, tree.push_target, tree.branch,
                            e.base_sha == upstream)

    async def apply(self, sid: int, upto: bool = False) -> list[str]:
        e = self.store.get(sid)
        if e is None:
            raise QueueError("not in the queue")
        ids = [sid]
        if upto:
            ids = [x.series_id for x in self.store.list(tree=e.tree, states=("ready",))
                   if x.position <= e.position]
        out = []
        for x in ids:
            out.append(await self._apply_one(x))
        return out

    async def _apply_one(self, sid: int) -> str:
        e = self.store.get(sid)
        if e is None or e.state != "ready":
            raise QueueError(f"series {sid} is not ready")
        tree = self.cfg.trees[e.tree]
        repo = self.repo(e.tree)
        async with self.lock(e.tree):
            self.store.update(sid, state="applying")
            self._changed()
            try:
                msg = await self._apply_locked(e, tree, repo)
            except Exception as ex:
                cur = self.store.get(sid)
                if cur and cur.state == "applying":
                    self.store.update(sid, state="ready", note=f"apply failed: {ex}")
                self._action(sid, "apply", f"failed: {ex}", ok=False, dry_run=self.cfg.dry_run)
                raise
            finally:
                self._changed()
        return msg

    async def _apply_locked(self, e: QueueEntry, tree, repo: Git) -> str:
        sid = e.series_id
        cover = await self.source.cover(e) if self.cfg.git.merge_cover_letter else None
        for attempt in (1, 2):
            upstream = await gitops.fetch_upstream(repo, tree, self.cfg.git.fetch)
            wt = await self.worktree(e.tree, upstream)
            if e.base_sha == upstream:
                series_head, how = e.head_sha, "the tested commits"
            else:
                await wt.reset(upstream)
                ok, out = await wt.cherry_pick(e.base_sha, e.head_sha)
                if not ok:
                    self.store.update(sid, state="failed",
                                      error="does not apply on the current upstream:\n" + out[-2000:])
                    raise QueueError("does not apply on the current upstream")
                series_head, how = await wt.head(), "cherry-picked onto the current upstream"
            final = series_head
            if cover:
                await wt.reset(upstream)
                ok, out = await wt.merge(series_head, gitops.merge_message(
                    cover.slug, cover.author, cover.subject, cover.body, cover.msgid))
                if not ok:
                    raise QueueError(f"merge failed: {out[-500:]}")
                final = await wt.head()
                how += " + merge commit"
            if self.cfg.dry_run:
                msg = (f"dry-run: would push {final[:12]} to {tree.push_target} "
                       f"{tree.branch} ({how})")
                self.store.update(sid, state="ready", note=msg)
                self._action(sid, "apply", msg, dry_run=True)
                return msg
            try:
                await gitops.push(repo, tree.push_target, final, f"refs/heads/{tree.branch}")
            except PushRejected:
                if attempt == 1:
                    continue
                raise
            break
        msg = f"pushed {final[:12]} to {tree.push_target} {tree.branch} ({how})"
        self.store.delete(sid)
        self._action(sid, "apply", msg)
        upstream = await gitops.fetch_upstream(repo, tree, self.cfg.git.fetch)
        await self.restack(e.tree, upstream)
        return msg
