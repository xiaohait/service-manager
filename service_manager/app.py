"""应用入口（DESIGN.md §3.5、§6.3）。

职责：Adw.Application 生命周期、配置加载、模块接线（scanner/monitor/controller/
notifier/hub/window）、CSS 加载、主题应用、退出清理。
"""
from __future__ import annotations

import json
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gio, Gtk

from . import __app_id__, __version__
from .core.audit import AuditLog
from .core import tray as tray_mod
from .core.config import (
    ConfigError,
    ConfigStore,
    ConfigVersionTooNew,
    cfg_to_dict,
    parse_config_text,
)
from .core.controller import Controller
from .core.monitor import Monitor
from .core import selfstart
from .core.notifier import Notifier
from .core.scanner import Scanner
from .core.tray import TrayController
from .main_window import MainWindow

# 状态点与 scope 徽章的着色（语义色变量由 libadwaita 提供；
# 每条先给硬编码兜底再引用主题变量——变量缺失时 GTK 跳过该声明，回落到兜底值）
CSS = """
.status-dot {
  font-size: 12px;
  margin-right: 2px;
}
.status-dot-success { color: #26a269; color: @success_color; }
.status-dot-warning { color: #e5a50a; color: @warning_color; }
.status-dot-error   { color: #c01c28; color: @error_color; }
.status-dot-dim     { opacity: 0.45; }

.scope-badge {
  font-size: 10px;
  border-radius: 999px;
  padding: 1px 8px;
  margin-right: 4px;
}
.scope-badge-user {
  background-color: alpha(@accent_color, 0.15);
  color: @accent_color;
}
.scope-badge-system {
  background-color: alpha(@warning_color, 0.18);
  color: @warning_color;
}
"""

_SCHEME = {
    "auto": Adw.ColorScheme.DEFAULT,
    "light": Adw.ColorScheme.FORCE_LIGHT,
    "dark": Adw.ColorScheme.FORCE_DARK,
}


class ServiceManagerApp(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=__app_id__)
        self.window: MainWindow | None = None
        self.store = ConfigStore()
        self.cfg = None
        self.scanner = Scanner()
        self.monitor = Monitor(self.scanner)
        self.controller = None
        self._notifier = None
        self.tray: TrayController | None = None  # M3：托盘（None=窗口模式）
        self._tray_timer: int | None = None  # M3：托盘刷新防抖

    def do_activate(self) -> None:
        if self.window is not None:
            self.window.present()
            return
        try:
            self.cfg = self.store.load()
        except ConfigVersionTooNew as exc:
            sys.stderr.write(f"[service-manager] {exc}\n")
            self.quit()
            return

        # M4：以真实文件状态校正 selfstart.installed（用户可能手动删过 .desktop）
        if selfstart.sync_config(self.cfg.selfstart):
            try:
                self.store.save(self.cfg)
            except Exception:  # noqa: BLE001 —— 持久化失败不阻断启动
                pass

        self._load_css()
        self.apply_theme(self.cfg.theme if self.cfg else "auto", save=False)

        # M2：审计日志 + 操作控制器（审计不可写时降级为无审计，不阻断）
        try:
            audit = AuditLog()
        except Exception:
            audit = None
        self.controller = Controller(audit=audit)
        self._notifier = self._build_notifier()

        self.window = MainWindow(
            application=self,
            store=self.store,
            cfg=self.cfg,
            scanner=self.scanner,
            monitor=self.monitor,
            controller=self.controller,
        )

        # M2 接线：失败通知（§4.4）与 job 完成（pending 清除，§4.2）
        self.monitor.on_failed = self._notifier.on_failed
        self.monitor.on_job = self.window._hub.job_finished
        self.monitor.on_status = self.window._on_monitor_status

        # 监听：连接失败会在 monitor 内部按指数退避重试（§4.3）
        self.monitor.start()
        self.monitor.set_watched({e.key() for e in self.cfg.panel})

        # M3：托盘（§5.5）——不可用时降级窗口模式 + 一次性提示 + 置 disabled
        self._setup_tray()

        # M4：呈现主窗口 —— start_hidden 勾选且托盘可用时隐藏于托盘（§4.7）
        if not self._should_hide_at_startup():
            self.window.present()

    def do_shutdown(self) -> None:
        # M3：销毁托盘（注销图标；名称释放后 Watcher 自动移除）
        try:
            if self.tray is not None:
                self.tray.destroy()
                self.tray = None
        except Exception:
            pass
        # 退出前关闭详情面板（terminate journalctl，验收 #5）
        try:
            if self.window is not None:
                self.window._close_details()
        except Exception:
            pass
        try:
            self.monitor.stop()
        except Exception:
            pass
        return Adw.Application.do_shutdown(self)

    # ---- 内部 ----

    def _build_notifier(self) -> Notifier:
        cfg = self.cfg

        def alias_getter(scope: str, unit: str):
            entry = cfg.find(scope, unit) if cfg else None
            return entry.alias if entry else None

        def on_fallback(title: str, body: str) -> None:
            if self.window is not None:
                self.window._toast(f"{title}\n{body}", error=True)

        def notify_enabled() -> bool:
            try:
                return bool(cfg.notify.get("on_failure", True)) if cfg else True
            except Exception:
                return True

        return Notifier(
            alias_getter=alias_getter,
            on_fallback=on_fallback,
            notify_enabled=notify_enabled,
        )

    def _load_css(self) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS.encode("utf-8"))
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    def apply_theme(self, theme: str, save: bool = True) -> None:
        """主题切换（§5.6）：校验 → 持久化 → 立即生效 → 同步主窗口按钮。

        「跟随系统」档由 libadwaita 原生响应 GNOME 明暗切换，无需监听。
        """
        if theme not in _SCHEME:
            return
        if self.cfg is not None:
            self.cfg.theme = theme
            if save:
                try:
                    self.store.save(self.cfg)
                except Exception as exc:  # noqa: BLE001
                    if self.window is not None:
                        self.window._toast(f"主题设置保存失败：{exc}", error=True)
        try:
            Adw.StyleManager.get_default().set_color_scheme(_SCHEME[theme])
        except Exception:  # noqa: BLE001 —— 老版本 libadwaita 无此 API
            pass  # 保持跟随系统
        if self.window is not None:
            self.window._sync_theme_buttons()

    # ---- M4：开机自启与启动行为（DESIGN.md §4.7）----

    def toggle_selfstart(self) -> None:
        """安装/取消开机自启：写/删 ~/.config/autostart/service-manager.desktop。"""
        try:
            if selfstart.is_installed():
                selfstart.uninstall()
                installed = False
                msg = "已取消开机自启"
            else:
                info = selfstart.install()
                installed = True
                msg = f"已安装开机自启（{info['path']}）"
        except Exception as exc:  # noqa: BLE001 —— 文件操作错误种类多，统一提示
            if self.window is not None:
                self.window._toast(f"开机自启操作失败：{exc}", error=True)
            return
        self.cfg.selfstart["installed"] = installed
        self._save_cfg()
        if self.window is not None:
            self.window._toast(msg)
            self.window._sync_selfstart_menu()

    def set_start_hidden(self, value: bool) -> None:
        """「启动时最小化到托盘」开关：下次启动生效，立即持久化。"""
        if self.cfg is None:
            return
        self.cfg.selfstart["start_hidden"] = bool(value)
        self._save_cfg()

    def _should_hide_at_startup(self) -> bool:
        """M4：start_hidden 勾选且托盘可用 → 启动即隐藏于托盘（§4.7）。

        托盘不可用时窗口是唯一入口，必须呈现。
        """
        if self.cfg is None:
            return False
        return bool(self.cfg.selfstart.get("start_hidden")) and self.tray is not None

    def _save_cfg(self) -> None:
        """持久化当前配置；失败仅 toast 提示，不阻断。"""
        if self.cfg is None:
            return
        try:
            self.store.save(self.cfg)
        except Exception as exc:  # noqa: BLE001
            if self.window is not None:
                self.window._toast(f"配置保存失败：{exc}", error=True)

    # ---- M3：托盘（§5.5）----

    def _setup_tray(self) -> None:
        """创建托盘；失败降级窗口模式：一次性提示 + tray.enabled=false 不再重试。"""
        cfg = self.cfg
        if cfg is None or not cfg.tray.get("enabled", True):
            return
        tray = TrayController(
            get_services=self._tray_services,
            on_show_window=self._show_main_window,
            on_quit=self._tray_quit,
            on_service_action=self._tray_service_action,
            on_theme=self.apply_theme,
            get_theme=lambda: (self.cfg.theme if self.cfg else "auto"),
        )
        if tray.start():
            self.tray = tray
            return
        print(f"[tray] 托盘不可用，以窗口模式运行：{tray.reason}", file=sys.stderr)
        cfg.tray["enabled"] = False
        try:
            self.store.save(cfg)
        except Exception:  # noqa: BLE001
            pass
        if self.window is not None:
            self.window._toast(f"当前桌面不支持托盘（{tray.reason}），已以窗口模式运行")

    def _tray_services(self) -> list[dict]:
        """托盘菜单服务条目：面板 + 实时状态 + pending（§5.5 最多 8 个在 tray 内截断）。"""
        out: list[dict] = []
        if self.cfg is None:
            return out
        for entry in self.cfg.panel:
            key = entry.key()
            info = self.monitor.peek(entry.scope, entry.unit)
            pending = bool(
                self.window is not None and self.window._hub.is_pending(key)
            )
            out.append({
                "label": entry.alias or entry.unit,
                "key": key,
                "emoji": tray_mod.status_emoji(info, pending),
                "disabled": bool(info.blocked) if info is not None else False,
            })
        return out

    def _show_main_window(self) -> None:
        if self.window is not None:
            self.window.present()

    def _tray_quit(self) -> None:
        """托盘「退出」：走 GApplication.quit → do_shutdown 清理（§3.3）。"""
        self.quit()

    def _tray_service_action(self, key: tuple[str, str], action: str) -> None:
        """托盘子菜单操作：与主窗口共用 OperationHub/controller，不复制代码。"""
        if self.window is None:
            return
        if action == "details":
            self.window._open_details(key)
        else:
            self.window._on_row_action(key, action)

    def tray_refresh(self) -> None:
        """托盘菜单刷新（300ms 防抖合并；面板/状态变化时由主窗口调用）。"""
        if self.tray is None or self._tray_timer is not None:
            return
        self._tray_timer = GLib.timeout_add(300, self._do_tray_refresh)

    def _do_tray_refresh(self) -> bool:
        self._tray_timer = None
        if self.tray is not None:
            try:
                self.tray.rebuild()
            except Exception:  # noqa: BLE001
                pass
        return False  # 一次性

    # ---- M3：配置导入导出（§8 M3）----

    def export_config(self, parent) -> None:
        dialog = Gtk.FileDialog(title="导出配置")
        dialog.set_initial_name("service-manager-config.json")
        dialog.save(parent, None, self._on_export_ready)

    def _on_export_ready(self, dialog, result) -> None:
        try:
            gfile = dialog.save_finish(result)
        except Exception as exc:  # noqa: BLE001
            if not self._is_user_cancel(exc):
                self._file_toast(f"导出失败：{exc}", error=True)
            return
        data = json.dumps(cfg_to_dict(self.cfg), ensure_ascii=False, indent=2) + "\n"
        gfile.replace_contents(
            data.encode("utf-8"), None, False,
            Gio.FileCreateFlags.REPLACE_DESTINATION, None,
            self._on_export_written,
        )

    def _on_export_written(self, gfile, result) -> None:
        try:
            gfile.replace_contents_finish(result)
        except Exception as exc:  # noqa: BLE001
            self._file_toast(f"导出失败：{exc}", error=True)
            return
        self._file_toast("配置已导出")

    def import_config(self, parent) -> None:
        dialog = Gtk.FileDialog(title="导入配置")
        dialog.open(parent, None, self._on_import_ready)

    def _on_import_ready(self, dialog, result) -> None:
        try:
            gfile = dialog.open_finish(result)
        except Exception as exc:  # noqa: BLE001
            if not self._is_user_cancel(exc):
                self._file_toast(f"打开文件失败：{exc}", error=True)
            return
        gfile.load_contents_async(
            None, lambda src, res: self._on_import_loaded(gfile, res)
        )

    def _on_import_loaded(self, gfile, result) -> None:
        try:
            _ok, data, _etag = gfile.load_contents_finish(result)
            text = data.decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            self._file_toast(f"读取文件失败：{exc}", error=True)
            return
        try:
            new_cfg = parse_config_text(text)
        except (ValueError, ConfigError) as exc:  # noqa: BLE001
            self._file_toast(f"导入失败：{exc}", error=True)
            return
        self._confirm_import(new_cfg)

    def _confirm_import(self, new_cfg) -> None:
        win = self.window
        if win is None:
            return
        dlg = Adw.AlertDialog(heading="导入配置？")
        dlg.set_body(
            f"将覆盖当前面板（{len(self.cfg.panel)} 个服务）与设置。\n"
            f"导入文件面板：{len(new_cfg.panel)} 个服务。"
        )
        dlg.add_response("cancel", "取消")
        dlg.add_response("import", "覆盖并导入")
        dlg.set_default_response("cancel")
        dlg.set_response_appearance("import", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(d, rid) -> None:
            try:
                d.close()
            except Exception:  # noqa: BLE001
                pass
            if rid == "import":
                self._apply_imported(new_cfg)

        dlg.connect("response", on_response)
        dlg.present(win)

    def _file_toast(self, text: str, error: bool = False) -> None:
        if self.window is not None:
            self.window._toast(text, error=error)

    def _apply_imported(self, new_cfg) -> None:
        """覆盖 panel/theme/notify/confirm_destructive/tray（selfstart 不动——应用自身安装状态）。"""
        self.cfg.panel = new_cfg.panel
        self.cfg.theme = new_cfg.theme
        self.cfg.notify = new_cfg.notify
        self.cfg.confirm_destructive = new_cfg.confirm_destructive
        self.cfg.tray = new_cfg.tray
        try:
            self.store.save(self.cfg)
        except Exception as exc:  # noqa: BLE001
            self._file_toast(f"保存配置失败：{exc}", error=True)
            return
        self.apply_theme(self.cfg.theme, save=False)  # 上面已 save
        if self.window is not None:
            self.window.rebuild_panel()
        self.monitor.set_watched({e.key() for e in self.cfg.panel})
        # 托盘开关跟随导入值
        if not self.cfg.tray.get("enabled", True):
            if self.tray is not None:
                self.tray.destroy()
                self.tray = None
        elif self.tray is None:
            self._setup_tray()
        self.tray_refresh()
        self._file_toast("配置已导入")

    @staticmethod
    def _is_user_cancel(exc: Exception) -> bool:
        s = str(exc)
        return "cancel" in s.lower() or "取消" in s


def main() -> int:
    app = ServiceManagerApp()
    return app.run(sys.argv)
