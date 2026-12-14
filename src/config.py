"""Configuration loading (TOML)."""

from __future__ import annotations

import dataclasses
import os
import subprocess
import tomllib
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from . import safety


class ConfigError(Exception):
    pass


def app_home() -> Path | None:
    h = os.environ.get("APPLYEMALL_HOME")
    return Path(h).expanduser() if h else None


def default_config_path() -> Path:
    h = app_home()
    if h:
        return h / "config.toml"
    return Path("~/.applyemall.toml").expanduser()


def _xdg(var: str, default: str, sub: str) -> Path:
    h = app_home()
    if h:
        return h / sub
    return Path(os.environ.get(var, default)).expanduser() / "applyemall"


@dataclass
class SuieCfg:
    url: str = "https://netdev.bots.linux.dev/suie.html"
    refresh_minutes: int = 10
    states: list[str] = field(default_factory=lambda: ["new"])
    delegates: list[str] = field(default_factory=lambda: ["netdev"])
    show_inactive: bool = False


@dataclass
class PatchworkCfg:
    url: str = "https://patchwork.kernel.org"
    project: str = "netdevbpf"
    token: str = ""
    token_cmd: str = ""

    @property
    def api(self) -> str:
        u = self.url.rstrip("/")
        return u if u.endswith("/api") else u + "/api"

    @property
    def web(self) -> str:
        u = self.url.rstrip("/")
        return u[: -len("/api")] if u.endswith("/api") else u

    def get_token(self) -> str:
        if self.token:
            return self.token
        if self.token_cmd:
            r = subprocess.run(self.token_cmd, shell=True, capture_output=True,
                               text=True, timeout=30)
            if r.returncode == 0:
                return r.stdout.strip()
        return ""


@dataclass
class MailCfg:
    from_: str = ""
    sendmail_cmd: str = ""
    add_pw_bot_tag: bool = True
    cc_always: list[str] = field(default_factory=list)
    editor: str = ""
    snip_quotes: bool = False


@dataclass
class GitCfg:
    b4_am_args: list[str] = field(default_factory=lambda: ["-l", "-s"])
    linkmask: str = "https://patch.msgid.link/%s"
    merge_cover_letter: bool = True
    min_age_hours: int = 24
    fetch: bool = True


@dataclass
class TreeCfg:
    name: str = ""
    repo: str = ""
    remote: str = "origin"
    branch: str = "main"
    push: str = ""

    @property
    def repo_path(self) -> Path:
        return Path(self.repo).expanduser()

    @property
    def push_target(self) -> str:
        return self.push or self.remote


@dataclass
class RemoteBuildCfg:
    host: str = ""
    user: str = ""
    port: int = 0
    dir: str = ""
    ssh_opts: list[str] = field(default_factory=list)
    build_cmd: str = ("make -s -j$(nproc) O=../build allmodconfig && "
                      "make -s -j$(nproc) O=../build")
    build_each_patch: bool = False
    warn_diff: bool = True
    warn_fail: bool = True
    checkpatch: str = "./scripts/checkpatch.pl --strict --max-line-length=80 -g"
    checkpatch_fail_on: str = "error"
    pw_check: str = ""
    poll_seconds: int = 15

    @property
    def dest(self) -> str:
        return f"{self.user}${self.host}" if self.user else self.host

    @property
    def configured(self) -> bool:
        return bool(self.host and self.dir)


@dataclass
class Config:
    suie: SuieCfg = field(default_factory=SuieCfg)
    patchwork: PatchworkCfg = field(default_factory=PatchworkCfg)
    mail: MailCfg = field(default_factory=MailCfg)
    git: GitCfg = field(default_factory=GitCfg)
    trees: dict[str, TreeCfg] = field(default_factory=dict)
    remote_build: RemoteBuildCfg = field(default_factory=RemoteBuildCfg)
    dry_run: bool = True
    path: Path | None = None
    state_dir: Path = field(default_factory=lambda: _xdg("XDG_STATE_HOME", "~/.local/state", "state"))
    cache_dir: Path = field(default_factory=lambda: _xdg("XDG_CACHE_HOME", "~/.cache", "cache"))
    warnings: list[str] = field(default_factory=list)

    @property
    def db_path(self) -> Path:
        return self.state_dir / "applyemall.db"

    @property
    def logs_dir(self) -> Path:
        return self.state_dir / "logs"

    @property
    def drafts_dir(self) -> Path:
        return self.state_dir / "drafts"

    @property
    def worktrees_dir(self) -> Path:
        return self.cache_dir / "worktrees"

    @property
    def mbox_dir(self) -> Path:
        return self.cache_dir / "mbox"


_TYPES = {"str": str, "int": int, "bool": bool, "list[str]": list}


def _fill(obj, data: dict, section: str, rename: dict[str, str] | None = None):
    rename = rename or {}
    fields = {f.name: f for f in dataclasses.fields(obj)}
    for key, value in data.items():
        name = rename.get(key, key)
        f = fields.get(name)
        if f is None:
            raise ConfigError(f"unknown key '{section}.{key}'")
        want = _TYPES.get(str(f.type))
        if want is bool and not isinstance(value, bool):
            raise ConfigError(f"'{section}.{key}' must be true/false")
        if want is int and (isinstance(value, bool) or not isinstance(value, int)):
            raise ConfigError(f"'{section}.{key}' must be an integer")
        if want is str and not isinstance(value, str):
            raise ConfigError(f"'{section}.{key}' must be a string")
        if want is list and not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
            raise ConfigError(f"'{section}.{key}' must be a list of strings")
        setattr(obj, name, value)
    return obj


def parse(data: dict, path: Path | None = None) -> Config:
    cfg = Config(path=path)
    known = {"general", "suie", "patchwork", "mail", "git", "trees", "remote_build"}
    for key in data:
        if key not in known:
            raise ConfigError(f"unknown section '[{key}]'")
    general = data.get("general", {})
    for key, value in general.items():
        if key != "dry_run" or not isinstance(value, bool):
            raise ConfigError(f"bad key 'general.{key}'")
        cfg.dry_run = value
    _fill(cfg.suie, data.get("suie", {}), "suie")
    _fill(cfg.patchwork, data.get("patchwork", {}), "patchwork")
    _fill(cfg.mail, data.get("mail", {}), "mail", {"from": "from_"})
    _fill(cfg.git, data.get("git", {}), "git")
    _fill(cfg.remote_build, data.get("remote_build", {}), "remote_build")
    for name, tdata in data.get("trees", {}).items():
        if not isinstance(tdata, dict):
            raise ConfigError(f"[trees.{name}] must be a table")
        tree = _fill(TreeCfg(name=name), tdata, f"trees.{name}")
        if not tree.repo:
            raise ConfigError(f"trees.{name}.repo is required")
        if not tree.repo_path.is_dir():
            cfg.warnings.append(f"trees.{name}.repo {tree.repo} does not exist")
        cfg.trees[name] = tree
    if cfg.remote_build.checkpatch_fail_on not in ("error", "warning"):
        raise ConfigError("remote_build.checkpatch_fail_on must be 'error' or 'warning'")
    if not cfg.remote_build.configured:
        cfg.warnings.append("remote_build.host/dir not set: the apply queue is disabled")
    if not cfg.mail.from_:
        cfg.warnings.append("mail.from not set: Changes Requested replies are disabled")
    if safety.guard_active():
        cfg.dry_run = True
    return cfg


def load(path: Path | None = None, dry_run: bool | None = None) -> Config:
    path = Path(path).expanduser() if path else default_config_path()
    if not path.exists():
        raise ConfigError(f"no config file at {path}; create one with --init-config {path}")
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from e
    cfg = parse(data, path)
    if dry_run:
        cfg.dry_run = True
    return cfg


def example_text() -> str:
    return resources.files("applyemall").joinpath("example_config.toml").read_text()


def init_config(path: Path) -> Path:
    path = Path(path).expanduser()
    if path.exists():
        raise ConfigError(f"{path} already exists, not overwriting")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(example_text())
    return path
