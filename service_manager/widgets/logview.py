"""日志显示区（DESIGN.md §5.4 / §4.6）：工具条 + 等宽 TextView。

工具条：跟随开关 + 级别过滤（-p）+ 清空 + 复制；主体 = 等宽 TextView。
本控件只负责显示与交互；journalctl 子进程生命周期由 core/logadapter.LogAdapter
负责（详情面板管理 start/stop）。

行数上限 MAX_VIEW_LINES=2000（与 LogAdapter 环形缓冲一致），超出裁剪头部。
"""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gtk, Gdk

MAX_VIEW_LINES = 2000

# (级别 id, 显示名)；"all" → 不加 -p
LEVELS = (
    ("all", "全部级别"),
    ("emerg", "emerg"),
    ("alert", "alert"),
    ("crit", "crit"),
    ("err", "err"),
    ("warning", "warning"),
    ("notice", "notice"),
    ("info", "info"),
    ("debug", "debug"),
)


class LogView(Gtk.Box):
    """on_follow(bool)、on_level(level_id|None) 由调用方注入。"""

    def __init__(self, on_follow=None, on_level=None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._on_follow = on_follow
        self._on_level = on_level
        self._suspend = False  # 程序化同步时避免递归触发回调

        # ---- 工具条 ----
        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        toolbar.set_margin_top(6)
        toolbar.set_margin_bottom(6)
        toolbar.set_margin_start(10)
        toolbar.set_margin_end(10)

        follow_lbl = Gtk.Label(label="跟随")
        self._follow = Gtk.Switch()
        self._follow.set_valign(Gtk.Align.CENTER)
        self._follow.set_tooltip_text("持续跟随新日志（journalctl -f）")
        self._follow.connect("notify::active", self._on_follow_toggled)
        toolbar.append(follow_lbl)
        toolbar.append(self._follow)

        self._level = Gtk.ComboBoxText()
        self._level.set_tooltip_text("日志级别过滤（-p）")
        for _rid, text in LEVELS:
            self._level.append_text(text)
        self._level.set_active(0)
        self._level.connect("changed", self._on_level_changed)
        toolbar.append(self._level)

        clear_btn = Gtk.Button(label="清空")
        clear_btn.connect("clicked", lambda *_a: self.clear())
        copy_btn = Gtk.Button(label="复制")
        copy_btn.connect("clicked", lambda *_a: self.copy_all())
        toolbar.append(clear_btn)
        toolbar.append(copy_btn)
        self.append(toolbar)
        self.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        # ---- 主体 ----
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self._text = Gtk.TextView()
        self._text.set_editable(False)
        self._text.set_monospace(True)
        self._text.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._text.set_left_margin(8)
        self._text.set_right_margin(8)
        self._buffer = self._text.get_buffer()
        scroller.set_child(self._text)
        self.append(scroller)

    # ---- 外部接口 ----

    def append_line(self, line: str) -> None:
        end = self._buffer.get_end_iter()
        self._buffer.insert(end, line + "\n")
        # 环形裁剪：最多保留 MAX_VIEW_LINES 行
        count = self._buffer.get_line_count()
        if count > MAX_VIEW_LINES:
            res = self._buffer.get_iter_at_line(count - MAX_VIEW_LINES)
            # 此绑定返回 (bool, iter) 元组
            cut = res[1] if isinstance(res, tuple) else res
            self._buffer.delete(self._buffer.get_start_iter(), cut)
        # 跟随中 → 滚到底部
        if self._follow.get_active():
            self._text.scroll_to_iter(self._buffer.get_end_iter(), 0.0, False, 0.0, 1.0)

    def clear(self) -> None:
        self._buffer.set_text("")

    def set_message(self, text: str) -> None:
        """权限降级等提示：作为一行显示并禁用跟随（§4.6）。"""
        self.append_line(text)
        self._suspend = True
        self._follow.set_sensitive(False)
        self._follow.set_active(False)
        self._suspend = False

    def set_follow_active(self, active: bool) -> None:
        self._suspend = True
        self._follow.set_active(active)
        self._suspend = False

    @property
    def follow_active(self) -> bool:
        return self._follow.get_active()

    def current_level(self) -> str | None:
        idx = self._level.get_active()
        if idx < 0:
            return None
        rid = LEVELS[idx][0]
        return None if rid == "all" else rid

    def copy_all(self) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            return
        start, end = self._buffer.get_bounds()
        text = self._buffer.get_text(start, end, True)
        clipboard = Gdk.Clipboard.get_for_display(display, Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(text, -1)

    # ---- 内部 ----

    def _on_follow_toggled(self, *_args) -> None:
        if self._suspend:
            return
        if self._on_follow:
            self._on_follow(self._follow.get_active())

    def _on_level_changed(self, *_args) -> None:
        if self._suspend:
            return
        if self._on_level:
            self._on_level(self.current_level())
