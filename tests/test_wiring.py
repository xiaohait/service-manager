"""T8 接线测试：MainWindow ↔ OperationHub ↔ DetailDialog ↔ monitor 回调。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest


import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw

from service_manager.app import ServiceManagerApp
from service_manager.core.config import AppConfig, ConfigStore, PanelEntry
from service_manager.core.monitor import Monitor
from service_manager.core.notifier import Notifier
from service_manager.core.scanner import Scanner, ServiceInfo
from service_manager.main_window import MainWindow
from service_manager.detail_dialog import DetailDialog
from service_manager.ops import OperationHub

_app_seq = 0


def _make_window(tmp_path, controller=None):
    global _app_seq
    _app_seq += 1
    store = ConfigStore(path=tmp_path / "config.json")
    cfg = AppConfig()
    cfg.panel.append(PanelEntry(unit="dsh-web.service", scope="user"))
    cfg.panel.append(PanelEntry(unit="ssh.service", scope="system", alias="SSH 服务"))
    monitor = Monitor(Scanner())  # 不 start()：不连 D-Bus
    app = Adw.Application(application_id=f"test.wiring.{_app_seq}")
    win = MainWindow(
        application=app,
        store=store,
        cfg=cfg,
        scanner=Scanner(),
        monitor=monitor,
        controller=controller,
    )
    return win, cfg


# ---- 构造与 hub ----


def test_window_builds_with_controller(tmp_path):
    ctrl = object()
    win, cfg = _make_window(tmp_path, controller=ctrl)
    assert win._controller is ctrl
    assert isinstance(win._hub, OperationHub)
    # 面板两行都注册进 hub
    assert win._hub._rows.keys() == {("user", "dsh-web.service"), ("system", "ssh.service")}


def test_row_action_details_opens_dialog(tmp_path):
    win, cfg = _make_window(tmp_path)
    key = ("system", "ssh.service")
    win._on_row_action(key, "details")
    assert win._detail_dialog is not None
    assert win._detail_key == key
    assert isinstance(win._detail_dialog, DetailDialog)
    # 再次打开同一服务 → 复用（不重建）
    dlg = win._detail_dialog
    win._on_row_action(key, "details")
    assert win._detail_dialog is dlg


def test_row_action_log_tab_switches_stack(tmp_path):
    win, cfg = _make_window(tmp_path)
    key = ("user", "dsh-web.service")
    win._on_row_action(key, "details-log")
    dlg = win._detail_dialog
    assert dlg._stack.get_visible_child_name() == "logs"


def test_row_action_operation_goes_to_hub(tmp_path):
    win, cfg = _make_window(tmp_path)
    calls = []
    win._hub.request = lambda scope, unit, action: calls.append((scope, unit, action))
    win._on_row_action(("system", "ssh.service"), "start")
    win._on_row_action(("user", "dsh-web.service"), "enable")
    assert calls == [("system", "ssh.service", "start"), ("user", "dsh-web.service", "enable")]


def test_unit_change_forwards_to_dialog(tmp_path):
    win, cfg = _make_window(tmp_path)
    key = ("system", "ssh.service")
    win._on_row_action(key, "details")
    dlg = win._detail_dialog
    info = ServiceInfo(scope="system", unit="ssh.service", active_state="failed",
                       sub_state="failed", description="x")
    win._on_unit_change(info)
    assert dlg._info.active_state == "failed"
    # 其他 unit 的变化不串扰
    other = ServiceInfo(scope="system", unit="other.service", active_state="active")
    win._on_unit_change(other)
    assert dlg._info.unit == "ssh.service"


def test_remove_entry_unregisters_and_closes_details(tmp_path):
    win, cfg = _make_window(tmp_path)
    key = ("system", "ssh.service")
    win._on_row_action(key, "details")
    win._remove_entry(key)
    assert key not in win._hub._rows
    assert win._detail_dialog is None
    assert all(e.unit != "ssh.service" for e in cfg.panel)


# ---- monitor on_status → 行敏感性 ----


def test_monitor_status_row_sensitivity(tmp_path):
    win, cfg = _make_window(tmp_path)
    toasts = []
    win._toast = lambda text, error=False: toasts.append((text, error))
    user_row = win._rows[("user", "dsh-web.service")]
    sys_row = win._rows[("system", "ssh.service")]

    win._on_monitor_status({"scope": "user", "ok": False, "error": "boom"})
    assert not user_row.get_sensitive()
    assert sys_row.get_sensitive()
    assert len(toasts) == 1 and toasts[0][1] is True

    # 恢复
    win._on_monitor_status({"scope": "user", "ok": True, "recovered": True})
    assert user_row.get_sensitive()
    assert len(toasts) == 2  # 恢复提示一次


# ---- Notifier 构建与降级 ----


def test_build_notifier(tmp_path):
    app = ServiceManagerApp()
    app.cfg = AppConfig()
    app.cfg.panel.append(PanelEntry(unit="ssh.service", scope="system", alias="SSH"))
    n = app._build_notifier()
    assert isinstance(n, Notifier)
    assert n._alias_getter("system", "ssh.service") == "SSH"
    assert n._alias_getter("system", "other.service") is None


def test_notifier_fallback_toasts(tmp_path):
    app = ServiceManagerApp()
    app.cfg = AppConfig()
    win, cfg = _make_window(tmp_path)
    app.window = win
    toasts = []
    win._toast = lambda text, error=False: toasts.append((text, error))
    n = app._build_notifier()
    n._on_fallback("标题", "正文")
    assert len(toasts) == 1
    assert "标题" in toasts[0][0] and "正文" in toasts[0][0]
