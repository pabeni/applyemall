import tomllib
from pathlib import Path

import pytest

from applyemall import config


def test_example_parses():
    cfg = config.parse(tomllib.loads(config.example_text()))
    assert cfg.dry_run is True
    assert set(cfg.trees) == {"net", "net-next"}
    assert all(t.remote == "origin_gitolite" and t.push_target == "origin_gitolite"
               for t in cfg.trees.values())
    assert cfg.patchwork.api == "https://patchwork.kernel.org/api"


def test_unknown_key():
    with pytest.raises(config.ConfigError):
        config.parse({"suie": {"nope": 1}})
    with pytest.raises(config.ConfigError):
        config.parse({"bogus": {}})
    with pytest.raises(config.ConfigError):
        config.parse({"suie": {"refresh_minutes": "10"}})


def test_guard_forces_dry_run():
    cfg = config.parse({"general": {"dry_run": False}})
    assert cfg.dry_run is True  # APPLYEMALL_NO_EXTERNAL_WRITES is set by conftest


def test_api_url_variants():
    assert config.PatchworkCfg(url="https://patchwork.kernel.org/api").api == \
        "https://patchwork.kernel.org/api"
    assert config.PatchworkCfg(url="https://patchwork.kernel.org/api/").web == \
        "https://patchwork.kernel.org"


def test_init_config(tmp_path):
    p = config.init_config(tmp_path / "c.toml")
    assert p.read_text() == config.example_text()
    with pytest.raises(config.ConfigError):
        config.init_config(p)
    cfg = config.load(p)
    assert cfg.path == p


def test_default_config_path(monkeypatch):
    monkeypatch.delenv("APPLYEMALL_HOME")
    assert config.default_config_path() == Path("~/.applyemall.toml").expanduser()


def test_home_redirect(tmp_path):
    assert config.default_config_path() == tmp_path / "home" / "config.toml"
    cfg = config.Config()
    assert str(cfg.state_dir).startswith(str(tmp_path / "home"))
    assert str(cfg.cache_dir).startswith(str(tmp_path / "home"))
