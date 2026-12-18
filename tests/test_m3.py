"""M3 测试：配置导入导出解析、主题切换、托盘接线、关窗行为（DESIGN.md §8 M3）。"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw

from service_manager import app as app_mod
from service_manager.app import ServiceManagerApp
from service_manager.core.config import (
    AppConfig,
    ConfigStore,
    ConfigVersionTooNew,
    PanelEntry,
    cfg_to_dict,
    parse_config_text,
)
from service_manager.core.monitor import Monitor
from service_manager.core.scanner import Scanner, ServiceInfo
from service_manager.main_window import MainWindow


@pytest.fixture
def fake_style_manager(monkeypatch):
    """替身 StyleManager：记录 set_color_scheme 调用（无显示环境安全）。"""
    calls = []

    class FakeSM:
        @staticmethod
        def get_default():
            class _Inst:
                @staticmethod
                def set_color_scheme(s):
                    calls.append(s)
            return _Inst()

    monkeypatch.setattr(Adw, "StyleManager", FakeSM)
    return calls


# ---- 配置导入导出解析（§8 M3 验收 #5 的数据面）----


class TestConfigTransfer:
    def test_roundtrip(self, tmp_path):
        cfg = AppConfig(theme="dark", confirm_destructive=False)
        cfg.panel.append(PanelEntry(unit="dsh-web.service", scope="user", alias="面板"))
        cfg.notify["on_failure"] = False
        text = json.dumps(cfg_to_dict(cfg), ensure_ascii=False)
        parsed = parse_config_text(text)
        assert parsed.theme == "dark"
        assert parsed.confirm_destructive is False
        assert len(parsed.panel) == 1
        assert parsed.panel[0].unit == "dsh-web.service"
        assert parsed.panel[0].alias == "面板"
        assert parsed.notify["on_failure"] is False

    def test_export_matches_save_format(self, tmp_path):
        """导出格式与 config.json 落盘格式一致（可互相导入）。"""
        store = ConfigStore(path=tmp_path / "config.json")
        cfg = AppConfig()
        cfg.panel.append(PanelEntry(unit="a.service", scope="user"))
        store.save(cfg)
        on_disk = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
        exported = cfg_to_dict(cfg)
        assert on_disk == exported

    def test_invalid_json(self):
        with pytest.raises(ValueError):
            parse_config_text("{not json")

    def test_non_dict(self):
        with pytest.raises(ValueError):
            parse_config_text("[1, 2, 3]")

    def test_version_too_new(self):
        with pytest.raises(ConfigVersionTooNew):
            parse_config_text(json.dumps({"version": 999}))

    def test_lenient_panel(self):
        """非法 panel 条目跳过、缺省字段回落（与 load() 同语义）。"""
        raw = {
            "version": 1,
            "panel": [
                {"unit": "good.service", "scope": "user"},
                {"unit": "bad/../name", "scope": "user"},   # 非法 unit 名
                {"unit": "x.service", "scope": "system"},   # 合法
                {"unit": "y.service", "scope": "robot"},    # 非法 scope
                "not-a-dict",
            ],
        }
        parsed = parse_config_text(json.dumps(raw))
        units = {e.unit for e in parsed.panel}
        assert units == {"good.service", "x.service"}

    def test_missing_version_ok(self):
        parsed = parse_config_text(json.dumps({"panel": []}))
        assert parsed.version == 1


# ---- 主题切换（§5.6）----


class TestApplyTheme:
    def test_invalid_theme_ignored(self, tmp_path, fake_style_manager):
        app = ServiceManagerApp()
        app.cfg = AppConfig(theme="auto")
        app.store = ConfigStore(path=tmp_path / "config.json")
        app.apply_theme("neon")
        assert app.cfg.theme == "auto"
        assert fake_style_manager == []

    def test_valid_theme_persisted_and_applied(self, tmp_path, fake_style_manager):
        app = ServiceManagerApp()
        app.cfg = AppConfig(theme="auto")
        app.store = ConfigStore(path=tmp_path / "config.json")
        app.apply_theme("dark")
        assert app.cfg.theme == "dark"
        assert json.loads((tmp_path / "config.json").read_text())["theme"] == "dark"
        assert fake_style_manager == [Adw.ColorScheme.FORCE_DARK]

    def test_save_false_no_write(self, tmp_path, fake_style_manager):
        app = ServiceManagerApp()
        app.cfg = AppConfig(theme="auto")
        app.store = ConfigStore(path=tmp_path / "config.json")
        app.apply_theme("light", save=False)
        assert app.cfg.theme == "light"
        assert not (tmp_path / "config.json").exists()

    def test_window_buttons_synced(self, tmp_path, fake_style_manager):
        app = ServiceManagerApp()
        app.cfg = AppConfig(theme="auto")
        app.store = ConfigStore(path=tmp_path / "config.json")
        synced = []
        app.window = SimpleNamespace(_sync_theme_buttons=lambda: synced.append(app.cfg.theme))
        app.apply_theme("dark")
        assert synced == ["dark"]


# ---- 导入应用（覆盖语义）----


class TestApplyImported:
    def _make_app(self, tmp_path):
        app = ServiceManagerApp()
        app.cfg = AppConfig()
        app.cfg.panel.append(PanelEntry(unit="old.service", scope="user"))
        app.store = ConfigStore(path=tmp_path / "config.json")
        app.monitor = Monitor(Scanner())
        watched = []
        app.monitor.set_watched = lambda keys: watched.append(keys)
        toasts = []
        app.window = SimpleNamespace(
            rebuild_panel=lambda: toasts.append("rebuild"),
            _toast=lambda text, error=False: toasts.append((text, error)),
            _sync_theme_buttons=lambda: None,
        )
        app._toasts = toasts
        app._watched = watched
        return app

    def test_overwrites_panel_theme_notify(self, tmp_path, fake_style_manager):
        app = self._make_app(tmp_path)
        new_cfg = AppConfig(theme="light")
        new_cfg.panel.append(PanelEntry(unit="new.service", scope="system", alias="新"))
        new_cfg.notify["on_failure"] = False
        app._apply_imported(new_cfg)
        assert [e.unit for e in app.cfg.panel] == ["new.service"]
        assert app.cfg.theme == "light"
        assert app.cfg.notify["on_failure"] is False
        assert app._watched == [{("system", "new.service")}]
        assert "rebuild" in app._toasts
        # 落盘一致
        on_disk = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
        assert on_disk["theme"] == "light"
        assert len(on_disk["panel"]) == 1

    def test_tray_disabled_in_import_destroys(self, tmp_path, fake_style_manager):
        app = self._make_app(tmp_path)
        destroyed = []
        app.tray = SimpleNamespace(destroy=lambda: destroyed.append(True))
        new_cfg = AppConfig()
        new_cfg.tray["enabled"] = False
        app._apply_imported(new_cfg)
        assert destroyed == [True]
        assert app.tray is None

    def test_export_import_roundtrip_acceptance(self, tmp_path, fake_style_manager):
        """验收 #5 数据面：导出 JSON → 清库重导 → 面板一致。"""
        app = self._make_app(tmp_path)
        app.cfg.panel.append(PanelEntry(unit="extra.service", scope="user", alias="别名"))
        exported = json.dumps(cfg_to_dict(app.cfg), ensure_ascii=False)
        # 模拟另一台机器：新 app 导入
        app2 = self._make_app(tmp_path)
        parsed = parse_config_text(exported)
        app2._apply_imported(parsed)
        assert [e.unit for e in app2.cfg.panel] == ["old.service", "extra.service"]
        assert app2.cfg.panel[1].alias == "别名"


# ---- 托盘接线 ----


class TestTrayWiring:
    def test_is_user_cancel(self):
        assert ServiceManagerApp._is_user_cancel(Exception("Operation was cancelled"))
        assert ServiceManagerApp._is_user_cancel(Exception("已取消"))
        assert not ServiceManagerApp._is_user_cancel(Exception("boom"))

    def test_tray_services_emoji_and_disabled(self, tmp_path):
        app = ServiceManagerApp()
        app.cfg = AppConfig()
        app.cfg.panel.append(PanelEntry(unit="a.service", scope="user", alias="甲"))
        app.cfg.panel.append(PanelEntry(unit="b.service", scope="system"))
        app.monitor = Monitor(Scanner())
        infos = {
            ("user", "a.service"): ServiceInfo(scope="user", unit="a.service",
                                               active_state="active", sub_state="running"),
            ("system", "b.service"): ServiceInfo(scope="system", unit="b.service",
                                                 blocked=True, block_reason="hard"),
        }
        app.monitor.peek = lambda scope, unit: infos.get((scope, unit))
        app.window = SimpleNamespace(_hub=SimpleNamespace(is_pending=lambda key: False))
        svcs = app._tray_services()
        assert len(svcs) == 2
        assert svcs[0]["label"] == "甲"
        assert svcs[0]["emoji"] == "🟢"
        assert svcs[1]["disabled"] is True

    def test_tray_service_action_details(self):
        app = ServiceManagerApp()
        calls = []
        app.window = SimpleNamespace(
            _open_details=lambda key: calls.append(("details", key)),
            _on_row_action=lambda key, action: calls.append((action, key)),
        )
        key = ("user", "a.service")
        app._tray_service_action(key, "details")
        app._tray_service_action(key, "stop")
        assert calls == [("details", key), ("stop", key)]

    def test_tray_refresh_coalesces(self):
        app = ServiceManagerApp()
        app.tray = SimpleNamespace(rebuild=lambda: calls.append("rebuild") or True, )
        calls = []
        app.tray_refresh()
        first = app._tray_timer
        assert first is not None
        app.tray_refresh()  # 防抖：不新建定时器
        assert app._tray_timer == first
        assert app._do_tray_refresh() is False
        assert app._tray_timer is None
        assert calls == ["rebuild"]

    def test_tray_refresh_noop_without_tray(self):
        app = ServiceManagerApp()
        app.tray_refresh()  # 不应抛异常、不建定时器
        assert app._tray_timer is None


# ---- 关窗行为（§5.5）----


class TestCloseRequest:
    def _make_win(self, tmp_path):
        store = ConfigStore(path=tmp_path / "config.json")
        cfg = AppConfig()
        monitor = Monitor(Scanner())
        application = Adw.Application(application_id="test.m3.close")
        win = MainWindow(application=application, store=store, cfg=cfg,
                         scanner=Scanner(), monitor=monitor, controller=None)
        return win

    def test_no_tray_default_close(self, tmp_path):
        win = self._make_win(tmp_path)
        assert win._on_close_request() is False  # 无托盘：默认关闭 → 应用退出

    def test_tray_hides_instead(self, tmp_path):
        win = self._make_win(tmp_path)
        win._app.tray = object()  # 模拟托盘已启动
        assert win._on_close_request() is True  # 拦截关闭
        assert not win.get_visible()  # 已隐藏（进程存活由托盘「退出」决定）

    def test_theme_buttons_built(self, tmp_path):
        win = self._make_win(tmp_path)
        assert set(win._theme_btns.keys()) == {"auto", "light", "dark"}
        # 默认 auto 高亮
        assert "suggested-action" in win._theme_btns["auto"].get_css_classes()
        assert "suggested-action" not in win._theme_btns["dark"].get_css_classes()