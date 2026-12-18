"""服务行（DESIGN.md §5.2）— M2 操作版。

结构：prefix=状态点（pending 时旋转器）| title=别名 | subtitle=unit·描述·标签 |
suffix（自右向左）=[⋮ 菜单][自启开关][■ 停止][↻ 重启][▶ 启动][铅笔][scope 徽章]。

行级禁用规则（§5.2）：
- masked → 全部操作按钮+开关禁用，副标题加「已屏蔽」；
- static → 启动/停止/重启可用，开关禁用 + tooltip「此服务不支持 enable」；
- pending → 全部操作按钮禁用 + 状态点旋转器；
- set_row_sensitive(False) → 整行置灰（用户管理器不可用，由主窗口决定）。
菜单中的「从面板移除」不受 masked/pending 影响（管理操作而非服务操作）。

on_action(action) 动作名：start/stop/restart/enable/disable/details/details-log。
确认矩阵、pending 跟踪与 30s 超时由 ops.OperationHub 负责（§7.3）。

别名原位编辑：铅笔 → Adw.EntryRow 原位替换该行（make_alias_editor /
wire_alias_editor），回车/应用/失焦保存，Esc 取消；列表容器负责换入换出。
"""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, GLib, Gdk

from ..core.scanner import ServiceInfo
from .statusdot import StatusDot


class ServiceRow(Adw.ActionRow):
    """一个服务一行。on_alias_edit(key, alias)、on_remove(key)、on_action(action) 由容器注入。"""

    def __init__(
        self,
        info: ServiceInfo,
        alias: str | None = None,
        on_alias_edit=None,
        on_remove=None,
        on_action=None,
        on_toggle_select=None,
    ) -> None:
        super().__init__()
        self._info = info
        self._alias = (alias or "").strip() or None
        self._on_alias_edit = on_alias_edit
        self._on_remove = on_remove
        self._on_action = on_action
        self._on_toggle_select = on_toggle_select
        self._pending = False
        self._syncing_switch = False  # 程序化同步开关时避免误触 on_action

        self.set_activatable(False)
        self.set_title_lines(1)
        self.set_subtitle_lines(1)

        # M4：批量多选取舍框（最左 prefix；on_toggle_select(key, active) 由容器注入）
        self._chk = Gtk.CheckButton()
        self._chk.set_valign(Gtk.Align.CENTER)
        self._chk.set_tooltip_text("勾选以批量操作")
        self._chk.connect("toggled", self._on_select_toggled)
        self.add_prefix(self._chk)

        self._dot = StatusDot()
        self.add_prefix(self._dot)

        # ---- suffix：先加者在最右 ----
        self._menu_btn, self._menu_pop = self._make_menu()
        self.add_suffix(self._menu_btn)

        self._switch = Gtk.Switch()
        self._switch.set_valign(Gtk.Align.CENTER)
        self._switch.set_tooltip_text("自启动")
        self._switch.connect("notify::active", self._on_switch_toggled)
        self.add_suffix(self._switch)

        self._btn_stop = self._icon_btn("media-playback-stop-symbolic", "停止", "stop")
        self.add_suffix(self._btn_stop)
        self._btn_restart = self._icon_btn("view-refresh-symbolic", "重启", "restart")
        self.add_suffix(self._btn_restart)
        self._btn_start = self._icon_btn("media-playback-start-symbolic", "启动", "start")
        self.add_suffix(self._btn_start)

        self._pencil = Gtk.Button.new_from_icon_name("document-edit-symbolic")
        self._pencil.add_css_class("flat")
        self._pencil.set_tooltip_text("编辑别名")
        self._pencil.connect("clicked", self._on_pencil)
        self.add_suffix(self._pencil)

        badge = Gtk.Label()
        badge.add_css_class("scope-badge")
        badge.add_css_class(
            "scope-badge-user" if info.scope == "user" else "scope-badge-system"
        )
        badge.set_text("用户级" if info.scope == "user" else "系统级")
        self.add_suffix(badge)

        self._refresh()

    # ---- 只读属性 ----

    @property
    def key(self) -> tuple[str, str]:
        return (self._info.scope, self._info.unit)

    @property
    def selected(self) -> bool:
        return self._chk.get_active()

    def set_selected(self, value: bool) -> None:
        """程序化同步勾选状态（面板重建恢复选择时用；会触发 on_toggle_select）。"""
        if self._chk.get_active() != value:
            self._chk.set_active(value)

    def _on_select_toggled(self, chk) -> None:
        if self._on_toggle_select is not None:
            self._on_toggle_select(self.key, chk.get_active())

    @property
    def unit_name(self) -> str:
        return self._info.unit

    @property
    def info(self) -> ServiceInfo:
        return self._info

    @property
    def alias(self) -> str | None:
        return self._alias

    @property
    def title_text(self) -> str:
        return self._alias or self._info.unit

    @property
    def pending(self) -> bool:
        return self._pending

    # ---- 外部接口 ----

    def update(self, info: ServiceInfo) -> None:
        """monitor on_change：更新运行时字段与按钮/开关可用性（别名/标题不动）。"""
        self._info = info
        self._refresh_subtitle()
        self._dot.set_state(info.active_state, info.sub_state, pending=self._pending)
        self._sync_switch()
        self._apply_sensitivity()

    def set_alias(self, alias: str | None) -> None:
        self._alias = (alias or "").strip() or None
        self._refresh()

    def set_pending(self, pending: bool) -> None:
        """pending 态（§5.2）：全操作按钮禁用 + 状态点旋转器。"""
        self._pending = bool(pending)
        self._apply_sensitivity()
        self._dot.set_state(
            self._info.active_state, self._info.sub_state, pending=self._pending
        )

    def set_row_sensitive(self, sensitive: bool) -> None:
        """整行置灰（用户管理器不可用时的用户级行）。"""
        self.set_sensitive(sensitive)

    # ---- 内部 ----

    def _icon_btn(self, icon: str, tooltip: str, action: str) -> Gtk.Button:
        b = Gtk.Button.new_from_icon_name(icon)
        b.add_css_class("flat")
        b.set_tooltip_text(tooltip)
        b.connect("clicked", lambda *_a: self._fire(action))
        return b

    def _fire(self, action: str) -> None:
        if self._on_action:
            self._on_action(action)

    def _on_pencil(self, *_args) -> None:
        if self._on_alias_edit:
            self._on_alias_edit(self.key, self._alias)

    def _on_switch_toggled(self, *_args) -> None:
        if self._syncing_switch or not self._switch.get_sensitive():
            return
        self._fire("enable" if self._switch.get_active() else "disable")

    def _make_menu(self) -> tuple[Gtk.MenuButton, Gtk.Popover]:
        btn = Gtk.MenuButton()
        btn.set_icon_name("open-menu-symbolic")
        btn.add_css_class("flat")
        btn.set_tooltip_text("更多")
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(8)
        box.set_margin_end(8)
        det = Gtk.Button(label="查看状态")
        det.connect("clicked", lambda *_a: self._menu_item("details"))
        logs = Gtk.Button(label="查看日志")
        logs.connect("clicked", lambda *_a: self._menu_item("details-log"))
        rm = Gtk.Button(label="从面板移除")
        rm.add_css_class("destructive-action")
        rm.connect("clicked", self._on_remove_clicked)
        box.append(det)
        box.append(logs)
        box.append(rm)
        pop.set_child(box)
        btn.set_popover(pop)
        return btn, pop

    def _menu_item(self, action: str) -> None:
        self._menu_pop.popdown()
        GLib.idle_add(self._fire, action)

    def _on_remove_clicked(self, *_args) -> None:
        self._menu_pop.popdown()
        if self._on_remove:
            key = self.key
            # 延迟一拍：避免在按钮信号处理中拆除本行导致连锁销毁
            GLib.idle_add(self._on_remove, key)

    def _refresh(self) -> None:
        self.set_title(self.title_text)
        self._refresh_subtitle()
        self._dot.set_state(self._info.active_state, self._info.sub_state)
        self._sync_switch()
        self._apply_sensitivity()

    def _refresh_subtitle(self) -> None:
        parts: list[str] = []
        if self._alias:
            parts.append(self._info.unit)  # 标题已是别名，unit 名留在副标题便于辨认
        if self._info.description:
            parts.append(self._info.description)
        if "masked" in self._info.tags:
            parts.append("已屏蔽")
        if self._info.tags:
            others = [t for t in self._info.tags if t not in ("masked", "static")]
            if others:
                parts.append("/".join(others))
        self.set_subtitle(" · ".join(parts))

    def _sync_switch(self) -> None:
        want = bool(self._info.is_enabled)
        if self._switch.get_active() != want:
            self._syncing_switch = True
            self._switch.set_active(want)
            self._syncing_switch = False

    def _apply_sensitivity(self) -> None:
        """§5.2 行级禁用规则汇总。"""
        info = self._info
        masked = "masked" in info.tags
        static = "static" in info.tags
        blocked = self._pending or masked or info.load_state == "not-found"

        self._btn_start.set_sensitive(not blocked and info.can_start)
        self._btn_stop.set_sensitive(not blocked and info.can_stop)
        self._btn_restart.set_sensitive(not blocked)
        self._pencil.set_sensitive(not blocked)

        # 自启动开关：static 不支持 enable；masked/pending/not-found 一律禁用
        sw_ok = not blocked and not static
        self._switch.set_sensitive(sw_ok)
        if static and not blocked:
            self._switch.set_tooltip_text("此服务不支持 enable（static 单元）")
        else:
            self._switch.set_tooltip_text("自启动")
        # 注：菜单按钮（含「从面板移除」）不受 masked/pending 影响——
        # 移除是面板管理操作而非对服务的操作，masked 服务也应能移出面板。


def make_alias_editor(row: ServiceRow) -> Adw.EntryRow:
    """为行构建原位别名编辑器；调用方负责替换进列表并在结束后换回。"""
    editor = Adw.EntryRow(title="别名")
    editor.set_text(row.title_text)
    return editor


def wire_alias_editor(editor: Adw.EntryRow, on_commit, on_cancel) -> Gtk.EventControllerKey:
    """接线：回车/应用/失焦 → on_commit(text)，Esc → on_cancel。幂等（只触发一次）。

    返回所建的按键控制器（测试/调用方可直接引用）。
    """
    state = {"done": False}

    def commit(*_args) -> None:
        if state["done"]:
            return
        state["done"] = True
        on_commit(editor.get_text().strip())

    def cancel(*_args) -> None:
        if state["done"]:
            return
        state["done"] = True
        on_cancel()

    editor.connect("entry-activated", commit)
    editor.connect("apply", commit)

    def _check_focus_lost() -> bool:
        if not state["done"] and not editor.get_has_focus():
            cancel()
        return False

    def on_focus_changed(_obj, _spec) -> None:
        if state["done"] or editor.get_has_focus():
            return
        # 延迟一拍：等焦点真正落到下一个控件后再判定失焦
        GLib.idle_add(_check_focus_lost)

    editor.connect("notify::has-focus", on_focus_changed)

    kc = Gtk.EventControllerKey()

    def on_key(_ctrl, keyval, _keycode, _state) -> bool:
        if keyval == Gdk.KEY_Escape:
            cancel()
            return True
        return False

    kc.connect("key-pressed", on_key)
    editor.add_controller(kc)
    return kc
