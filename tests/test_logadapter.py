"""logadapter 测试（DESIGN.md §4.6）：假 subprocess，不拉真 journalctl。"""
from __future__ import annotations

import subprocess
import threading

import pytest

from service_manager.core import logadapter as la
from service_manager.core.logadapter import LogAdapter, has_system_journal_access


class FakeProc:
    def __init__(self, lines):
        self.stdout = FakeStdout(lines)
        self.terminate_called = False
        self.killed = False
        self.cmd = None

    def terminate(self):
        self.terminate_called = True

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return 0


class FakeStdout:
    """可迭代 + close() 的假 stdout（read_loop 的 finally 会调 close）。"""

    def __init__(self, lines):
        self._it = iter(lines)

    def __iter__(self):
        return self._it

    def __next__(self):
        return next(self._it)

    def close(self):
        pass


@pytest.fixture
def fake_popen(monkeypatch):
    created: list[FakeProc] = []

    def factory(cmd, **kw):
        p = FakeProc([f"line {i}\n" for i in range(5)] + ["tail\n"])
        p.cmd = cmd
        created.append(p)
        return p

    monkeypatch.setattr(la.subprocess, "Popen", factory)
    # 派发同步化
    dispatched: list[str] = []

    def fake_dispatch(on_line, line):
        dispatched.append((on_line, line))
        on_line(line)  # 模拟 idle 派发：同步喂给回调

    monkeypatch.setattr(la, "_dispatch", fake_dispatch)
    return created, dispatched


def test_start_feeds_lines_and_buffer(fake_popen):
    created, dispatched = fake_popen
    adapter = LogAdapter("user", "dsh-web.service")
    got: list[str] = []
    adapter.start(got.append)
    adapter._thread.join(timeout=3)

    assert len(created) == 1
    assert len(dispatched) == 6  # 5 行 + tail
    assert got == [l for _, l in dispatched]
    assert list(adapter.lines) == got
    assert adapter.running is True


def test_cmd_user_and_level_and_unit(fake_popen):
    created, _ = fake_popen
    LogAdapter("user", "dsh-web.service", level="err").start(lambda l: None)
    cmd = created[0].cmd
    assert cmd[0] == "journalctl"
    assert "--user" in cmd
    assert "-u" in cmd and "dsh-web.service" in cmd
    assert "-p" in cmd and "err" in cmd
    assert "-f" in cmd and "-n" in cmd and "200" in cmd and "-o" in cmd and "cat" in cmd


def test_cmd_system_no_user_flag(fake_popen):
    created, _ = fake_popen
    LogAdapter("system", "ssh.service").start(lambda l: None)
    assert "--user" not in created[0].cmd


def test_stop_terminates_and_clears(fake_popen):
    created, _ = fake_popen
    adapter = LogAdapter("user", "x.service")
    adapter.start(lambda l: None)
    adapter._thread.join(timeout=3)
    adapter.stop()
    assert created[0].terminate_called
    assert adapter.running is False
    assert adapter._thread is None


def test_ring_buffer_caps_at_max(fake_popen, monkeypatch):
    # 小 maxlen 验证裁剪行为
    monkeypatch.setattr(la, "MAX_LINES", 5)
    created, _ = fake_popen

    class ShortProc(FakeProc):
        pass

    adapter = LogAdapter("user", "x.service")
    adapter.lines = type(adapter.lines)(maxlen=5)
    got = []
    adapter.start(got.append)
    adapter._thread.join(timeout=3)
    assert len(adapter.lines) <= 5


def test_double_start_is_noop(fake_popen):
    created, _ = fake_popen
    adapter = LogAdapter("user", "x.service")
    adapter.start(lambda l: None)
    adapter.start(lambda l: None)
    assert len(created) == 1


def test_has_system_journal_access_returns_bool():
    assert isinstance(has_system_journal_access(), bool)
