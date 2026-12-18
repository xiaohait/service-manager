"""M4 测试：开机自启安装/卸载接线、启动时最小化到托盘、启动隐藏行为（DESIGN.md §8 M4）。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw

from service_manager.app import ServiceManagerApp
from service_manager.core import selfstart
from service_manager.core.config import AppConfig, ConfigStore, PanelEntry
from service_manager.core.monitor import Monitor
from service_manager.core.scanner import Scanner
from service_manager.main_window import MainWindow


@pytest.fixture
def fake_home(monkeypatch, tmp_path):
    """Path.home() 指向临时目录（隔离真实 ~/.config/autostart）。"""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path


class TestToggleSelfstart:
    def _make_app(self, tmp_path):
        app = ServiceManagerApp()
        app.cfg = AppConfig()
        app.store = ConfigStore(path=tmp_path / "config.json")
        toasts: list = []
        synced: list = []
        app.window = SimpleNamespace(
            _toast=lambda msg, error=False: toasts.append((msg, error)),
            _sync_selfstart_menu=lambda: synced.append(True),
        )
        return app, toasts, synced

    def test_install_writes_real_file(self, fake_home, tmp_path):
        app, toasts, synced = self._make_app(tmp_path)
        app.toggle_selfstart()
        desktop = fake_home / ".config" / "autostart" / "service-manager.desktop"
        assert desktop.is_file()
        assert app.cfg.selfstart["installed"] is True
        saved = json.loads((tmp_path / "config.json").read_text())
        assert saved["selfstart"]["installed"] is True
        assert toasts and toasts[-1][1] is False
        assert synced == [True]

    def test_toggle_uninstall_removes_file(self, fake_home, tmp_path):
        app, _, _ = self._make_app(tmp_path)
        app.toggle_selfstart()
        app.toggle_selfstart()
        desktop = fake_home / ".config" / "autostart" / "service-manager.desktop"
        assert not desktop.exists()
        assert app.cfg.selfstart["installed"] is False

    def test_install_failure_shows_error_toast(self, fake_home, tmp_path, monkeypatch):
        app, toasts, synced = self._make_app(tmp_path)

        def boom():
            raise OSError("read-only fs")

        monkeypatch.setattr(selfstart, "install", boom)
        app.toggle_selfstart()
        assert toasts and toasts[-1][1] is True
        assert app.cfg.selfstart["installed"] is False
        assert synced == []


class TestStartHidden:
    def test_persisted(self, tmp_path):
        app = ServiceManagerApp()
        app.cfg = AppConfig()
        app.store = ConfigStore(path=tmp_path / "config.json")
        app.set_start_hidden(True)
        assert app.cfg.selfstart["start_hidden"] is True
        saved = json.loads((tmp_path / "config.json").read_text())
        assert saved["selfstart"]["start_hidden"] is True

    def test_should_hide_at_startup(self):
        app = ServiceManagerApp()
        app.tray = None
        assert app._should_hide_at_startup() is False  # cfg 未加载
        app.cfg = AppConfig()
        assert app._should_hide_at_startup() is False  # 默认关
        app.cfg.selfstart["start_hidden"] = True
        assert app._should_hide_at_startup() is False  # 托盘不可用 → 必须呈现
        app.tray = object()
        assert app._should_hide_at_startup() is True  # 勾选 + 托盘可用 → 隐藏


class TestSelfstartMenu:
    def _make_win(self, tmp_path, cfg=None):
        store = ConfigStore(path=tmp_path / "config.json")
        application = Adw.Application(application_id="test.m4.menu")
        win = MainWindow(
            application=application,
            store=store,
            cfg=cfg or AppConfig(),
            scanner=Scanner(),
            monitor=Monitor(Scanner()),
            controller=None,
        )
        return win

    def test_menu_items_built(self, tmp_path):
        win = self._make_win(tmp_path)
        assert win._selfstart_btn.get_label() in ("安装开机自启", "取消开机自启")
        assert win._start_hidden_chk.get_active() is False  # 默认关

    def test_sync_reflects_install_state(self, tmp_path, monkeypatch):
        win = self._make_win(tmp_path)
        monkeypatch.setattr(selfstart, "is_installed", lambda: True)
        win._sync_selfstart_menu()
        assert win._selfstart_btn.get_label() == "取消开机自启"
        monkeypatch.setattr(selfstart, "is_installed", lambda: False)
        win._sync_selfstart_menu()
        assert win._selfstart_btn.get_label() == "安装开机自启"

    def test_start_hidden_check_sync(self, tmp_path):
        cfg = AppConfig()
        cfg.selfstart["start_hidden"] = True
        win = self._make_win(tmp_path, cfg=cfg)
        assert win._start_hidden_chk.get_active() is True


def _make_win(tmp_path, units=("a.service",), application_id="test.m4"):
    cfg = AppConfig()
    cfg.panel = [PanelEntry(unit=u, scope="user") for u in units]
    store = ConfigStore(path=tmp_path / "config.json")
    application = Adw.Application(application_id=application_id)
    return MainWindow(
        application=application,
        store=store,
        cfg=cfg,
        scanner=Scanner(),
        monitor=Monitor(Scanner()),
        controller=None,
    )


class TestBatchSelection:
    """M4-3：面板多选 + 批量操作栏（§7.1）。"""

    def _make_win(self, tmp_path, units):
        return _make_win(tmp_path, units, application_id="test.m4.batch")

    def test_checkbox_toggles_selection_and_bar(self, tmp_path):
        win = self._make_win(tmp_path, ["a.service", "b.service"])
        assert win._batch_bar.get_visible() is False
        row = win._rows[("user", "a.service")]
        row._chk.set_active(True)
        assert win._selected == {("user", "a.service")}
        assert win._batch_bar.get_visible() is True
        assert win._batch_label.get_label() == "已选 1 项"
        row._chk.set_active(False)
        assert win._selected == set()
        assert win._batch_bar.get_visible() is False

    def test_clear_selection(self, tmp_path):
        win = self._make_win(tmp_path, ["a.service", "b.service"])
        for row in win._rows.values():
            row._chk.set_active(True)
        assert len(win._selected) == 2
        win._clear_selection()
        assert win._selected == set()
        assert all(not r.selected for r in win._rows.values())
        assert win._batch_bar.get_visible() is False

    def test_rebuild_restores_and_prunes_selection(self, tmp_path):
        win = self._make_win(tmp_path, ["a.service", "b.service"])
        win._rows[("user", "a.service")]._chk.set_active(True)
        win.rebuild_panel()
        assert win._rows[("user", "a.service")].selected is True
        # a.service 移出面板 → 选择剪除
        win._cfg.panel = [PanelEntry(unit="b.service", scope="user")]
        win.rebuild_panel()
        assert win._selected == set()
        assert ("user", "a.service") not in win._rows


def test_toast_uses_title_property(tmp_path):
    """宿主回归（2026-12-18 14:27 崩溃）：Adw.Toast 属性是 title 而非 label。"""
    win = _make_win(tmp_path, application_id="test.m4.toast")
    win._toast("正常提示")  # 不得抛 TypeError
    win._toast("错误提示", error=True)
