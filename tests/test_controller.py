"""controller 测试（DESIGN.md §4.2 / §7.2 / §9.1）：D-Bus 用假连接，不碰真实系统。"""
from __future__ import annotations

import json
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
from gi.repository import GLib

import pytest

from service_manager.core import controller as ctl
from service_manager.core.audit import AuditLog
from service_manager.core.controller import (
    Controller,
    classify_error,
    valid_unit_name,
    validate_fragment_path,
)


# ---- 假 D-Bus 连接与夹具 ----


class FakeDBusError(Exception):
    def __init__(self, code: int, msg: str):
        super().__init__(msg)
        self.code = code


class FakeConn:
    """记录调用；按方法名返回预制响应；可注入异常。"""

    def __init__(self, responses=None, raise_exc=None):
        self.calls: list[tuple] = []
        self.responses = responses or {}
        self.raise_exc = raise_exc

    def call_sync(self, dest, path, iface, method, params, reply_type, flags, timeout, cancellable):
        self.calls.append((dest, path, iface, method, params))
        if self.raise_exc is not None:
            raise self.raise_exc
        if method in self.responses:
            return self.responses[method]
        return GLib.Variant("(o)", ("/org/freedesktop/systemd1/job/1",))


def get_all_response(fragment: str | None):
    """模拟 systemd 259 实测形态：reply=(a{sv})（单元素元组包字典）。"""
    d = {}
    if fragment is not None:
        d["FragmentPath"] = GLib.Variant("s", fragment)
    return GLib.Variant("(a{sv})", (d,))


@pytest.fixture
def sync_exec(monkeypatch):
    """工作线程与 idle 派发都改为同步执行 → 测试完全确定性。"""
    monkeypatch.setattr(ctl, "_idle", lambda fn: fn())
    monkeypatch.setattr(Controller, "_spawn", lambda self, fn: fn())


@pytest.fixture
def fake_bus(monkeypatch):
    conn = FakeConn()
    monkeypatch.setattr(ctl, "bus_get_sync", lambda scope: conn)
    return conn


@pytest.fixture
def audit(tmp_path):
    return AuditLog(path=tmp_path / "audit.log")


def run(controller, method, *args):
    results = []
    getattr(controller, method)(*args, on_result=lambda *r: results.append(r))
    return results


# ---- 校验与分类（纯函数）----


def test_valid_unit_name():
    assert valid_unit_name("dsh-web.service")
    assert valid_unit_name("org.example_Foo:bar@1-2.service")
    for bad in ["", "foo", "foo.timer", "../etc/passwd.service", "a/b.service",
                "a b.service", "a\tb.service", "a\x00b.service", "x" * 253 + ".service"]:
        assert not valid_unit_name(bad), bad


def test_validate_fragment_path():
    assert validate_fragment_path("system", "/etc/systemd/system/foo.service")
    assert validate_fragment_path("system", "/usr/lib/systemd/system/foo.service")
    assert validate_fragment_path("system", "/run/systemd/system/foo.service")
    assert not validate_fragment_path("system", "/tmp/foo.service")
    assert not validate_fragment_path("system", "")
    home = str(Path.home())
    assert validate_fragment_path("user", f"{home}/.config/systemd/user/foo.service")
    assert not validate_fragment_path("user", "/etc/systemd/system/foo.service")


def test_classify_error():
    assert classify_error(FakeDBusError(9, "Access denied"))[0] == "denied"
    assert classify_error(
        FakeDBusError(36, "org.freedesktop.DBus.Error.InteractiveAuthorizationRequired: x")
    )[0] == "denied"
    assert classify_error(Exception("Start request repeated too quickly"))[0] == "start-limit"
    assert classify_error(Exception("boom"))[0] == "failed"


# ---- job 类操作 ----


def test_start_calls_startunit_with_replace(sync_exec, fake_bus, audit):
    results = run(Controller(audit=audit), "start", "user", "dsh-web.service")
    assert results == [(True, None, None, "/org/freedesktop/systemd1/job/1")]
    call = fake_bus.calls[0]
    assert call[3] == "StartUnit"
    assert call[4].unpack() == ("dsh-web.service", "replace")
    e = json.loads(audit.path.read_text().splitlines()[-1])
    assert e["action"] == "start" and e["ok"] is True and e["unit"] == "dsh-web.service"


def test_stop_and_restart_methods(sync_exec, fake_bus, audit):
    for op_name, method in [("stop", "StopUnit"), ("restart", "RestartUnit")]:
        fake_bus.calls.clear()
        run(Controller(audit=audit), op_name, "system", "ssh.service")
        assert fake_bus.calls[0][3] == method


def test_denied_error_classification(sync_exec, fake_bus, audit):
    fake_bus.raise_exc = FakeDBusError(9, "Access denied")
    results = run(Controller(audit=audit), "stop", "system", "ssh.service")
    ok, kind, detail, job = results[0]
    assert ok is False and kind == "denied" and job is None
    e = json.loads(audit.path.read_text().splitlines()[-1])
    assert e["ok"] is False and "Access denied" in e["error"]


def test_invalid_unit_rejected_without_dbus(sync_exec, fake_bus, audit):
    results = run(Controller(audit=audit), "start", "user", "../bad.service")
    assert results[0][0] is False
    assert fake_bus.calls == []  # 绝不发 D-Bus
    e = json.loads(audit.path.read_text().splitlines()[-1])
    assert e["ok"] is False and "非法" in e["error"]


# ---- enable / disable ----


def test_enable_reads_fragment_and_calls_enableunitfiles(sync_exec, fake_bus, audit):
    frag = "/etc/systemd/system/foo.service"
    fake_bus.responses = {
        "LoadUnit": GLib.Variant("(o)", ("/org/freedesktop/systemd1/unit/foo_2eservice",)),
        "GetAll": get_all_response(frag),
    }
    results = run(Controller(audit=audit), "set_enabled", "system", "foo.service", True)
    assert results[0][0] is True
    assert [c[3] for c in fake_bus.calls] == ["LoadUnit", "GetAll", "EnableUnitFiles"]
    assert fake_bus.calls[2][4].unpack() == ([frag], False, True)  # runtime=false, force=true


def test_disable_calls_disableunitfiles(sync_exec, fake_bus, audit):
    frag = "/usr/lib/systemd/user/foo.service"
    fake_bus.responses = {
        "LoadUnit": GLib.Variant("(o)", ("/org/freedesktop/systemd1/unit/foo_2eservice",)),
        "GetAll": get_all_response(frag),
    }
    run(Controller(audit=audit), "set_enabled", "user", "foo.service", False)
    assert [c[3] for c in fake_bus.calls] == ["LoadUnit", "GetAll", "DisableUnitFiles"]
    # DisableUnitFiles 只接受 unit 名（传路径会 -EUCLEAN "Invalid unit name"，
    # systemd v259 do_unit_file_disable 实测）；EnableUnitFiles 才接受路径。
    assert fake_bus.calls[2][4].unpack() == (["foo.service"], False)


def test_enable_rejects_foreign_fragment(sync_exec, fake_bus, audit):
    fake_bus.responses = {
        "LoadUnit": GLib.Variant("(o)", ("/x",)),
        "GetAll": get_all_response("/tmp/evil.service"),
    }
    results = run(Controller(audit=audit), "set_enabled", "system", "foo.service", True)
    assert results[0][0] is False
    assert "FragmentPath" in results[0][2]
    assert not any(c[3] == "EnableUnitFiles" for c in fake_bus.calls)


def test_reset_failed(sync_exec, fake_bus, audit):
    results = run(Controller(audit=audit), "reset_failed", "user", "foo.service")
    assert results[0][0] is True
    assert fake_bus.calls[0][3] == "ResetFailedUnit"


# ---- 批量操作（M4，§7.1）----


def _batch_run(controller, action, items):
    item_calls: list = []
    done: list = []
    controller.batch_job(
        action,
        items,
        on_item=lambda i, scope, unit, ok, kind, detail: item_calls.append(
            (i, scope, unit, ok, kind, detail)
        ),
        on_done=lambda results: done.append(results),
    )
    return item_calls, done


def test_batch_stop_sequential_and_audit(sync_exec, fake_bus, audit):
    items = [("user", "a.service"), ("user", "b.service"), ("user", "c.service")]
    item_calls, done = _batch_run(Controller(audit=audit), "stop", items)
    # 顺序逐条送 D-Bus
    assert [c[3] for c in fake_bus.calls] == ["StopUnit"] * 3
    assert [c[4].unpack()[0] for c in fake_bus.calls] == [
        "a.service",
        "b.service",
        "c.service",
    ]
    # 逐条回调 + 收尾
    assert [c[3] for c in item_calls] == [True, True, True]
    assert len(done) == 1 and all(r[3] for r in done[0])
    # 逐条审计（§4.2）：一行一条
    lines = audit.path.read_text().splitlines()
    assert len(lines) == 3
    assert all(json.loads(line)["ok"] for line in lines)


def test_batch_continues_on_error(sync_exec, fake_bus, audit):
    state = {"n": 0}
    orig = fake_bus.call_sync

    def flaky(*args):
        state["n"] += 1
        if state["n"] == 2:
            raise Exception("boom")
        return orig(*args)

    fake_bus.call_sync = flaky
    items = [("user", "a.service"), ("user", "b.service"), ("user", "c.service")]
    item_calls, done = _batch_run(Controller(audit=audit), "stop", items)
    assert state["n"] == 3  # 三条全部尝试（出错继续，不中止整批）
    assert len(fake_bus.calls) == 2  # 失败那次未落到 fake_bus 记录里
    assert [c[3] for c in item_calls] == [True, False, True]
    assert done[0][1][3] is False
    lines = audit.path.read_text().splitlines()
    assert len(lines) == 3
    assert not json.loads(lines[1])["ok"]


def test_batch_rejects_invalid_locally(sync_exec, fake_bus, audit):
    items = [("user", "a.service"), ("user", "../bad.service"), ("badscope", "c.service")]
    item_calls, done = _batch_run(Controller(audit=audit), "stop", items)
    assert [c[3] for c in fake_bus.calls] == ["StopUnit"]  # 只有合法项进 D-Bus（§7.2）
    assert [c[3] for c in item_calls] == [True, False, False]
    assert item_calls[1][4] == "rejected" and item_calls[2][4] == "rejected"
    lines = audit.path.read_text().splitlines()
    assert len(lines) == 3  # 拒绝也留审计痕迹
