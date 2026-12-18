"""控件冒烟测试：无显示环境下可构建、状态映射与编辑接线正确（DESIGN.md §9.1）。

只断言构建与逻辑，不断言渲染（渲染验收在 T10 宿主进行）。
"""
from __future__ import annotations

import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gtk, Gdk, GLib

from service_manager.core.scanner import ServiceInfo
from service_manager.widgets.servicerow import (
    ServiceRow,
    make_alias_editor,
    wire_alias_editor,
)
from service_manager.widgets.statusdot import StatusDot, dot_state


def make_info(**kw) -> ServiceInfo:
    base = dict(
        scope="user",
        unit="dsh-web.service",
        description="DeepSeek Harness Web Service",
        load_state="loaded",  # ServiceInfo 默认 not-found；测试行默认已加载
    )
    base.update(kw)
    return ServiceInfo(**base)


class TestDotState:
    def test_mapping(self):
        assert dot_state("active", "running")[0] == "status-dot-success"
        assert dot_state("activating", "starting")[0] == "status-dot-warning"
        assert dot_state("deactivating", "stop-sigterm")[0] == "status-dot-warning"
        assert dot_state("failed", "failed")[0] == "status-dot-error"
        assert dot_state("inactive", "dead")[0] == "status-dot-dim"
        assert dot_state("active", "running", pending=True)[0] == "status-dot-pending"

    def test_tooltip(self):
        assert dot_state("active", "running")[1] == "active/running"

    def test_statusdot_widget_build(self):
        d = StatusDot()
        d.set_state("active", "running")
        d.set_state("failed", "failed")
        d.set_state("active", "running", pending=True)


class TestServiceRow:
    def test_build_and_update(self):
        row = ServiceRow(make_info(), alias="DSH 网页")
        assert row.title_text == "DSH 网页"
        assert row.key == ("user", "dsh-web.service")
        row.update(make_info(active_state="failed", sub_state="failed"))
        assert row.info.active_state == "failed"

    def test_alias_clear(self):
        row = ServiceRow(make_info(), alias="x")
        row.set_alias("   ")
        assert row.title_text == "dsh-web.service"
        row.set_alias(None)
        assert row.title_text == "dsh-web.service"

    def test_subtitle_shows_unit_when_alias(self):
        row = ServiceRow(make_info(), alias="DSH 网页")
        assert "dsh-web.service" in row.get_subtitle()


class TestAliasEditor:
    def test_editor_preset_and_commit(self):
        row = ServiceRow(make_info())
        ed = make_alias_editor(row)
        assert ed.get_text() == "dsh-web.service"
        committed: list[str] = []
        wire_alias_editor(ed, committed.append, lambda: None)
        ed.set_text("新别名")
        ed.emit("entry-activated")  # 模拟回车
        assert committed == ["新别名"]
        ed.emit("entry-activated")  # 幂等：不二次触发
        assert committed == ["新别名"]

    def test_escape_cancels(self):
        row = ServiceRow(make_info())
        ed = make_alias_editor(row)
        cancelled: list[bool] = []
        kc = wire_alias_editor(ed, lambda t: None, lambda: cancelled.append(True))
        kc.emit("key-pressed", Gdk.KEY_Escape, 9, 0)  # 模拟按下 Escape
        assert cancelled == [True]

    def test_commit_once_only(self):
        row = ServiceRow(make_info())
        ed = make_alias_editor(row)
        calls: list[str] = []
        wire_alias_editor(ed, calls.append, lambda: calls.append("cancelled"))
        ed.emit("entry-activated")
        ed.emit("apply")  # 应用按钮再来一次也不重复
        assert calls == ["dsh-web.service"]


class TestServiceRowOps:
    """M2 行级操作：按钮/开关/pending/禁用规则（DESIGN.md §5.2）。"""

    @staticmethod
    def _row(actions: list, **info_kw) -> ServiceRow:
        return ServiceRow(make_info(**info_kw), on_action=actions.append)

    def test_action_buttons_fire(self):
        acts: list[str] = []
        row = self._row(acts)
        row._btn_start.emit("clicked")
        row._btn_restart.emit("clicked")
        row._btn_stop.emit("clicked")
        assert acts == ["start", "restart", "stop"]

    def test_switch_fires_enable_disable(self):
        acts: list[str] = []
        row = self._row(acts)
        row._switch.set_active(True)   # 用户打开 → enable
        row._switch.set_active(False)  # 用户关闭 → disable
        assert acts == ["enable", "disable"]

    def test_programmatic_switch_sync_does_not_fire(self):
        acts: list[str] = []
        row = self._row(acts, is_enabled=False)
        row.update(make_info(is_enabled=True))  # monitor 推送 → 只同步不触发
        assert row._switch.get_active() is True
        assert acts == []

    def test_masked_disables_actions_and_shows_tag(self):
        acts: list[str] = []
        row = self._row(acts, tags=("masked",))
        assert not row._btn_start.get_sensitive()
        assert not row._btn_stop.get_sensitive()
        assert not row._btn_restart.get_sensitive()
        assert not row._switch.get_sensitive()
        assert "已屏蔽" in row.get_subtitle()

    def test_static_switch_disabled_with_tooltip(self):
        row = self._row([], tags=("static",))
        assert row._btn_start.get_sensitive()   # 启停重启仍可用
        assert row._btn_stop.get_sensitive()
        assert not row._switch.get_sensitive()  # 开关禁用
        assert "enable" in (row._switch.get_tooltip_text() or "")

    def test_pending_disables_and_marks(self):
        row = self._row([])
        row.set_pending(True)
        assert row.pending is True
        assert not row._btn_start.get_sensitive()
        assert not row._switch.get_sensitive()
        row.set_pending(False)
        assert row._btn_start.get_sensitive()

    def test_not_found_blocked(self):
        row = self._row([], load_state="not-found")
        assert not row._btn_start.get_sensitive()
        assert not row._switch.get_sensitive()

    def test_set_row_sensitive(self):
        row = self._row([])
        row.set_row_sensitive(False)
        assert row.get_sensitive() is False
        row.set_row_sensitive(True)
        assert row.get_sensitive() is True

    def test_menu_details_item_fires(self):
        acts: list[str] = []
        row = self._row(acts)
        # 找到 popover 里第一个按钮（查看状态）
        box = row._menu_pop.get_child()
        first = box.get_first_child()
        first.emit("clicked")
        # _menu_item 用 idle_add 派发；默认上下文可能被其他测试遗留的
        # monitor/idle 源占用，固定次数迭代会饥饿（曾因此闪断）——
        # 改用墙钟截止，正常毫秒级完成，最坏 3 秒
        ctx = GLib.MainContext.default()
        deadline = time.monotonic() + 3.0
        while not acts and time.monotonic() < deadline:
            ctx.iteration(False)
        assert acts == ["details"]

    def test_update_reflects_can_start_stop(self):
        row = self._row([])
        row.update(make_info(can_start=False, can_stop=False))
        assert not row._btn_start.get_sensitive()
        assert not row._btn_stop.get_sensitive()
        assert row._btn_restart.get_sensitive()  # 重启不受 CanStart/CanStop 限制
