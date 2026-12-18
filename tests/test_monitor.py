"""Monitor 纯逻辑单测（不连真实 D-Bus；DESIGN.md §9.1）。"""
from __future__ import annotations

import gi

gi.require_version("Gio", "2.0")
from gi.repository import GLib

from service_manager.core.monitor import Monitor, _runtime_differs
from service_manager.core.scanner import Scanner, ServiceInfo


def make_monitor(**cb):
    return Monitor(scanner=Scanner(), **cb)


class TestApplyProps:
    def test_plain_values(self):
        m = make_monitor()
        info = ServiceInfo(scope="user", unit="x.service")
        m._apply_props(info, {"ActiveState": "active", "SubState": "running",
                              "ExecMainPID": 42, "NRestarts": 3})
        assert info.active_state == "active" and info.sub_state == "running"
        assert info.exec_main_pid == 42 and info.n_restarts == 3

    def test_variant_values(self):
        m = make_monitor()
        info = ServiceInfo(scope="user", unit="x.service")
        m._apply_props(info, {"ActiveState": GLib.Variant.new_string("failed"),
                              "UnitFileState": GLib.Variant.new_string("enabled")})
        assert info.active_state == "failed"
        assert info.is_enabled is True

    def test_unknown_props_ignored(self):
        m = make_monitor()
        info = ServiceInfo(scope="user", unit="x.service")
        m._apply_props(info, {"NotAThing": "x"})
        assert info.active_state == "unknown"


class TestFailedEdge:
    def _signal(self, changed: dict):
        return GLib.Variant("(sa{sv}as)", ("org.freedesktop.systemd1.Unit", changed, []))

    def test_failed_transition_calls_on_failed(self):
        seen = []
        m = make_monitor(on_failed=seen.append)
        info = ServiceInfo(scope="user", unit="x.service", active_state="activating")
        m._cache[("user", "x.service")] = info
        m._on_properties_changed(None, None, "PropertiesChanged", "/p", "i",
                                 self._signal({"ActiveState": GLib.Variant.new_string("failed")}),
                                 ("user", "x.service"))
        assert len(seen) == 1 and seen[0].unit == "x.service"
        assert info.active_state == "failed"

    def test_no_repeat_when_already_failed(self):
        seen = []
        m = make_monitor(on_failed=seen.append)
        info = ServiceInfo(scope="user", unit="x.service", active_state="failed")
        m._cache[("user", "x.service")] = info
        m._on_properties_changed(None, None, "PropertiesChanged", "/p", "i",
                                 self._signal({"SubState": GLib.Variant.new_string("failed")}),
                                 ("user", "x.service"))
        assert seen == []  # 已是 failed，不重复通知


class TestFlushCoalescing:
    def test_dirty_coalesced(self, monkeypatch):
        changes = []
        m = make_monitor(on_change=changes.append)
        info = ServiceInfo(scope="user", unit="x.service")
        m._cache[("user", "x.service")] = info
        calls = []
        monkeypatch.setattr(GLib, "idle_add", lambda fn, *a: calls.append(fn) or 1)
        m._dirty.add(("user", "x.service"))
        m._schedule_flush()
        m._schedule_flush()  # 已调度 → 不重复 idle_add
        assert len(calls) == 1
        m._flush()
        assert len(changes) == 1  # 同帧多次变化只通知一次


class TestRuntimeDiffers:
    def test_description_not_runtime(self):
        a = ServiceInfo(scope="user", unit="x.service", active_state="active", sub_state="running")
        b = ServiceInfo(scope="user", unit="x.service", active_state="active",
                        sub_state="running", description="改了描述")
        assert not _runtime_differs(a, b)

    def test_state_diff(self):
        a = ServiceInfo(scope="user", unit="x.service", active_state="active")
        b = ServiceInfo(scope="user", unit="x.service", active_state="inactive")
        assert _runtime_differs(a, b)
