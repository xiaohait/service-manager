"""配置与校验模块单测（DESIGN.md §9.1）。运行：python3 -m pytest"""
from __future__ import annotations

import json
import stat

import pytest

from service_manager.core.config import (
    AppConfig,
    ConfigStore,
    ConfigVersionTooNew,
)
from service_manager.core.units import is_allowed_fragment_path, is_valid_unit_name


@pytest.fixture
def store(tmp_path):
    return ConfigStore(path=tmp_path / "config.json")


class TestUnitName:
    @pytest.mark.parametrize(
        "name",
        ["dsh-web.service", "cron.service", "user@1000.service", "a:b.service", "x_y.service"],
    )
    def test_valid(self, name):
        assert is_valid_unit_name(name)

    @pytest.mark.parametrize(
        "name",
        [
            "",
            "foo",
            "foo.timer",
            "../etc/passwd.service",
            "a b.service",
            "a\tb.service",
            "a\x00b.service",
            "x" * 300 + ".service",
            "a..b.service",
        ],
    )
    def test_invalid(self, name):
        assert not is_valid_unit_name(name)


class TestFragmentPath:
    def test_system_dirs(self):
        assert is_allowed_fragment_path("/etc/systemd/system/foo.service")
        assert is_allowed_fragment_path("/usr/lib/systemd/system/foo.service")

    def test_user_dir(self, tmp_path):
        p = tmp_path / ".config" / "systemd" / "user" / "foo.service"
        assert is_allowed_fragment_path(str(p), home=tmp_path)

    def test_reject(self, tmp_path):
        assert not is_allowed_fragment_path("/tmp/evil.service", home=tmp_path)
        assert not is_allowed_fragment_path("/etc/systemd/system/../etc/shadow.service")
        assert not is_allowed_fragment_path("relative/path.service")
        assert not is_allowed_fragment_path("")


class TestStore:
    def test_default_when_missing(self, store):
        cfg = store.load()
        assert cfg.version == 1 and cfg.theme == "auto" and cfg.panel == []

    def test_roundtrip(self, store):
        cfg = AppConfig()
        cfg.theme = "dark"
        cfg.add_to_panel("user", "dsh-web.service", alias="DSH 网页服务")
        store.save(cfg)
        loaded = store.load()
        assert loaded.theme == "dark"
        assert len(loaded.panel) == 1
        e = loaded.panel[0]
        assert (e.unit, e.scope, e.alias) == ("dsh-web.service", "user", "DSH 网页服务")
        assert e.added_at  # 带时间戳

    def test_file_permissions(self, store):
        store.save(AppConfig())
        assert stat.S_IMODE(store.path.stat().st_mode) == 0o600

    def test_no_tmp_left(self, store):
        store.save(AppConfig())
        assert not store.path.with_name("config.json.tmp").exists()

    def test_dedupe(self):
        cfg = AppConfig()
        assert cfg.add_to_panel("user", "dsh-web.service") is True
        assert cfg.add_to_panel("user", "dsh-web.service") is False
        assert len(cfg.panel) == 1

    def test_invalid_inputs(self):
        cfg = AppConfig()
        with pytest.raises(ValueError):
            cfg.add_to_panel("user", "bad name")
        with pytest.raises(ValueError):
            cfg.add_to_panel("root", "cron.service")

    def test_alias_update_and_clear(self):
        cfg = AppConfig()
        cfg.add_to_panel("user", "dsh-web.service")
        assert cfg.set_alias("user", "dsh-web.service", "  DSH 网页  ") is True
        assert cfg.panel[0].alias == "DSH 网页"
        assert cfg.set_alias("user", "dsh-web.service", "   ") is True
        assert cfg.panel[0].alias is None

    def test_remove(self):
        cfg = AppConfig()
        cfg.add_to_panel("system", "cron.service")
        assert cfg.remove_from_panel("system", "cron.service") is True
        assert cfg.remove_from_panel("system", "cron.service") is False

    def test_corrupt_file_quarantined(self, store):
        store.path.write_text("{not json", encoding="utf-8")
        cfg = store.load()  # 回落默认，不抛
        assert cfg.panel == []
        assert len(list(store.path.parent.glob("config.corrupt-*"))) == 1

    def test_version_too_new(self, store):
        store.path.write_text(json.dumps({"version": 999}), encoding="utf-8")
        with pytest.raises(ConfigVersionTooNew):
            store.load()

    def test_unknown_theme_falls_back(self, store):
        store.path.write_text(json.dumps({"version": 1, "theme": "solarized"}), encoding="utf-8")
        assert store.load().theme == "auto"

    def test_panel_dedupe_and_filter_on_load(self, store):
        raw = {
            "version": 1,
            "panel": [
                {"unit": "dsh-web.service", "scope": "user"},
                {"unit": "dsh-web.service", "scope": "user"},  # 重复
                {"unit": "bad unit", "scope": "user"},          # 非法名
                {"unit": "cron.service", "scope": "system"},
            ],
        }
        store.path.write_text(json.dumps(raw), encoding="utf-8")
        cfg = store.load()
        assert len(cfg.panel) == 2
