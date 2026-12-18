"""扫描对话框（DESIGN.md §5.3）：发现的服务清单 + 勾选添加。

- Adw.Window（模态）+ 顶栏（搜索 / 重新扫描 / 关闭）
- 两个分组：用户级在前、系统级在后（§5.3 顺序）
- 硬屏蔽命中行整行 insensitive + 「核心服务」标签（验收 #2：可见、灰置、无法勾选）
- 已添加行：复选框勾选且禁用 + 「已添加」标签
- 某 scope 不可用 → 分组内降级提示（§4.1）
- 「添加所选（N）」回调 on_add(keys)；对话框保持打开可继续追加
- 扫描在工作线程执行，结果经 idle_add 回主线程（§3.3）
"""
from __future__ import annotations

import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, GLib

from .core.scanner import Scanner, ServiceInfo

_TAG_LABELS = {"masked": "已屏蔽", "static": "静态", "broken": "缺失"}


class ScanDialog(Adw.Window):
    """发现的服务清单。on_add(keys: list[(scope, unit)]) 由调用方注入。"""

    def __init__(
        self,
        parent: Adw.ApplicationWindow,
        scanner: Scanner,
        added_keys: set[tuple[str, str]],
        on_add,
    ) -> None:
        super().__init__()
        self._scanner = scanner
        self._added = set(added_keys)
        self._on_add = on_add
        self._infos: dict[tuple[str, str], ServiceInfo] = {}
        self._checks: dict[tuple[str, str], Gtk.CheckButton] = {}
        self._rows: dict[tuple[str, str], Adw.ActionRow] = {}
        self._group_rows: dict[object, list] = {}

        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_default_size(760, 640)
        self.set_title("发现的服务")

        # ---- 顶栏：标题 + 搜索 + 重新扫描 ----
        header = Adw.HeaderBar()
        title_lbl = Gtk.Label(label="发现的服务")
        title_lbl.add_css_class("title")
        header.pack_start(title_lbl)
        self._search = Gtk.Entry()
        self._search.set_placeholder_text("搜索服务…")
        self._search.set_width_chars(24)
        self._search.connect("changed", lambda *_: self._apply_search())
        header.set_title_widget(self._search)
        rescan = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        rescan.set_tooltip_text("重新扫描")
        rescan.connect("clicked", lambda *_: self.scan())
        header.pack_end(rescan)

        # ---- 内容：用户级 / 系统级两个分组 ----
        self._page = Adw.PreferencesPage()
        self._user_group = Adw.PreferencesGroup(title="用户级服务")
        self._sys_group = Adw.PreferencesGroup(title="系统级服务")
        self._page.add(self._user_group)
        self._page.add(self._sys_group)

        # ---- 底部操作条 ----
        bottom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bottom.set_margin_start(12)
        bottom.set_margin_end(12)
        bottom.set_margin_top(8)
        bottom.set_margin_bottom(10)
        self._count_label = Gtk.Label(label="添加所选（0）")
        self._count_label.set_hexpand(True)
        self._count_label.set_halign(Gtk.Align.START)
        bottom.append(self._count_label)
        self._add_btn = Gtk.Button(label="添加所选")
        self._add_btn.add_css_class("suggested-action")
        self._add_btn.connect("clicked", self._on_add_clicked)
        bottom.append(self._add_btn)
        close_btn = Gtk.Button(label="关闭")
        close_btn.connect("clicked", lambda *_: self.close())
        bottom.append(close_btn)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.append(self._page)
        body.append(bottom)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(header)
        toolbar.set_content(body)
        self.set_content(toolbar)

        self.scan()  # 打开即扫描（工作线程）

    # ---- 扫描 ----

    def scan(self) -> None:
        """(重)扫描：分组先显示占位，后台线程取数后回主线程填充。"""
        for group, label in ((self._user_group, "用户级"), (self._sys_group, "系统级")):
            self._clear_group(group)
            group.set_title(f"{label}服务")
            row = Adw.ActionRow(title="扫描中…")
            row.set_sensitive(False)
            group.add(row)
            self._group_rows.setdefault(group, []).append(row)
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self) -> None:
        try:
            infos, status = self._scanner.scan()
        except Exception as exc:  # 兜底：扫描不应抛错，仍保证 UI 有反馈
            infos, status = [], {
                "system_ok": False, "user_ok": False,
                "system_error": str(exc)[:200], "user_error": str(exc)[:200],
            }
        GLib.idle_add(self._populate, infos, status)

    def _populate(self, infos: list, status: dict) -> bool:
        self._infos = {i.key: i for i in infos}
        for group, scope, ok, err in (
            (self._user_group, "user", status.get("user_ok"), status.get("user_error")),
            (self._sys_group, "system", status.get("system_ok"), status.get("system_error")),
        ):
            label = "用户级" if scope == "user" else "系统级"
            self._clear_group(group)
            if not ok:
                hint = Adw.ActionRow(title=f"{label}服务不可用")
                hint.set_subtitle(err or "")
                hint.set_sensitive(False)
                group.add(hint)
                self._group_rows.setdefault(group, []).append(hint)
                continue
            items = [i for i in infos if i.scope == scope]
            group.set_title(f"{label}服务（{len(items)}）")
            for info in items:
                group.add(self._make_row(group, info))
        self._apply_search()
        self._update_count()
        return False

    def _clear_group(self, group) -> None:
        for row in self._group_rows.pop(group, []):
            try:
                group.remove(row)
            except Exception:
                pass

    def _make_row(self, group, info: ServiceInfo) -> Adw.ActionRow:
        row = Adw.ActionRow()
        row.set_title(info.unit)
        parts: list[str] = []
        if info.description:
            parts.append(info.description)
        if info.blocked:
            parts.append("核心服务")
        for t in info.tags:
            if t in _TAG_LABELS:
                parts.append(_TAG_LABELS[t])
        row.set_subtitle(" · ".join(parts))

        key = info.key
        self._rows[key] = row
        self._group_rows.setdefault(group, []).append(row)

        if info.blocked:
            # 验收 #2：可见、灰置、无法勾选
            chk = Gtk.CheckButton()
            chk.set_sensitive(False)
            row.add_suffix(chk)
            row.set_sensitive(False)
        elif key in self._added:
            lbl = Gtk.Label()
            lbl.add_css_class("dim-label")
            lbl.set_text("已添加")
            row.add_suffix(lbl)
            chk = Gtk.CheckButton()
            chk.set_active(True)
            chk.set_sensitive(False)
            row.add_suffix(chk)
        else:
            chk = Gtk.CheckButton()
            chk.connect("toggled", lambda *_: self._update_count())
            row.add_suffix(chk)
            self._checks[key] = chk
        return row

    # ---- 搜索过滤 ----

    def _apply_search(self) -> None:
        q = self._search.get_text().strip().lower()
        for key, row in self._rows.items():
            if not q:
                row.set_visible(True)
                continue
            info = self._infos.get(key)
            hay = (info.unit + " " + (info.description or "")) if info else key[1]
            row.set_visible(q in hay.lower())

    # ---- 添加 ----

    def _update_count(self) -> None:
        n = sum(1 for c in self._checks.values() if c.get_active())
        self._count_label.set_text(f"添加所选（{n}）")
        self._add_btn.set_sensitive(n > 0)

    def _on_add_clicked(self, *_args) -> None:
        keys = [k for k, c in self._checks.items() if c.get_active()]
        if not keys:
            return
        self._on_add(keys)
        for k in keys:
            self._added.add(k)
            chk = self._checks.pop(k)
            chk.set_active(True)
            chk.set_sensitive(False)
            row = self._rows.get(k)
            if row is not None:
                lbl = Gtk.Label()
                lbl.add_css_class("dim-label")
                lbl.set_text("已添加")
                row.add_suffix(lbl)
        self._update_count()
