"""详情面板（DESIGN.md §5.4）：Adw.Window + Adw.ViewStack 两页签（概览/日志）。

注：设计稿写 Adw.Dialog，但本机 libadwaita 的 Adw.Dialog 直接派生自 Gtk.Widget，
无 transient_for/close-request 等窗口 API（实测）；故采用与 M1 ScanDialog 相同
的、已通过宿主验收的 Adw.Window 模态模式。

- 概览页：StateCache 实时字段 + 按需 GetAll 补充（内存/CPU/Result/drop-in/
  ControlGroup）；monitor 推送的 update(info) 实时刷新；
- 日志页：LogView + LogAdapter（journalctl -f），首次切到日志页才拉起子进程；
  关闭面板即 terminate（验收 #5：无残留 journalctl 进程）；
- 系统级日志无 adm/systemd-journal 权限 → 显示降级提示，不报错（§4.6）；
- 底部操作：启动/停止/重启（经 on_action → OperationHub.request，同确认规则）；
  failed 态额外显示「重置失败状态」。
"""
from __future__ import annotations

import time
from datetime import datetime

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, GLib

from .core.controller import read_unit_properties
from .core.logadapter import LogAdapter, has_system_journal_access
from .core.scanner import ServiceInfo
from .widgets.logview import LogView

_STATE_ZH = {
    "active": "运行中",
    "inactive": "已停止",
    "failed": "失败",
    "activating": "启动中",
    "deactivating": "停止中",
    "reloading": "重载中",
    "enabling": "启用中",
    "disabled": "已禁用",
    "enabled": "已启用",
    "static": "静态",
    "masked": "已屏蔽",
    "not-found": "未找到",
    "loaded": "已加载",
    "unknown": "未知",
}


def _zh(state: str) -> str:
    return _STATE_ZH.get(state, state)


def _fmt_ts(ts_us: int) -> str:
    """systemd 时间戳（微秒）→ 本地时间字符串；0 返回 —。"""
    if not ts_us:
        return "—"
    try:
        return datetime.fromtimestamp(ts_us / 1_000_000).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return "—"


def _fmt_duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} 秒"
    if seconds < 3600:
        return f"{seconds // 60} 分 {seconds % 60} 秒"
    if seconds < 86400:
        return f"{seconds // 3600} 小时 {(seconds % 3600) // 60} 分"
    return f"{seconds // 86400} 天 {(seconds % 86400) // 3600} 小时"


def _fmt_bytes(n: int) -> str:
    if n <= 0:
        return "—"
    if n < 1024:
        return f"{n} B"
    if n < 1024 ** 2:
        return f"{n / 1024:.1f} KB"
    if n < 1024 ** 3:
        return f"{n / 1024 ** 2:.1f} MB"
    return f"{n / 1024 ** 3:.2f} GB"


class DetailDialog(Adw.Window):
    """scope/unit/info 来自面板行；on_action(action) 走 OperationHub.request。"""

    def __init__(
        self,
        scope: str,
        unit: str,
        info: ServiceInfo,
        alias: str | None = None,
        on_action=None,
        on_close=None,
        parent=None,
    ) -> None:
        super().__init__()
        self._scope = scope
        self._unit = unit
        self._info = info
        self._alias = alias
        self._on_action = on_action
        self._on_close = on_close
        self._adapter: LogAdapter | None = None
        self._log_level: str | None = None
        self._closed = False
        self._extra: dict = {}  # GetAll 补充字段
        self._overview_rows: list = []  # 概览页已添加的行（重建时精确移除）

        self.set_title(f"服务详情：{alias or unit}")
        self.set_default_size(680, 600)
        if parent is not None:
            self.set_transient_for(parent)
        self.connect("close-request", self._on_close_request)

        # ---- 结构 ----
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        header = Adw.HeaderBar()
        self._stack = Adw.ViewStack()
        switcher = Adw.ViewSwitcher()
        switcher.set_stack(self._stack)
        switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(switcher)
        close_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
        close_btn.add_css_class("flat")
        close_btn.set_tooltip_text("关闭")
        close_btn.connect("clicked", lambda *_a: self.close())
        header.pack_end(close_btn)
        root.append(header)

        # 概览页
        self._overview_group = Adw.PreferencesGroup()
        overview_page = Adw.PreferencesPage()
        overview_page.add(self._overview_group)
        self._stack.add_titled_with_icon(overview_page, "overview", "概览", "home-symbolic")

        # 日志页
        self._logview = LogView(
            on_follow=self._on_follow_toggled,
            on_level=self._on_level_changed,
        )
        self._stack.add_titled_with_icon(self._logview, "logs", "日志", "text-x-generic-symbolic")

        self._stack.set_vexpand(True)
        root.append(self._stack)

        # 底部操作条
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bar.set_margin_top(8)
        bar.set_margin_bottom(10)
        bar.set_margin_start(12)
        bar.set_margin_end(12)
        self._btn_start = self._op_btn("media-playback-start-symbolic", "启动", "start")
        self._btn_restart = self._op_btn("view-refresh-symbolic", "重启", "restart")
        self._btn_stop = self._op_btn("media-playback-stop-symbolic", "停止", "stop")
        self._btn_reset = Gtk.Button(label="重置失败状态")
        self._btn_reset.set_visible(False)
        self._btn_reset.connect("clicked", lambda *_a: self._fire("reset-failed"))
        bar.append(self._btn_start)
        bar.append(self._btn_restart)
        bar.append(self._btn_stop)
        bar.append(self._btn_reset)
        root.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        root.append(bar)

        # libadwaita 1.9 起 AdwWindow 禁止 gtk_window_set_child（宿主 g_error 中止）；
        # 与 ScanDialog/MainWindow 一致用 set_content。
        self.set_content(root)

        # 页签切换 → 日志页懒加载
        self._stack.connect("notify::visible-child", self._on_stack_changed)

        self._refresh_overview()
        read_unit_properties(scope, unit, self._on_extra)

    # ---- 外部接口 ----

    def update(self, info: ServiceInfo) -> None:
        """monitor 推送：StateCache 字段变化时刷新概览。"""
        self._info = info
        if not self._closed:
            self._refresh_overview()

    # ---- 内部：概览 ----

    def _row(self, title: str, value: str) -> Adw.ActionRow:
        r = Adw.ActionRow(title=title)
        r.set_subtitle(value if value else "—")
        r.set_activatable(False)
        return r

    def _add_row(self, title: str, value: str) -> None:
        r = self._row(title, value)
        self._overview_group.add(r)
        self._overview_rows.append(r)

    def _group_remove_row(self, w) -> None:
        """仅当 w 确实在本组子树内才移除（组内有内部容器，不能遍历 get_first_child）。"""
        if w is None:
            return
        p = w.get_parent()
        while p is not None and p is not self._overview_group:
            p = p.get_parent()
        if p is not self._overview_group:
            return
        try:
            self._overview_group.remove(w)
        except Exception:
            pass

    def _refresh_overview(self) -> None:
        info = self._info
        extra = self._extra
        # 重建组内行：只移除自己添加过的行（组内部容器不可 remove，遍历会死循环）
        for r in self._overview_rows:
            self._group_remove_row(r)
        self._overview_rows = []

        self._add_row("运行状态", f"{_zh(info.active_state)} / {info.sub_state}")
        self._add_row("描述", info.description or "")
        self._add_row("自启动", _zh(info.unit_file_state) if info.unit_file_state else "")
        self._add_row("主进程 PID", str(info.exec_main_pid) if info.exec_main_pid else "")
        self._add_row("启动时间", _fmt_ts(info.active_enter_ts))
        if info.active_enter_ts:
            up = time.time() - info.active_enter_ts / 1_000_000
            if up >= 0 and info.active_state == "active":
                self._add_row("已运行时长", _fmt_duration(up))
        self._add_row("自动重启次数", str(info.n_restarts))
        mem = extra.get("MemoryCurrent")
        if isinstance(mem, int) and 0 < mem < 2 ** 63:  # 排除「不可用」哨兵值 2^64-1
            self._add_row("内存占用", _fmt_bytes(mem))
        cpu = extra.get("CPUUsageNSec")
        if isinstance(cpu, int) and 0 < cpu < 2 ** 63:
            self._add_row("CPU 累计", _fmt_duration(cpu / 1e9))
        self._add_row("FragmentPath", info.fragment_path or extra.get("FragmentPath") or "")
        drops = extra.get("DropInPaths")
        if isinstance(drops, (list, tuple)) and drops:
            self._add_row("Drop-in", "、".join(str(d) for d in drops))
        cg = extra.get("ControlGroup")
        if cg:
            self._add_row("ControlGroup", str(cg))
        result = extra.get("Result")
        if result:
            self._add_row("Result", str(result))
        status_text = extra.get("StatusText")
        if status_text:
            self._add_row("StatusText", str(status_text))

        # 按钮可用性：failed 态才显示「重置失败状态」
        self._btn_reset.set_visible(info.active_state == "failed")

    def _on_extra(self, props: dict) -> None:
        if self._closed:
            return
        self._extra = props or {}
        self._refresh_overview()

    # ---- 内部：日志页 ----

    def _on_stack_changed(self, *_args) -> None:
        if self._closed:
            return
        if self._stack.get_visible_child() is self._logview:
            self._ensure_adapter()

    def _ensure_adapter(self) -> None:
        if self._adapter is not None or self._closed:
            return
        if self._scope == "system" and not has_system_journal_access():
            self._logview.set_message("无系统日志读取权限（加入 adm 或 systemd-journal 组后可用）")
            return
        adapter = LogAdapter(self._scope, self._unit, level=self._log_level)
        adapter.start(self._logview.append_line)
        self._adapter = adapter

    def _on_follow_toggled(self, active: bool) -> None:
        if active:
            self._ensure_adapter()
        elif self._adapter is not None:
            self._adapter.stop()
            self._adapter = None  # 关闭跟随 = terminate 子进程，保留已显示内容

    def _on_level_changed(self, level: str | None) -> None:
        self._log_level = level
        if self._adapter is not None:
            self._adapter.stop()
            self._adapter = None
            self._logview.clear()
            self._ensure_adapter()  # 以新级别重新拉起

    # ---- 内部：操作与关闭 ----

    def _op_btn(self, icon: str, tooltip: str, action: str) -> Gtk.Button:
        b = Gtk.Button.new_from_icon_name(icon)
        b.add_css_class("flat")
        b.set_tooltip_text(tooltip)
        b.connect("clicked", lambda *_a: self._fire(action))
        return b

    def _fire(self, action: str) -> None:
        if self._on_action:
            self._on_action(action)

    def _on_close_request(self, *_args) -> bool:
        self._shutdown()
        return False  # 允许关闭

    def _shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._adapter is not None:
            self._adapter.stop()  # 验收 #5：无残留 journalctl 进程
            self._adapter = None
        if self._on_close is not None:
            try:
                self._on_close()
            except Exception:
                pass
