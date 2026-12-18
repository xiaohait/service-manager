"""tray.py 单元测试（M3/T1）：状态符号、可用性探测、菜单树结构与回调派发。

菜单树测试用假 Server 捕获 set_root 的树（Dbusmenu.Server 构造需要会话总线，
单元测试不依赖它）；Menuitem 为纯 GObject，可在无显示/无总线环境构建。
"""
from __future__ import annotations

import gi

gi.require_version("Gio", "2.0")
from gi.repository import GLib, Gio

import pytest

from service_manager.core import tray as tray_mod
from service_manager.core.scanner import ServiceInfo
from service_manager.core.tray import (
    EMOJI_FAILED,
    EMOJI_PENDING,
    EMOJI_RUNNING,
    EMOJI_STOPPED,
    EMOJI_TRANSIT,
    TrayController,
    probe_tray,
    status_emoji,
)
from service_manager.core.tray import Dbusmenu


def make_info(**kw) -> ServiceInfo:
    base = dict(scope="user", unit="t.service", load_state="loaded")
    base.update(kw)
    return ServiceInfo(**base)


class TestStatusEmoji:
    def test_running(self):
        assert status_emoji(make_info(active_state="active", sub_state="running")) == EMOJI_RUNNING

    def test_failed(self):
        assert status_emoji(make_info(active_state="failed", sub_state="failed")) == EMOJI_FAILED

    def test_inactive(self):
        assert status_emoji(make_info(active_state="inactive", sub_state="dead")) == EMOJI_STOPPED

    def test_activating(self):
        assert status_emoji(make_info(active_state="activating", sub_state="auto-restart")) == EMOJI_TRANSIT

    def test_active_not_running(self):
        # active 但非 running（如 oneshot exited）→ 过渡色
        assert status_emoji(make_info(active_state="active", sub_state="exited")) == EMOJI_TRANSIT

    def test_none_info(self):
        assert status_emoji(None) == EMOJI_STOPPED

    def test_pending_wins(self):
        assert status_emoji(make_info(active_state="active", sub_state="running"), pending=True) == EMOJI_PENDING


class TestProbeTray:
    def test_no_dbusmenu(self, monkeypatch):
        monkeypatch.setattr(tray_mod, "HAVE_DBUSMENU", False)
        ok, reason = probe_tray()
        assert not ok and "Dbusmenu" in reason

    def test_no_session_bus(self, monkeypatch):
        def raiser(*a, **k):
            raise GLib.Error("no bus")
        monkeypatch.setattr(Gio, "bus_get_sync", raiser)
        ok, reason = probe_tray()
        assert not ok and "会话总线" in reason

    def test_no_watcher(self, monkeypatch):
        class FakeConn:
            def call_sync(self, *a, **k):
                return GLib.Variant("(as)", (["org.freedesktop.DBus", "other.service"],))
        monkeypatch.setattr(Gio, "bus_get_sync", lambda *a, **k: FakeConn())
        ok, reason = probe_tray()
        assert not ok and "Watcher" in reason

    def test_ok(self, monkeypatch):
        class FakeConn:
            def call_sync(self, *a, **k):
                return GLib.Variant("(as)", (["org.kde.StatusNotifierWatcher"],))
        monkeypatch.setattr(Gio, "bus_get_sync", lambda *a, **k: FakeConn())
        ok, reason = probe_tray()
        assert ok and reason == "ok"


class FakeServer:
    """捕获 set_root 的假 Dbusmenu.Server。"""

    def __init__(self):
        self.root = None

    def set_root(self, root):
        self.root = root


def make_controller(services, theme="auto", **cbw):
    calls = {"service": [], "theme": [], "show": 0, "quit": 0}
    ctrl = TrayController(
        get_services=lambda: services,
        on_show_window=lambda: calls.__setitem__("show", calls["show"] + 1),
        on_quit=lambda: calls.__setitem__("quit", calls["quit"] + 1),
        on_service_action=lambda key, action: calls["service"].append((key, action)),
        on_theme=lambda t: calls["theme"].append(t),
        get_theme=lambda: theme,
    )
    ctrl._started = True
    ctrl._server = FakeServer()
    return ctrl, calls


def svc(label, key=("user", "x.service"), **kw):
    d = {"label": label, "key": key, "emoji": EMOJI_RUNNING, "disabled": False}
    d.update(kw)
    return d


def children_of(item):
    return list(item.get_children())


def labels_of(item):
    return [c.property_get("label") for c in children_of(item)]


class TestMenuStructure:
    def test_header_separator_quit(self):
        ctrl, _ = make_controller([svc("a")])
        ctrl.rebuild()
        root = ctrl._server.root
        kids = children_of(root)
        # 标题（禁用）+ 分隔 + 1 服务 + 分隔 + 显示主窗口 + 主题 + 分隔 + 退出
        assert kids[0].property_get("label") == "系统服务管理器"
        assert kids[0].property_get_bool("enabled") is False
        assert kids[1].property_get("type") == "separator"
        assert kids[-1].property_get("label") == "退出"

    def test_service_item_with_submenu(self):
        key = ("user", "dsh-web.service")
        ctrl, calls = make_controller([svc("dsh-web", key=key)])
        ctrl.rebuild()
        kids = children_of(ctrl._server.root)
        item = kids[2]  # 标题/分隔/第一个服务
        assert "dsh-web" in item.property_get("label")
        assert EMOJI_RUNNING in item.property_get("label")
        assert item.property_get("children-display") == "submenu"
        sub_labels = labels_of(item)
        assert sub_labels == ["启动", "重启", "停止", "详情"]
        # 派发：模拟点击「停止」
        stop_child = children_of(item)[2]
        stop_child.emit("item-activated", stop_child.get_id())
        assert calls["service"] == [(key, "stop")]

    def test_max_eight_plus_more(self):
        services = [svc(f"s{i}", key=("user", f"s{i}.service")) for i in range(10)]
        ctrl, calls = make_controller(services)
        ctrl.rebuild()
        kids = children_of(ctrl._server.root)
        # kids[2..9] 为 8 个服务，kids[10] 为「更多…」
        service_labels = [kids[i].property_get("label") for i in range(2, 10)]
        assert len(service_labels) == 8
        assert all(f"s{i}" in service_labels[i] for i in range(8))
        more = kids[10]
        assert more.property_get("label") == "更多…"
        more.emit("item-activated", more.get_id())
        assert calls["show"] == 1

    def test_disabled_service(self):
        ctrl, calls = make_controller([svc("blocked", disabled=True)])
        ctrl.rebuild()
        item = children_of(ctrl._server.root)[2]
        assert item.property_get_bool("enabled") is False

    def test_theme_submenu_toggle(self):
        ctrl, calls = make_controller([svc("a")], theme="dark")
        ctrl.rebuild()
        kids = children_of(ctrl._server.root)
        # 找到「主题」项（显示主窗口之后）
        theme_item = next(k for k in kids if k.property_get("label") == "主题")
        assert theme_item.property_get("children-display") == "submenu"
        theme_kids = children_of(theme_item)
        states = {k.property_get("label"): k.property_get_int("toggle-state") for k in theme_kids}
        assert states == {"跟随系统": 0, "亮色": 0, "暗色": 1}
        # 点「亮色」
        light = theme_kids[1]
        light.emit("item-activated", light.get_id())
        assert calls["theme"] == ["light"]

    def test_show_window_and_quit(self):
        ctrl, calls = make_controller([svc("a")])
        ctrl.rebuild()
        kids = children_of(ctrl._server.root)
        show = next(k for k in kids if k.property_get("label") == "显示主窗口")
        show.emit("item-activated", show.get_id())
        quit_item = kids[-1]
        quit_item.emit("item-activated", quit_item.get_id())
        assert calls["show"] == 1 and calls["quit"] == 1

    def test_rebuild_noop_when_not_started(self):
        ctrl, _ = make_controller([svc("a")])
        ctrl._started = False
        ctrl.rebuild()  # 不应抛异常
        assert ctrl._server.root is None


class TestSniInterface:
    def test_prop_known_and_unknown(self):
        ctrl, _ = make_controller([])
        v = ctrl._on_prop(None, ":1.1", "/StatusNotifierItem",
                           "org.kde.StatusNotifierItem", "IconName")
        assert isinstance(v, GLib.Variant) and v.unpack() == "computer-symbolic"
        v2 = ctrl._on_prop(None, ":1.1", "/StatusNotifierItem",
                           "org.kde.StatusNotifierItem", "Menu")
        assert v2.unpack() == tray_mod.MENU_PATH
        assert ctrl._on_prop(None, ":1.1", "/StatusNotifierItem",
                             "org.kde.StatusNotifierItem", "Nope") is None

    def test_activate_calls_show_window(self):
        ctrl, calls = make_controller([])

        class FakeInv:
            def __init__(self):
                self.replied = False

            def return_value(self, v):
                self.replied = True

        inv = FakeInv()
        # PyGObject 3.56 实测签名：conn, sender, path, iface, method_name,
        # params:Variant, invocation
        handled = ctrl._on_method(None, ":1.1", "/StatusNotifierItem",
                                  "org.kde.StatusNotifierItem", "Activate",
                                  GLib.Variant("(ii)", (10, 20)), inv)
        assert handled is True
        assert inv.replied
        assert calls["show"] == 1

    def test_other_methods_reply_without_action(self):
        ctrl, calls = make_controller([])

        class FakeInv:
            def return_value(self, v):
                pass

        for m in ("ContextMenu", "SecondaryActivate", "Scroll"):
            assert ctrl._on_method(None, ":1.1", "/StatusNotifierItem",
                                   "org.kde.StatusNotifierItem", m,
                                   GLib.Variant("()", ()), FakeInv()) is True
        assert calls["show"] == 0 and calls["quit"] == 0


class TestLifecycle:
    def test_destroy_not_started_noop(self):
        ctrl, _ = make_controller([])
        ctrl.destroy()  # 未启动不应抛异常

    def test_start_fails_without_dbusmenu(self, monkeypatch):
        monkeypatch.setattr(tray_mod, "HAVE_DBUSMENU", False)
        ctrl = TrayController(
            get_services=lambda: [],
            on_show_window=lambda: None,
            on_quit=lambda: None,
            on_service_action=lambda k, a: None,
            on_theme=lambda t: None,
            get_theme=lambda: "auto",
        )
        assert ctrl.start() is False
        assert "Dbusmenu" in ctrl.reason
        assert ctrl.started is False
