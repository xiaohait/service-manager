"""主窗口（DESIGN.md §5.1/§5.2/§5.4）：管理面板 + 搜索 + 空状态 + M2 操作接线。

M1：行显示、搜索过滤、别名原位编辑、从面板移除、扫描对话框、monitor 实时刷新。
M2：启停/重启/自启动经 OperationHub（确认矩阵/pending/超时/提示）；
    行菜单「查看状态/查看日志」→ DetailDialog；monitor on_job → hub；
    on_status → 行敏感性（管理器不可用时对应行置灰）。
托盘、主题切换在 M3（§8）。
"""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, GLib

from . import __version__
from .core import selfstart
from .core.config import AppConfig, ConfigStore, PanelEntry
from .core.monitor import Monitor
from .core.scanner import Scanner, ServiceInfo
from .detail_dialog import DetailDialog
from .ops import OperationHub
from .scan_dialog import ScanDialog
from .widgets.servicerow import ServiceRow, make_alias_editor, wire_alias_editor


class MainWindow(Adw.ApplicationWindow):
    def __init__(
        self,
        application: Adw.Application,
        store: ConfigStore,
        cfg: AppConfig,
        scanner: Scanner,
        monitor: Monitor,
        controller=None,
    ) -> None:
        super().__init__(application=application)
        self._app = application
        self._store = store
        self._cfg = cfg
        self._scanner = scanner
        self._monitor = monitor
        self._controller = controller
        self._rows: dict[tuple[str, str], ServiceRow] = {}
        self._editing: set[tuple[str, str]] = set()
        self._editor_widget: Adw.EntryRow | None = None
        self._detail_dialog: DetailDialog | None = None
        self._detail_key: tuple[str, str] | None = None
        self._bus_ok: dict[str, bool | None] = {"system": None, "user": None}
        # 操作中枢（§4.2/§7.3）：确认矩阵、pending、30s 超时、结果提示
        self._hub = OperationHub(
            controller=controller,
            cfg=cfg,
            toast=self._toast,
            name_getter=self._display_name,
            parent_getter=lambda: self,
        )

        self.set_default_size(780, 620)
        self.set_title("系统服务管理器")

        # ---- ToolbarView + HeaderBar ----
        header = Adw.HeaderBar()
        title_lbl = Gtk.Label(label="系统服务管理器")
        title_lbl.add_css_class("title")
        header.pack_start(title_lbl)
        self._search = Gtk.Entry()
        self._search.set_placeholder_text("搜索服务…")
        self._search.set_width_chars(22)
        self._search.connect("changed", lambda *_: self._apply_search())
        header.set_title_widget(self._search)

        scan_btn = Gtk.Button(label="扫描服务")
        scan_btn.add_css_class("suggested-action")
        scan_btn.connect("clicked", lambda *_: self.open_scan_dialog())
        header.pack_end(scan_btn)

        menu_btn = Gtk.MenuButton()
        menu_btn.set_icon_name("open-menu-symbolic")
        menu_btn.set_tooltip_text("菜单")
        pop = Gtk.Popover()
        mbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        mbox.set_margin_top(6)
        mbox.set_margin_bottom(6)
        mbox.set_margin_start(8)
        mbox.set_margin_end(8)

        # M3：主题三档切换（§5.6；当前档高亮，apply_theme 后同步）
        theme_lbl = Gtk.Label(label="主题", xalign=0.0)
        theme_lbl.add_css_class("dim-label")
        theme_lbl.add_css_class("caption")
        mbox.append(theme_lbl)
        tbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._theme_btns: dict[str, Gtk.Button] = {}
        for tid, tlabel in (("auto", "跟随系统"), ("light", "亮色"), ("dark", "暗色")):
            b = Gtk.Button(label=tlabel)
            b.set_hexpand(True)
            b.connect(
                "clicked",
                lambda *_a, t=tid: (pop.popdown(), self._app.apply_theme(t)),
            )
            self._theme_btns[tid] = b
            tbox.append(b)
        mbox.append(tbox)
        self._sync_theme_buttons()

        # M4：开机自启与启动行为（§4.7）
        self._selfstart_btn = Gtk.Button(label="安装开机自启")
        self._selfstart_btn.connect(
            "clicked", lambda *_: (pop.popdown(), self._app.toggle_selfstart())
        )
        mbox.append(self._selfstart_btn)

        self._start_hidden_chk = Gtk.CheckButton(label="启动时最小化到托盘")
        self._start_hidden_chk.set_active(
            bool(self._cfg.selfstart.get("start_hidden"))
        )
        self._start_hidden_chk.connect(
            "toggled", lambda chk: self._app.set_start_hidden(chk.get_active())
        )
        mbox.append(self._start_hidden_chk)
        self._sync_selfstart_menu()

        # M3：配置导入导出（§8 M3）
        exp_btn = Gtk.Button(label="导出配置…")
        exp_btn.connect(
            "clicked", lambda *_: (pop.popdown(), self._app.export_config(self))
        )
        mbox.append(exp_btn)
        imp_btn = Gtk.Button(label="导入配置…")
        imp_btn.connect(
            "clicked", lambda *_: (pop.popdown(), self._app.import_config(self))
        )
        mbox.append(imp_btn)

        about_btn = Gtk.Button(label="关于")
        about_btn.connect("clicked", lambda *_: (pop.popdown(), self._show_about()))
        mbox.append(about_btn)
        pop.set_child(mbox)
        menu_btn.set_popover(pop)
        header.pack_end(menu_btn)

        # M3：关窗 → 最小化到托盘（§5.5）；托盘「退出」才真正退出
        self.connect("close-request", self._on_close_request)

        # ---- 内容区：面板分组 + 空状态 ----
        self._page = Adw.PreferencesPage()
        self._group = Adw.PreferencesGroup(title="已管理的服务")
        self._page.add(self._group)

        self._empty = Adw.StatusPage()
        self._empty.set_icon_name("computer-symbolic")
        self._empty.set_title("还没有管理任何服务")
        self._empty.set_description("点击右上角「扫描服务」，发现系统级与用户级服务并勾选添加到面板")
        empty_btn = Gtk.Button(label="扫描并添加")
        empty_btn.add_css_class("suggested-action")
        empty_btn.connect("clicked", lambda *_: self.open_scan_dialog())
        self._empty.set_child(empty_btn)

        # ---- M4：批量操作栏（§7.1；有选中项时可见）----
        self._selected: set[tuple[str, str]] = set()
        self._batch_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._batch_bar.set_margin_start(12)
        self._batch_bar.set_margin_end(12)
        self._batch_bar.set_margin_top(6)
        self._batch_bar.set_margin_bottom(6)
        self._batch_label = Gtk.Label(label="已选 0 项")
        self._batch_label.add_css_class("dim-label")
        self._batch_bar.append(self._batch_label)
        _spacer = Gtk.Box()
        _spacer.set_hexpand(True)
        self._batch_bar.append(_spacer)
        _b_stop = Gtk.Button(label="批量停止")
        _b_stop.connect(
            "clicked", lambda *_: self._hub.batch_request("stop", sorted(self._selected))
        )
        self._batch_bar.append(_b_stop)
        _b_start = Gtk.Button(label="批量启动")
        _b_start.connect(
            "clicked", lambda *_: self._hub.batch_request("start", sorted(self._selected))
        )
        self._batch_bar.append(_b_start)
        _b_clear = Gtk.Button(label="清除选择")
        _b_clear.connect("clicked", lambda *_: self._clear_selection())
        self._batch_bar.append(_b_clear)
        self._batch_bar.set_visible(False)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.append(self._batch_bar)
        body.append(self._page)
        body.append(self._empty)

        self._toast_overlay = Adw.ToastOverlay()
        self._toast_overlay.set_child(body)

        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(header)
        toolbar.set_content(self._toast_overlay)
        self.set_content(toolbar)

        # ---- monitor 回调（主线程：monitor 内部经 idle_add 批量派发）----
        self._monitor.on_change = self._on_unit_change

        self.rebuild_panel()

    # ---- 面板 ----

    def rebuild_panel(self) -> None:
        """按 config 重建面板行（添加/移除/扫描后调用）。"""
        self._editing.clear()
        editor, self._editor_widget = self._editor_widget, None
        self._group_remove_if_child(editor)
        for row in list(self._rows.values()):
            self._group_remove_if_child(row)
        self._rows.clear()
        # M4：面板外条目的选择剪除；重建后恢复勾选状态
        self._selected &= {e.key() for e in self._cfg.panel}
        for entry in self._cfg.panel:
            row = self._make_row(entry)
            self._rows[entry.key()] = row
            self._hub.register_row(entry.key(), row)
            if entry.key() in self._selected:
                row.set_selected(True)  # 触发 _on_row_select（幂等）
            if self._hub.is_pending(entry.key()):
                row.set_pending(True)  # 重建期间 job 仍在跑：恢复 spinner
            self._group.add(row)
        self._update_panel_state()
        self._monitor.set_watched({e.key() for e in self._cfg.panel})
        self._apply_search()
        self._tray_refresh()
        self._update_batch_bar()

    def _make_row(self, entry: PanelEntry) -> ServiceRow:
        info = self._monitor.peek(entry.scope, entry.unit) or ServiceInfo(
            scope=entry.scope, unit=entry.unit
        )
        key = entry.key()
        return ServiceRow(
            info,
            alias=entry.alias,
            on_alias_edit=self._begin_alias_edit,
            on_remove=self._remove_entry,
            on_action=lambda action, key=key: self._on_row_action(key, action),
            on_toggle_select=self._on_row_select,
        )

    # ---- M4：批量多选 ----

    def _on_row_select(self, key: tuple[str, str], active: bool) -> None:
        if active:
            self._selected.add(key)
        else:
            self._selected.discard(key)
        self._update_batch_bar()

    def _update_batch_bar(self) -> None:
        n = len(self._selected)
        self._batch_bar.set_visible(n > 0)
        self._batch_label.set_label(f"已选 {n} 项")

    def _clear_selection(self) -> None:
        self._selected.clear()
        for row in self._rows.values():
            row.set_selected(False)
        self._update_batch_bar()

    def _display_name(self, scope: str, unit: str) -> str:
        entry = self._cfg.find(scope, unit)
        return (entry.alias if entry and entry.alias else None) or unit

    def _on_row_action(self, key: tuple[str, str], action: str) -> None:
        """行 on_action 入口：操作类走 hub，详情类开面板。"""
        scope, unit = key
        if action == "details":
            self._open_details(key)
        elif action == "details-log":
            self._open_details(key, log_tab=True)
        else:
            self._hub.request(scope, unit, action)

    def _open_details(self, key: tuple[str, str], log_tab: bool = False) -> None:
        scope, unit = key
        info = self._monitor.peek(scope, unit) or ServiceInfo(scope=scope, unit=unit)
        entry = self._cfg.find(scope, unit)
        if (
            self._detail_dialog is not None
            and self._detail_key == key
            and not self._detail_dialog._closed
        ):
            self._detail_dialog.present()
            return
        self._close_details()
        dlg = DetailDialog(
            scope,
            unit,
            info,
            alias=entry.alias if entry else None,
            on_action=lambda action, key=key: self._on_row_action(key, action),
            on_close=self._on_detail_closed,
            parent=self,
        )
        self._detail_dialog = dlg
        self._detail_key = key
        dlg.present()
        if log_tab:
            dlg._stack.set_visible_child_name("logs")

    def _on_detail_closed(self) -> None:
        self._detail_dialog = None
        self._detail_key = None

    def _close_details(self) -> None:
        dlg = self._detail_dialog
        if dlg is not None and not dlg._closed:
            dlg.close()  # 触发 close-request → _shutdown → on_close
        self._on_detail_closed()

    def _on_monitor_status(self, st: dict) -> None:
        """monitor on_status：连接变化 → 行敏感性 + 一次性提示。"""
        scope = st.get("scope")
        ok = bool(st.get("ok"))
        prev = self._bus_ok.get(scope)
        self._bus_ok[scope] = ok
        for key, row in self._rows.items():
            if key[0] == scope:
                row.set_row_sensitive(ok)
        scope_zh = "系统管理器" if scope == "system" else "用户管理器"
        if prev is not False and not ok:
            self._toast(f"{scope_zh}连接失败：{st.get('error') or '未知错误'}", error=True)
        elif prev is False and ok:
            self._toast(f"{scope_zh}连接已恢复")

    def _update_panel_state(self) -> None:
        n = len(self._cfg.panel)
        self._group.set_title(f"已管理的服务（{n}）")
        self._page.set_visible(n > 0)
        self._empty.set_visible(n == 0)

    # ---- monitor 回调 ----

    def _on_unit_change(self, info: ServiceInfo) -> None:
        self._tray_refresh()
        row = self._rows.get(info.key)
        if row is not None:
            row.update(info)
        dlg = self._detail_dialog
        if dlg is not None and not dlg._closed and self._detail_key == info.key:
            dlg.update(info)

    # ---- 别名原位编辑（EntryRow 换入换出）----

    def _begin_alias_edit(self, key, _current_alias) -> None:
        if key in self._editing or key not in self._rows:
            return
        # 延迟一拍：避免在铅笔按钮 clicked 信号处理中改组内子件
        GLib.idle_add(self._do_begin_alias_edit, key)

    def _do_begin_alias_edit(self, key) -> bool:
        # 若另一行正在编辑，先取消它（避免两次重建竞态）
        for old_key in list(self._editing):
            if old_key != key:
                self._finish_alias_edit(old_key, None)
        row = self._rows.get(key)
        if row is None:
            return False
        editor = make_alias_editor(row)
        self._editing.add(key)
        self._rebuild_rows_with_editor(editor)
        wire_alias_editor(
            editor,
            lambda text: self._finish_alias_edit(key, text),
            lambda: self._finish_alias_edit(key, None),
        )

        def try_focus() -> bool:
            # 窗口未 realize 时 grab_focus 会失败，逐帧重试直到成功
            return not editor.grab_focus()

        GLib.idle_add(try_focus)
        return False

    def _finish_alias_edit(self, key, text: str | None) -> None:
        """结束一次别名编辑：text 非 None 则写 config 并刷新行标题。"""
        if key not in self._editing:
            return
        self._editing.discard(key)
        row = self._rows.get(key)
        if text is not None and row is not None:
            self._cfg.set_alias(key[0], key[1], text)
            row.set_alias(text)
            self._save_config()
        self._rebuild_rows_with_editor(None)

    def _group_remove_if_child(self, w) -> None:
        """仅当 w 确实在本组子树内时才移除（行挂在组内部 ListBox 里）。

        对非子件调 group.remove 会触发 Adwaita-CRITICAL 告警，故先向上确认归属。
        """
        if w is None:
            return
        p = w.get_parent()
        while p is not None and p is not self._group:
            p = p.get_parent()
        if p is not self._group:
            return
        try:
            self._group.remove(w)
        except Exception:
            pass

    def _rebuild_rows_with_editor(self, editor: Adw.EntryRow | None) -> None:
        """按面板顺序重建组内子件；editor 非 None 时替换其对应行（保持位置）。

        只用已验证的 add/remove——AdwPreferencesGroup 没有行级 insert API，
        且行在内部 ListBox 里，通用 insert_after 会触发 GTK 断言失败。
        """
        editing_key = (
            next(iter(self._editing), None)
            if editor is not None and self._editing
            else None
        )
        for row in list(self._rows.values()):
            self._group_remove_if_child(row)
        self._group_remove_if_child(self._editor_widget)
        self._editor_widget = editor
        for entry in self._cfg.panel:
            key = entry.key()
            if editor is not None and key == editing_key:
                self._group.add(editor)
            else:
                row = self._rows.get(key)
                if row is not None:
                    self._group.add(row)

    # ---- 移除 ----

    def _remove_entry(self, key) -> None:
        scope, unit = key
        if self._cfg.remove_from_panel(scope, unit):
            self._save_config()
            if self._detail_key == key:
                self._close_details()
            self._hub.unregister_row(key)
            self.rebuild_panel()

    # ---- 扫描对话框 ----

    def open_scan_dialog(self) -> None:
        dialog = ScanDialog(
            parent=self,
            scanner=self._scanner,
            added_keys={e.key() for e in self._cfg.panel},
            on_add=self._on_scan_add,
        )
        dialog.present()

    def _on_scan_add(self, keys: list[tuple[str, str]]) -> int:
        n = 0
        for scope, unit in keys:
            try:
                if self._cfg.add_to_panel(scope, unit):
                    n += 1
            except ValueError:
                continue  # 非法 unit 名：跳过（扫描器已过滤，兜底）
        if n:
            self._save_config()
            self.rebuild_panel()
            self._toast(f"已添加 {n} 个服务到管理面板")
        return n

    # ---- 搜索 ----

    def _apply_search(self) -> None:
        q = self._search.get_text().strip().lower()
        for row in self._rows.values():
            if not q:
                row.set_visible(True)
                continue
            info = row.info
            hay = " ".join(
                filter(None, [row.title_text, info.unit, info.description])
            ).lower()
            row.set_visible(q in hay)

    # ---- 杂项 ----

    def _save_config(self) -> None:
        try:
            self._store.save(self._cfg)
        except OSError as exc:
            self._toast(f"保存配置失败：{exc}", error=True)

    def _toast(self, text: str, error: bool = False) -> None:
        toast = Adw.Toast(title=text)  # 属性名是 title（label 不存在，宿主 14:27 崩溃回归）
        # 注：Adw.Toast 是 GObject 而非 widget，无 add_css_class；libadwaita 无错误
        # 样式钩子，error 仅靠文案区分（原 add_css_class("error") 是必崩的死代码）。
        self._toast_overlay.add_toast(toast)

    def _show_about(self) -> None:
        dlg = Adw.AlertDialog(heading="关于 系统服务管理器")
        dlg.set_body(
            f"管理系统级与用户级 systemd 服务\n版本 {__version__}"
        )
        dlg.add_response("close", "关闭")
        dlg.set_default_response("close")
        dlg.present(self)

    # ---- M3：托盘 / 主题 ----

    def _on_close_request(self, *_a) -> bool:
        """托盘可用时拦截关闭 → 隐藏（进程存活）；无托盘按默认关闭（应用退出）。"""
        if getattr(self._app, "tray", None) is not None:
            self.hide()
            return True  # 阻断默认关闭（§5.5：只有托盘「退出」才真正退出）
        return False

    def _sync_theme_buttons(self) -> None:
        """高亮当前主题档按钮（app.apply_theme 后调用）。"""
        cur = getattr(self._cfg, "theme", "auto")
        for tid, b in getattr(self, "_theme_btns", {}).items():
            if tid == cur:
                b.add_css_class("suggested-action")
            else:
                b.remove_css_class("suggested-action")

    def _sync_selfstart_menu(self) -> None:
        """同步开机自启菜单项与实际文件状态（M4，toggle_selfstart 后调用）。"""
        btn = getattr(self, "_selfstart_btn", None)
        if btn is not None:
            installed = selfstart.is_installed()
            btn.set_label("取消开机自启" if installed else "安装开机自启")
        chk = getattr(self, "_start_hidden_chk", None)
        if chk is not None:
            want = bool(getattr(self._cfg, "selfstart", {}).get("start_hidden"))
            if chk.get_active() != want:
                chk.set_active(want)

    def _tray_refresh(self) -> None:
        """通知应用层刷新托盘菜单（无托盘时 no-op；应用层自带防抖）。"""
        refresh = getattr(self._app, "tray_refresh", None)
        if callable(refresh):
            refresh()
