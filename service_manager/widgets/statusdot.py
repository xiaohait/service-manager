"""状态点（DESIGN.md §5.2、附录 C）：彩色圆点 + pending 旋转器。

颜色类名（status-dot-success/warning/error/dim/pending）由 app 级 CSS
（app.py 内嵌 CSS provider）映射到 libadwaita 语义色变量。
"""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

_STATE_CLASSES = (
    "status-dot-success",
    "status-dot-warning",
    "status-dot-error",
    "status-dot-dim",
    "status-dot-pending",
)


def dot_state(active_state: str, sub_state: str, pending: bool = False) -> tuple[str, str]:
    """(css 类名, tooltip)。附录 C 映射；M1 无 pending（M2 job 态），此处预留。"""
    if pending:
        return "status-dot-pending", "任务执行中…"
    tip = f"{active_state}/{sub_state}" if sub_state else active_state
    if active_state == "failed":
        return "status-dot-error", tip
    if active_state in ("activating", "deactivating", "reloading"):
        return "status-dot-warning", tip
    if active_state == "active":
        return "status-dot-success", tip
    return "status-dot-dim", tip


class StatusDot(Gtk.Box):
    """状态点控件：● 字符 + pending 旋转器（互斥显示）。"""

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.set_valign(Gtk.Align.CENTER)
        self._dot = Gtk.Label(label="●")
        self._dot.add_css_class("status-dot")
        self._spinner = Gtk.Spinner()
        self._spinner.set_size_request(14, 14)
        self._spinner.set_visible(False)
        self.append(self._dot)
        self.append(self._spinner)

    def set_state(self, active_state: str, sub_state: str, pending: bool = False) -> None:
        css, tip = dot_state(active_state, sub_state, pending)
        for cls in _STATE_CLASSES:
            if cls != css:
                self._dot.remove_css_class(cls)
        self._dot.add_css_class(css)
        self.set_tooltip_text(tip)
        if pending:
            self._dot.set_visible(False)
            self._spinner.set_visible(True)
            self._spinner.start()
        else:
            self._spinner.stop()
            self._spinner.set_visible(False)
            self._dot.set_visible(True)
