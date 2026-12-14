"""Test setup: every test runs with the external-write guard on.

All files go under pytest's basetemp, which is also the only place where
git pushes / build jobs are allowed (APPLYEMALL_ALLOWED_ROOTS).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _guard(monkeypatch, tmp_path_factory, tmp_path):
    base = tmp_path_factory.getbasetemp()
    monkeypatch.setenv("APPLYEMALL_NO_EXTERNAL_WRITES", "1")
    monkeypatch.setenv("APPLYEMALL_ALLOWED_ROOTS", str(base))
    monkeypatch.setenv("APPLYEMALL_HOME", str(tmp_path / "home"))
    for var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(var, raising=False)
    # isolate git from the user's config (identity, hooks, sendemail...)
    gitcfg = tmp_path / "gitconfig"
    gitcfg.write_text("[user]\n\tname = Test User\n\temail = test@example.org\n"
                      "[init]\n\tdefaultBranch = main\n[advice]\n\tdetachedHead = false\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitcfg))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    yield


def git(cwd: Path, *args: str, input: str | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True, input=input).stdout


def ssh_localhost_ok() -> bool:
    try:
        return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                               "localhost", "true"], capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@pytest.fixture
def fixture_html() -> str:
    return (FIXTURES / "suie_small.html").read_text()
