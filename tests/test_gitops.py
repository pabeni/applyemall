from pathlib import Path

from applyemall import gitops

from .conftest import git


def make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "a.c").write_text("int a;\n" * 5)
    (repo / "b.c").write_text("int b;\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-s", "-m", "initial")
    return repo


def make_mbox(repo: Path, out: Path, edits: list[tuple[str, str, str]], base: str = "main") -> Path:
    """edits: (file, new content, subject) -> one commit each, format-patch'ed."""
    git(repo, "checkout", "-q", "-B", "tmp-series", base)
    for f, content, subj in edits:
        (repo / f).write_text(content)
        git(repo, "add", f)
        git(repo, "commit", "-q", "-s", "-m", subj)
    out.write_text(git(repo, "format-patch", "--stdout", f"{base}..tmp-series"))
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "-q", "-D", "tmp-series")
    return out


async def test_worktree_am_conflict_cherry_pick_merge(tmp_path):
    repo = make_repo(tmp_path)
    base = git(repo, "rev-parse", "HEAD").strip()
    m1 = make_mbox(repo, tmp_path / "s1.mbx", [("a.c", "int a2;\n" * 5, "a: change"),
                                               ("b.c", "int b2;\n", "b: change")])
    m2 = make_mbox(repo, tmp_path / "s2.mbx", [("a.c", "int a3;\n" * 5, "a: conflicting")])
    wt = await gitops.Worktree.ensure(gitops.Git(repo), tmp_path / "wt", base)
    wt2 = await gitops.Worktree.ensure(gitops.Git(repo), tmp_path / "wt", base)
    assert wt2.path == wt.path
    ok, _ = await wt.am(m1)
    assert ok
    head = await wt.head()
    assert [s for _, s in await wt.commits(base, head)] == ["a: change", "b: change"]
    ids = await wt.patch_ids(base, head)
    assert len(ids) == 2 and all(ids)
    ok, out = await wt.am(m2)
    assert not ok
    assert await wt.head() == head  # am aborted cleanly
    # cherry-pick the series again onto base: same patch-ids
    await wt.reset(base)
    ok, _ = await wt.cherry_pick(base, head)
    assert ok
    assert await wt.patch_ids(base, await wt.head()) == ids
    # merge commit with the pw-apply message
    await wt.reset(base)
    msg = gitops.merge_message("net-make-things-faster", "Alice Author",
                               "net: make things faster", "Body line.", "<cover@example.com>")
    ok, out = await wt.merge(head, msg)
    assert ok, out
    log = git(wt.path, "log", "-1", "--format=%B")
    assert log.startswith("Merge branch 'net-make-things-faster'\n\nAlice Author says:\n\n====")
    assert "Link: https://patch.msgid.link/cover@example.com" in log
    assert "Signed-off-by: Test User <test@example.org>" in log
    parents = git(wt.path, "log", "-1", "--format=%P").split()
    assert parents == [base, head]


def test_cover_helpers():
    name = "[PATCH net-next v2 0/3] net: Make Things/Faster (again)"
    assert gitops.cover_slug(name) == "net-make-things-faster-again"
    assert gitops.cover_subject(name) == "net: Make Things/Faster (again)"
    body = "Intro.\n\nMore.\n\nAlice Author (2):\n  x\n\n 1 file changed\n-- \n2.4\n"
    assert gitops.cover_body(body) == "Intro.\n\nMore."
    assert gitops.cover_author('"Author, Alice" <a@example.com>') == "Author, Alice"


async def test_fetch_upstream(tmp_path):
    repo = make_repo(tmp_path)
    up = tmp_path / "up.git"
    git(tmp_path, "clone", "-q", "--bare", str(repo), str(up))
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(up), str(clone))
    from applyemall.config import TreeCfg
    tree = TreeCfg(name="net", repo=str(clone), remote="origin", branch="main")
    sha = await gitops.fetch_upstream(gitops.Git(clone), tree)
    assert sha == git(up, "rev-parse", "main").strip()
    assert git(clone, "rev-parse", "refs/applyemall/upstream/net").strip() == sha
    assert await gitops.fetch_upstream(gitops.Git(clone), tree, do_fetch=False) == sha
