"""End-to-end apply queue over real 'ssh localhost', with stub build/checkpatch.

Everything lives under pytest's basetemp: the "upstream" bare repo, the
maintainer clone, and the build-host checkout.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from applyemall.config import Config, RemoteBuildCfg, TreeCfg
from applyemall.models import Series
from applyemall.queue.manager import CoverInfo, QueueManager
from applyemall.queue.remote import RemoteRunner
from applyemall.queue.store import Store

from .conftest import git, ssh_localhost_ok

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not ssh_localhost_ok(), reason="needs ssh localhost")]

PW_CHECK = Path("~/devel/pw/pw-check").expanduser()
CHECKPATCH_STUB = """#!/bin/bash
if git show "$1" | grep -q STYLEERR; then
    echo "ERROR: style problem"
    echo "total: 1 errors, 0 warnings, 0 checks, 3 lines checked"
    exit 1
fi
echo "total: 0 errors, 0 warnings, 0 checks, 3 lines checked"
"""
BUILD = "grep -h WARNME *.c | sed 's/^/x.c:1: warning: /'; ! grep -q BROKEN *.c"


class FakeSource:
    def __init__(self):
        self.mboxes: dict[int, Path] = {}
        self.covers: dict[int, CoverInfo] = {}

    async def mbox(self, entry, outdir, cwd):
        return self.mboxes[entry.series_id]

    async def cover(self, entry):
        return self.covers.get(entry.series_id)


def series(sid: int, title: str) -> Series:
    return Series.from_json({"id": sid, "title": title, "tree_designation": "net",
                             "msgid": f"{sid}@example.org", "version": 1, "patches": []})


class Env:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        seed = tmp / "seed"
        seed.mkdir()
        git(seed, "init", "-q")
        for f in ("a.c", "b.c", "c.c"):
            (seed / f).write_text(f"int {f[0]};\n")
        git(seed, "add", ".")
        git(seed, "commit", "-q", "-s", "-m", "initial")
        self.seed = seed
        self.up = tmp / "up.git"
        git(tmp, "clone", "-q", "--bare", str(seed), str(self.up))
        self.local = tmp / "local"
        git(tmp, "clone", "-q", str(self.up), str(self.local))
        self.build = tmp / "build"
        git(tmp, "clone", "-q", str(self.up), str(self.build))
        stub = tmp / "checkpatch.sh"
        stub.write_text(CHECKPATCH_STUB)
        self.cfg = Config(dry_run=True)
        self.cfg.trees["net"] = TreeCfg(name="net", repo=str(self.local), remote="origin",
                                        branch="main")
        self.cfg.remote_build = RemoteBuildCfg(
            host="localhost", dir=str(self.build), build_cmd=BUILD, warn_diff=True,
            warn_fail=True, checkpatch=f"bash {stub}",
            pw_check=str(PW_CHECK) if PW_CHECK.exists() else "", poll_seconds=1)
        self.source = FakeSource()
        self.store = Store(self.cfg.db_path)
        self.runner = RemoteRunner(self.cfg.remote_build, self.cfg.state_dir / "ssh")

    def manager(self) -> QueueManager:
        return QueueManager(self.cfg, self.store, self.runner, self.source)

    def make_series(self, sid: int, edits: list[tuple[str, str, str]], signoff: bool = True,
                    cover: CoverInfo | None = None) -> Series:
        git(self.seed, "checkout", "-q", "-B", f"s{sid}", "main")
        for f, content, subj in edits:
            (self.seed / f).write_text(content)
            git(self.seed, "add", f)
            git(self.seed, "commit", "-q", *(["-s"] if signoff else []), "-m", subj)
        mbox = self.tmp / f"s{sid}.mbx"
        mbox.write_text(git(self.seed, "format-patch", "--stdout", f"main..s{sid}"))
        git(self.seed, "checkout", "-q", "main")
        self.source.mboxes[sid] = mbox
        if cover:
            self.source.covers[sid] = cover
        return series(sid, edits[0][2])

    def upstream_log(self) -> str:
        return git(self.up, "log", "--format=%s", "main")


async def run_until_idle(qm: QueueManager, timeout: float = 180) -> None:
    task = asyncio.create_task(qm.run())
    deadline = time.monotonic() + timeout
    try:
        while True:
            await asyncio.sleep(0.5)
            if task.done():
                task.result()
            if not qm.store.list(states=("queued", "preparing", "building")):
                return
            if time.monotonic() > deadline:
                raise TimeoutError([(e.series_id, e.state, e.step) for e in qm.store.list()])
    finally:
        qm.stop()
        await asyncio.wait_for(task, 10)


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


async def test_queue_build_check_apply(env: Env):
    cover = CoverInfo(slug="net-do-a-and-b", author="Test User", subject="net: do A and B",
                      body="This series does A and B.", msgid="<cover100@example.org>")
    sa = env.make_series(100, [("a.c", "int a2;\n", "a: change"), ("b.c", "int b2;\n", "b: change")],
                         cover=cover)
    sb = env.make_series(101, [("c.c", "int c2;\n", "c: change")])
    sc = env.make_series(102, [("a.c", "int a3;\n", "a: conflicting change")])
    sd = env.make_series(103, [("d.c", "BROKEN\n", "d: breaks the build")])
    se = env.make_series(104, [("e.c", "WARNME\n", "e: adds a warning")])
    sf = env.make_series(105, [("f.c", "STYLEERR\n", "f: bad style")])
    sg = env.make_series(106, [("g.c", "int g;\n", "g: no signoff")], signoff=False)
    qm = env.manager()
    for s in (sa, sb, sc, sd, se, sf, sg):
        qm.add(s)
    await run_until_idle(qm)

    st = {e.series_id: e for e in env.store.list()}
    assert st[100].state == "ready", st[100].error
    assert st[101].state == "ready", st[101].error
    assert st[101].base_sha == st[100].head_sha          # stacked on A
    assert st[102].state == "failed" and "does not apply" in st[102].error
    assert st[103].state == "failed" and "build: fail" in st[103].error
    assert st[104].state == "failed" and "warnings: fail (warnings/errors 0 -> 1)" in st[104].error
    assert st[105].state == "failed" and "checkpatch: fail" in st[105].error
    if PW_CHECK.exists():
        assert st[106].state == "failed" and "verify_signedoff: fail" in st[106].error
        assert "verify_fixes: pass" in st[100].note
    logs = env.cfg.logs_dir / st[100].job_id
    assert (logs / "build.log").exists() and (logs / "status.json").exists()

    # dry-run apply: nothing pushed
    before = env.upstream_log()
    msgs = await qm.apply(101)
    assert msgs[0].startswith("dry-run: would push")
    assert env.upstream_log() == before
    assert env.store.get(101).state == "ready"

    # real apply (to the local "upstream" bare repo), out of order: B first
    env.cfg.dry_run = False
    msgs = await qm.apply(101)
    assert "cherry-picked onto the current upstream" in msgs[0]
    assert env.upstream_log().split("\n")[0] == "c: change"
    assert env.store.get(101) is None
    a = env.store.get(100)
    assert a.state == "ready" and "rebased" in a.note
    upstream = git(env.up, "rev-parse", "main").strip()
    assert a.base_sha == upstream

    # A has a cover letter: applied as the tested commits plus a merge commit
    msgs = await qm.apply(100)
    assert "the tested commits + merge commit" in msgs[0]
    body = git(env.up, "log", "-1", "--format=%B", "main")
    assert body.startswith("Merge branch 'net-do-a-and-b'\n\nTest User says:\n\n====================\n"
                           "net: do A and B\n\nThis series does A and B.\n====================\n")
    assert "Link: https://patch.msgid.link/cover100@example.org" in body
    assert git(env.up, "log", "-1", "--format=%P", "main").split()[1] == a.head_sha
    assert env.store.list(states=("ready",)) == []


async def test_resume_after_restart(env: Env):
    env.cfg.remote_build.build_cmd = "sleep 4; true"
    env.cfg.remote_build.warn_diff = False
    sh = env.make_series(200, [("h.c", "int h;\n", "h: slow build")])
    qm1 = env.manager()
    qm1.add(sh)
    task = asyncio.create_task(qm1.run())
    for _ in range(100):
        await asyncio.sleep(0.2)
        if env.store.get(200).state == "building":
            break
    assert env.store.get(200).state == "building"
    task.cancel()  # the TUI goes away; the remote job keeps running
    with pytest.raises(asyncio.CancelledError):
        await task
    qm2 = env.manager()
    await run_until_idle(qm2)
    e = env.store.get(200)
    assert e.state == "ready", e.error


@pytest.mark.slow
async def test_real_kernel_build(tmp_path):
    """C4: a --shared clone of ~/devel/net built over ssh localhost."""
    src = Path("~/devel/net").expanduser()
    if not (src / ".git").exists():
        pytest.skip("no ~/devel/net")
    env = Env(tmp_path)
    build = tmp_path / "linux"
    git(tmp_path, "clone", "-q", "--shared", "--no-checkout", str(src), str(build))
    head = git(build, "rev-parse", "HEAD").strip()
    git(build, "checkout", "-q", "--detach", head)
    cfg = env.cfg.remote_build
    cfg.dir = str(build)
    cfg.build_cmd = "make -s O=../kbuild defconfig && make -s -j16 O=../kbuild net/core/"
    cfg.warn_diff = False
    cfg.checkpatch = "./scripts/checkpatch.pl --strict --max-line-length=80 -g"
    runner = RemoteRunner(cfg, env.cfg.state_dir / "ssh")
    await runner.verify()
    base = git(build, "rev-parse", "HEAD~1").strip()
    job = f"smoke-{int(time.time())}"
    await runner.start(job, base, head)
    steps = set()
    while True:
        st = await runner.poll(job)
        steps.add(st.step)
        if st.done or st.state in ("dead", "missing"):
            break
        await asyncio.sleep(5)
    status = await runner.collect(job, tmp_path / "logs")
    names = {r["name"]: r["status"] for r in status["results"]}
    assert names["build"] == "pass", (tmp_path / "logs" / "build.log").read_text()[-3000:]
    assert "checkpatch" in names and "verify_signedoff" in names
    assert "build" in steps
