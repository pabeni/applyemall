import httpx
import pytest

from applyemall import gitops, safety
from applyemall.config import PatchworkCfg
from applyemall.sources.http import RequestLog, make_client
from applyemall.sources.patchwork import Patchwork

from .conftest import git


def test_http_guard():
    safety.check_http("GET", "https://x")
    with pytest.raises(safety.ExternalWriteBlocked):
        safety.check_http("PATCH", "https://patchwork.kernel.org/api/patches/1/")


def test_git_target_guard(tmp_path_factory, tmp_path):
    inside = tmp_path / "repo.git"
    safety.check_git_target(str(inside))
    safety.check_git_target(f"localhost:{inside}")
    safety.check_git_target(f"ssh://localhost{inside}")
    for bad in ("ssh+git://gitolite.kernel.org/pub/scm/linux/kernel/git/netdev/net.git",
                "git@github.com:x/y.git", "/home", f"buildbox:{inside}"):
        with pytest.raises(safety.ExternalWriteBlocked):
            safety.check_git_target(bad)
    with pytest.raises(safety.ExternalWriteBlocked):
        safety.check_remote_host("buildbox", str(inside))


def _pw_transport(seen):
    def handler(request: httpx.Request):
        seen.append(request.method)
        if request.url.path == "/api/series/7/":
            return httpx.Response(200, json={"patches": [{"id": 1}, {"id": 2}]})
        return httpx.Response(200, json={})
    return httpx.MockTransport(handler)


async def test_patchwork_dry_run_and_guard():
    seen = []
    log = RequestLog()
    client = make_client(log, _pw_transport(seen))
    pw = Patchwork(PatchworkCfg(token="t"), client, dry_run=True)
    res = await pw.set_series_state(7, "changes-requested")
    assert all(r.ok and r.message.startswith("dry-run") for r in res)
    assert seen == ["GET"]
    pw.dry_run = False
    res = await pw.set_series_state(7, "changes-requested")
    assert [r.ok for r in res] == [False, False]
    assert "blocked PATCH" in res[0].message
    assert "PATCH" not in seen
    assert log.non_get() == []
    await client.aclose()


async def test_push_guard(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "commit", "-q", "--allow-empty", "-m", "x")
    git(repo, "remote", "add", "korg", "ssh+git://gitolite.kernel.org/pub/scm/x.git")
    with pytest.raises(safety.ExternalWriteBlocked):
        await gitops.push(gitops.Git(repo), "korg", "HEAD", "refs/heads/main")
    bare = tmp_path / "up.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    await gitops.push(gitops.Git(repo), str(bare), "HEAD", "refs/heads/main")
    assert git(bare, "rev-parse", "main").strip() == git(repo, "rev-parse", "HEAD").strip()
