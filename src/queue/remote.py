"""Run build + check jobs on the build host over ssh."""

from __future__ import annotations

import asyncio
import io
import json
import os
import shlex
import tarfile
import tempfile
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from .. import safety
from ..config import RemoteBuildCfg
from ..gitops import Git, GitError


class RemoteError(Exception):
    pass


@dataclass
class JobStatus:
    step: str
    state: str        # done | alive | dead | missing

    @property
    def done(self) -> bool:
        return self.state == "done"


def job_script() -> str:
    return resources.files("applyemall.queue").joinpath("remote_job.sh").read_text()


def summarize(status: dict) -> tuple[bool, str]:
    results = status.get("results") or []
    failed = [r for r in results if r.get("status") == "fail"]
    ok = not failed and any(r.get("name") == "build" for r in results)
    parts = []
    for r in results:
        d = f" ({r['detail']})" if r.get("detail") else ""
        parts.append(f"{r.get('name')}: {r.get('status')}{d}")
    return ok, "; ".join(parts) or "no results"


class RemoteRunner:
    def __init__(self, cfg: RemoteBuildCfg, control_dir: Path):
        self.cfg = cfg
        control_dir = Path(control_dir)
        # unix socket paths are limited to ~108 bytes, and ssh appends a
        # 40 char hash plus a temporary 17 char suffix
        if len(str(control_dir)) > 45:
            control_dir = Path(tempfile.gettempdir()) / f"aea{os.getuid()}"
        self.control_dir = control_dir

    # -- helpers ---------------------------------------------------------------
    def _ssh_opts(self) -> list[str]:
        opts = ["-o", "BatchMode=yes", "-o", f"ControlPath={self.control_dir}/cm-%C",
                "-o", "ControlMaster=auto", "-o", "ControlPersist=600"]
        if self.cfg.port:
            opts += ["-p", str(self.cfg.port)]
        return opts + list(self.cfg.ssh_opts)

    @property
    def rdir(self) -> str:
        d = self.cfg.dir
        if d.startswith("~/"):
            return '"$HOME"/' + shlex.quote(d[2:])
        return shlex.quote(d)

    def git_url(self) -> str:
        d = self.cfg.dir
        if self.cfg.port:
            path = d if d.startswith("/") else "/" + d
            return f"ssh://{self.cfg.dest}:{self.cfg.port}{path}"
        return f"{self.cfg.dest}:{d}"

    def _check(self) -> None:
        if not self.cfg.configured:
            raise RemoteError("remote_build.host / dir not configured")
        safety.check_remote_host(self.cfg.host, self.cfg.dir)

    async def ssh(self, cmd: str, input: bytes | None = None, check: bool = True,
                  timeout: float = 300) -> tuple[int, bytes]:
        self._check()
        self.control_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        argv = ["ssh", *self._ssh_opts(), self.cfg.dest, cmd]
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.PIPE if input is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(input), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise RemoteError(f"ssh {self.cfg.dest}: timed out")
        if check and proc.returncode != 0:
            raise RemoteError(f"ssh {self.cfg.dest} '{cmd[:80]}' failed ({proc.returncode}): "
                              f"{(err or out).decode('utf-8', 'replace')[-500:]}")
        return proc.returncode, out

    def _job(self, job_id: str) -> str:
        return f".applyemall/jobs/{shlex.quote(job_id)}"

    # -- API ---------------------------------------------------------------------
    async def verify(self) -> None:
        rc, out = await self.ssh(f"cd {self.rdir} && git rev-parse --is-inside-work-tree",
                                 check=False)
        if rc != 0 or out.strip() != b"true":
            raise RemoteError(f"{self.cfg.dest}:{self.cfg.dir} is not a git checkout")

    async def push(self, repo: Git, sha: str, name: str) -> None:
        self._check()
        url = self.git_url()
        safety.check_git_target(url)
        ssh_cmd = "ssh " + " ".join(shlex.quote(o) for o in self._ssh_opts())
        self.control_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            await repo("push", "-q", "-f", "--no-verify", url,
                       f"{sha}:refs/heads/applyemall/{name}",
                       env={"GIT_SSH_COMMAND": ssh_cmd}, timeout=3600)
        except GitError as e:
            raise RemoteError(f"push to build host failed: {e}") from e

    async def start(self, job_id: str, base: str, head: str) -> None:
        job = self._job(job_id)
        settings = {
            "BASE": base, "HEAD": head, "BUILD_CMD": self.cfg.build_cmd,
            "BUILD_EACH": "1" if self.cfg.build_each_patch else "0",
            "WARN_DIFF": "1" if self.cfg.warn_diff else "0",
            "WARN_FAIL": "1" if self.cfg.warn_fail else "0",
            "CHECKPATCH": self.cfg.checkpatch,
            "CHECKPATCH_FAIL_ON": self.cfg.checkpatch_fail_on,
        }
        env_sh = "".join(f"{k}={shlex.quote(v)}\n" for k, v in settings.items())
        await self.ssh(f"cd {self.rdir} && mkdir -p {job} && cat > {job}/run.sh",
                       input=job_script().encode())
        await self.ssh(f"cd {self.rdir} && cat > {job}/env.sh", input=env_sh.encode())
        pw_check = Path(self.cfg.pw_check).expanduser() if self.cfg.pw_check else None
        if pw_check and pw_check.is_file():
            await self.ssh(f"cd {self.rdir} && cat > {job}/pw-check", input=pw_check.read_bytes())
        await self.ssh(f"cd {self.rdir} && (setsid nohup bash {job}/run.sh {job} "
                       f"</dev/null >{job}/log 2>&1 &)")
        for _ in range(20):
            rc, _ = await self.ssh(f"cd {self.rdir} && test -f {job}/pid", check=False)
            if rc == 0:
                return
            await asyncio.sleep(0.5)
        raise RemoteError("remote job did not start (no pid file)")

    async def poll(self, job_id: str) -> JobStatus:
        job = self._job(job_id)
        cmd = (f"cd {self.rdir} && J={job}; cat $J/progress 2>/dev/null; echo; "
               "if [ -f $J/status.json ]; then echo done; "
               "elif [ -f $J/pid ] && kill -0 $(cat $J/pid) 2>/dev/null; then echo alive; "
               "elif [ -d $J ]; then echo dead; else echo missing; fi")
        _, out = await self.ssh(cmd)
        lines = out.decode("utf-8", "replace").strip().split("\n")
        state = lines[-1].strip() if lines else "missing"
        step = lines[0].strip() if len(lines) > 1 else ""
        return JobStatus(step=step, state=state)

    async def collect(self, job_id: str, dest: Path) -> dict:
        job = self._job(job_id)
        _, data = await self.ssh(f"cd {self.rdir}/{job} && tar cf - --ignore-failed-read "
                                 "$(ls *.log status.json 2>/dev/null)", check=False)
        dest.mkdir(parents=True, exist_ok=True)
        if data:
            with tarfile.open(fileobj=io.BytesIO(data)) as tf:
                tf.extractall(dest, filter="data")
        status_file = dest / "status.json"
        if not status_file.exists():
            return {"done": False, "results": [
                {"name": "job", "rc": 1, "status": "fail", "detail": "no status.json"}]}
        return json.loads(status_file.read_text())
