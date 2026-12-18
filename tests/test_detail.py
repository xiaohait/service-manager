"""详情面板与日志区冒烟测试（DESIGN.md §5.4 / §4.6 / §9.1）。"""
from __future__ import annotations

import time

import pytest

import service_manager.detail_dialog as dd_mod
import service_manager.widgets.logview as lv_mod
from service_manager.core.scanner import ServiceInfo
from service_manager.detail_dialog import (
    DetailDialog,
    _fmt_bytes,
    _fmt_duration,
    _fmt_ts,
    _zh,
)
from service_manager.widgets.logview import LogView


def make_info(**kw) -> ServiceInfo:
    base = dict(scope="user", unit="dsh-web.service", description="DSH Web",
                load_state="loaded", active_state="active", sub_state="running")
    base.update(kw)
    return ServiceInfo(**base)


# ---- 格式化辅助 ----


def test_zh_mapping():
    assert _zh("active") == "运行中"
    assert _zh("failed") == "失败"
    assert _zh("masked") == "已屏蔽"
    assert _zh("weird-state") == "weird-state"  # 未知状态原样显示


def test_fmt_ts():
    assert _fmt_ts(0) == "—"
    ts = int(time.time() * 1_000_000) - 3600 * 1_000_000  # 1 小时前
    s = _fmt_ts(ts)
    assert "-" in s and ":" in s


def test_fmt_duration():
    assert _fmt_duration(45) == "45 秒"
    assert _fmt_duration(125) == "2 分 5 秒"
    assert _fmt_duration(3700) == "1 小时 1 分"
    assert _fmt_duration(90000) == "1 天 1 小时"


def test_fmt_bytes():
    assert _fmt_bytes(0) == "—"
    assert _fmt_bytes(2048) == "2.0 KB"
    assert _fmt_bytes(5 * 1024 ** 2) == "5.0 MB"
    assert _fmt_bytes(3 * 1024 ** 3) == "3.00 GB"


# ---- LogView ----


def test_logview_append_and_trim(monkeypatch):
    monkeypatch.setattr(lv_mod, "MAX_VIEW_LINES", 3)
    lv = LogView()
    for i in range(5):
        lv.append_line(f"line-{i}")
    count = lv._buffer.get_line_count()
    assert count <= 3
    text = lv._buffer.get_text(lv._buffer.get_start_iter(), lv._buffer.get_end_iter(), True)
    assert "line-4" in text  # 新行保留
    assert "line-0" not in text  # 旧行被裁剪


def test_logview_clear():
    lv = LogView()
    lv.append_line("x")
    lv.clear()
    assert lv._buffer.get_line_count() <= 1
    text = lv._buffer.get_text(lv._buffer.get_start_iter(), lv._buffer.get_end_iter(), True)
    assert text.strip() == ""


def test_logview_level_mapping():
    lv = LogView()
    assert lv.current_level() is None  # 默认「全部级别」
    idx = [i for i, (rid, _t) in enumerate(lv_mod.LEVELS) if rid == "err"][0]
    lv._level.set_active(idx)
    assert lv.current_level() == "err"


def test_logview_follow_callback():
    seen: list[bool] = []
    lv = LogView(on_follow=seen.append)
    lv._follow.set_active(True)   # 模拟用户打开跟随
    assert seen == [True]


def test_logview_level_callback():
    seen: list = []
    lv = LogView(on_level=seen.append)
    idx = [i for i, (rid, _t) in enumerate(lv_mod.LEVELS) if rid == "warning"][0]
    lv._level.set_active(idx)
    assert seen == ["warning"]


# ---- DetailDialog ----


@pytest.fixture
def no_bus(monkeypatch):
    """read_unit_properties 同步回空，避免测试触网。"""
    monkeypatch.setattr(dd_mod, "read_unit_properties", lambda s, u, cb: cb({}))


def test_detail_dialog_builds(no_bus):
    d = DetailDialog("user", "dsh-web.service", make_info(), alias="DSH 网页")
    assert d.get_title() == "服务详情：DSH 网页"
    # 两个页签
    names = [d._stack.get_child_by_name(n) for n in ("overview", "logs")]
    assert all(names)
    # 非 failed 态：重置按钮隐藏
    assert not d._btn_reset.get_visible()


def test_detail_dialog_failed_shows_reset(no_bus):
    d = DetailDialog("user", "x.service", make_info(active_state="failed", sub_state="failed"))
    assert d._btn_reset.get_visible()


def test_detail_dialog_update_refreshes(no_bus):
    d = DetailDialog("user", "x.service", make_info())
    d.update(make_info(active_state="failed", sub_state="failed", n_restarts=3))
    assert d._btn_reset.get_visible()


def test_detail_dialog_action_buttons_fire(no_bus):
    acts: list[str] = []
    d = DetailDialog("user", "x.service", make_info(), on_action=acts.append)
    d._btn_start.emit("clicked")
    d._btn_stop.emit("clicked")
    d._btn_restart.emit("clicked")
    d._btn_reset.emit("clicked")
    assert acts == ["start", "stop", "restart", "reset-failed"]


def test_detail_dialog_logs_lazy_start_and_close_cleanup(no_bus, monkeypatch):
    """日志页懒加载 + 关闭即 terminate（验收 #5）。"""
    started: list = []
    stopped: list = []

    class FakeAdapter:
        def __init__(self, scope, unit, level=None):
            self.scope = scope

        def start(self, on_line):
            started.append(self)

        def stop(self):
            stopped.append(self)

    monkeypatch.setattr(dd_mod, "LogAdapter", FakeAdapter)
    d = DetailDialog("user", "x.service", make_info())
    assert started == []  # 未打开日志页不拉子进程

    # 切到日志页 → 懒加载
    d._stack.set_visible_child_name("logs")
    assert len(started) == 1

    # 关闭 → terminate
    d._on_close_request()
    assert len(stopped) == 1
    assert d._closed is True


def test_detail_dialog_system_permission_degrade(no_bus, monkeypatch):
    """系统级无 journal 权限 → 提示而非报错（§4.6）。"""
    monkeypatch.setattr(dd_mod, "has_system_journal_access", lambda: False)
    started: list = []

    class FakeAdapter:
        def __init__(self, *a, **k):
            pass

        def start(self, on_line):
            started.append(self)

        def stop(self):
            pass

    monkeypatch.setattr(dd_mod, "LogAdapter", FakeAdapter)
    d = DetailDialog("system", "ssh.service", make_info(scope="system", unit="ssh.service"))
    d._stack.set_visible_child_name("logs")
    assert started == []  # 未拉起
    text = d._buffer_text() if hasattr(d, "_buffer_text") else None
    # 提示已写入日志区
    buf = d._logview._buffer
    t = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)
    assert "权限" in t
