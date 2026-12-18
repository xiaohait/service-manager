"""托盘控制器（DESIGN.md §5.5，M3）。

本机 AppIndicator typelib（gir1.2-ayatanaappindicator3）为 GTK3-only，与本应用
GTK4 不兼容，且发行版仓库无 Glib（GMenu）版本，故按 §5.5 降级策略**直接实现
SNI（StatusNotifierItem）协议**（§11 远期方向提前落地）：

- 菜单端：`Dbusmenu.Server`（libdbusmenu-glib，纯 glib 无 GTK 依赖，本机已装）；
- SNI 端：手写 Gio D-Bus——占用 `org.kde.StatusNotifierItem-<pid>-<n>`，
  导出 org.kde.StatusNotifierItem 接口，注册到 `org.kde.StatusNotifierWatcher`
  （GNOME 侧由 ubuntu-appindicators 扩展提供）。

`probe_tray()` 依序检查：Dbusmenu typelib → 会话总线 → Watcher 已注册；
任一缺失返回 (False, 原因)，调用方降级为窗口模式 + 一次性提示
（`config.tray["enabled"]=false` 不再重试）。

菜单结构（§5.5）：

    系统服务管理器（禁用项作标题）
    ──────────────────────────────
    🟢 dsh-web.service ▸（子菜单：启动/重启/停止/详情）
    …（最多 8 个，超出显示「更多…」打开主窗口）
    ──────────────────────────────
    显示主窗口
    主题 ▸（跟随系统 / 亮色 / 暗色，当前档打勾）
    ──────────────────────────────
    退出
"""
from __future__ import annotations

import os
import sys

import gi

gi.require_version("Gio", "2.0")
from gi.repository import GLib, Gio

try:
    gi.require_version("Dbusmenu", "0.4")
    from gi.repository import Dbusmenu
    HAVE_DBUSMENU = True
except Exception:  # noqa: BLE001 —— typelib 缺失属正常降级路径
    Dbusmenu = None
    HAVE_DBUSMENU = False

WATCHER_NAME = "org.kde.StatusNotifierWatcher"
WATCHER_PATH = "/StatusNotifierWatcher"
ITEM_PATH = "/StatusNotifierItem"
MENU_PATH = "/StatusNotifierItem/Menu"

# SNI item 接口（最小集：§5.5 只需图标 + 菜单；方法留空实现防 Watcher 调用报错）
SNI_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <method name="ContextMenu">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Activate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="SecondaryActivate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Scroll">
      <arg name="delta" type="i" direction="in"/>
      <arg name="orientation" type="s" direction="in"/>
    </method>
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
  </interface>
</node>
"""

# 状态 → 菜单前缀符号（§5.4 状态表的菜单形态；emoji 在托盘菜单中渲染）
EMOJI_RUNNING = "🟢"    # active/running
EMOJI_TRANSIT = "🟡"    # activating / active 但非 running
EMOJI_FAILED = "🔴"     # failed
EMOJI_STOPPED = "⚪"    # inactive/dead/未知
EMOJI_PENDING = "🔵"    # 有未落定 job


def status_emoji(info, pending: bool = False) -> str:
    """ServiceInfo（或 None）→ 菜单前缀符号；pending 优先。"""
    if pending:
        return EMOJI_PENDING
    if info is None:
        return EMOJI_STOPPED
    if info.active_state == "failed":
        return EMOJI_FAILED
    if info.active_state == "activating":
        return EMOJI_TRANSIT
    if info.active_state == "active":
        return EMOJI_RUNNING if info.sub_state == "running" else EMOJI_TRANSIT
    return EMOJI_STOPPED


def probe_tray() -> tuple[bool, str]:
    """探测托盘可用性。返回 (可用, 原因)；原因用于降级提示与日志。"""
    if not HAVE_DBUSMENU:
        return False, "Dbusmenu typelib 不可用"
    try:
        conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except Exception as exc:  # noqa: BLE001
        return False, f"会话总线不可用：{exc}"
    try:
        reply = conn.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus",
            "org.freedesktop.DBus", "ListNames", None,
            GLib.VariantType("(as)"), Gio.DBusCallFlags.NONE, 3000, None,
        )
        names = reply.unpack()[0]
    except Exception as exc:  # noqa: BLE001
        return False, f"DBus 枚举失败：{exc}"
    if WATCHER_NAME not in names:
        return False, "StatusNotifierWatcher 未注册（托盘扩展未启用？）"
    return True, "ok"


class TrayController:
    """SNI 托盘。回调均在主线程触发（GLib 主上下文派发 D-Bus 信号）。

    get_services() 由调用方提供，返回服务条目列表：
        [{"label": str, "key": (scope, unit), "emoji": str, "disabled": bool}, ...]
    on_service_action(key, action)：action ∈ start/restart/stop/details。
    """

    MENU_MAX = 8  # §5.5：最多显示 8 个服务，超出显示「更多…」

    def __init__(
        self,
        *,
        get_services,
        on_show_window,
        on_quit,
        on_service_action,
        on_theme,
        get_theme,
    ) -> None:
        self._get_services = get_services
        self._on_show_window = on_show_window
        self._on_quit = on_quit
        self._on_service_action = on_service_action
        self._on_theme = on_theme
        self._get_theme = get_theme
        self._conn: Gio.DBusConnection | None = None
        self._server = None  # Dbusmenu.Server
        self._item_name: str | None = None
        self._started = False
        self._reason = ""

    @property
    def started(self) -> bool:
        return self._started

    @property
    def reason(self) -> str:
        return self._reason

    # ---- 生命周期 ----

    def start(self) -> bool:
        """创建并注册托盘。成功 True；失败置 _reason 返回 False（调用方降级）。"""
        ok, reason = probe_tray()
        if not ok:
            self._reason = reason
            return False
        try:
            self._conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            self._item_name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"
            reply = self._conn.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus",
                "org.freedesktop.DBus", "RequestName",
                GLib.Variant("(su)", (self._item_name, 0)),
                GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 5000, None,
            )
            if reply.unpack()[0] != 1:
                self._reason = f"名称 {self._item_name} 已被占用"
                self._conn = None
                return False
            self._server = Dbusmenu.Server.new(MENU_PATH)
            node = Gio.DBusNodeInfo.new_for_xml(SNI_XML)
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                self._conn.register_object(ITEM_PATH, node.interfaces[0],
                                           self._on_method, self._on_prop)
            self._call_watcher("RegisterStatusNotifierItem", timeout=5000)
            self._started = True
            self.rebuild()
            return True
        except Exception as exc:  # noqa: BLE001 —— 任何失败都降级窗口模式
            self._reason = str(exc)
            print(f"[tray] 启动失败，降级窗口模式：{exc}", file=sys.stderr)
            self.destroy()
            return False

    def destroy(self) -> None:
        """注销 + 关闭连接（名称释放后 Watcher 自动移除图标）。"""
        if not self._started:
            return
        try:
            self._call_watcher("UnregisterStatusNotifierItem", timeout=2000)
        except Exception:  # noqa: BLE001
            pass
        self._started = False
        conn, self._conn = self._conn, None
        self._server = None
        self._item_name = None
        if conn is not None:
            try:
                conn.close_sync(0, None)
            except Exception:  # noqa: BLE001
                pass

    def _call_watcher(self, method: str, timeout: int) -> None:
        self._conn.call_sync(
            WATCHER_NAME, WATCHER_PATH, "org.kde.StatusNotifierWatcher",
            method, GLib.Variant("(s)", (self._item_name,)),
            GLib.VariantType("()"), Gio.DBusCallFlags.NONE, timeout, None,
        )

    # ---- SNI 接口实现 ----

    def _props(self) -> dict[str, tuple[str, object]]:
        return {
            "Category": ("s", "ApplicationStatus"),
            "Id": ("s", "service-manager"),
            "Title": ("s", "系统服务管理器"),
            "Status": ("s", "Active"),
            "IconName": ("s", "computer-symbolic"),
            "ItemIsMenu": ("b", True),
            "Menu": ("o", MENU_PATH),
        }

    def _on_prop(self, conn, sender, object_path, interface_name, prop_name):
        """属性读取回调（PyGObject 实参形状：conn, sender, path, iface, prop）。"""
        spec = self._props().get(prop_name)
        if spec is None:
            return None
        type_s, value = spec
        return GLib.Variant(type_s, value)

    def _on_method(self, conn, sender, object_path, interface_name,
                   method_name, params, invocation):
        """方法回调（PyGObject 3.56 实测签名：conn, sender, path, iface,
        method_name, params:Variant（入参元组）, invocation）。

        Activate=左键单击图标 → 显示主窗口（§5.5 惯例）；其余 SNI 方法
        （SecondaryActivate/Scroll/ContextMenu）空实现即可。
        """
        if method_name == "Activate":
            try:
                self._on_show_window()
            except Exception:  # noqa: BLE001 —— 回调异常不阻断 D-Bus
                pass
        try:
            invocation.return_value(None)  # SNI 方法返回均为空
        except Exception:  # noqa: BLE001
            pass
        return True  # 已处理，避免 GLib 自动错误回复

    # ---- 菜单构建（§5.5）----

    def rebuild(self) -> None:
        """按当前面板/状态重建菜单树。面板增删与状态变化时调用（轻量）。"""
        if not self._started or self._server is None:
            return
        services = list(self._get_services())
        root = Dbusmenu.Menuitem.new()

        def add(label: str, *, enabled: bool = True, submenu: bool = False,
                toggle: bool | None = None, on_click=None):
            it = Dbusmenu.Menuitem.new()
            it.property_set("label", label)
            it.property_set("type", "standard")
            if not enabled:
                it.property_set_bool("enabled", False)
            if submenu:
                it.property_set("children-display", "submenu")
            if toggle is not None:
                it.property_set("toggle-type", "checkmark")
                it.property_set_int("toggle-state", 1 if toggle else 0)
            if on_click is not None:
                it.connect("item-activated", lambda *_: on_click())
            root.child_append(it)
            return it

        def add_sep():
            sep = Dbusmenu.Menuitem.new()
            sep.property_set("type", "separator")
            root.child_append(sep)

        # 标题（禁用项）
        add("系统服务管理器", enabled=False)
        add_sep()

        # 服务条目（≤8 + 更多…）
        shown = services[: self.MENU_MAX]
        for svc in shown:
            key = svc["key"]
            scope, unit = key
            label = f"{svc.get('emoji', EMOJI_STOPPED)} {svc['label']}"
            disabled = bool(svc.get("disabled"))
            parent = add(label, enabled=not disabled, submenu=True)

            def mk(action: str, act_label: str, parent=parent, key=key):
                child = Dbusmenu.Menuitem.new()
                child.property_set("label", act_label)
                child.property_set("type", "standard")
                child.connect(
                    "item-activated",
                    lambda *_a, a=action: self._on_service_action(key, a),
                )
                parent.child_append(child)

            mk("start", "启动")
            mk("restart", "重启")
            mk("stop", "停止")
            mk("details", "详情")
        if len(services) > self.MENU_MAX:
            add("更多…", on_click=self._on_show_window)
        add_sep()

        # 主窗口 / 主题
        add("显示主窗口", on_click=self._on_show_window)
        theme = self._get_theme()
        theme_root = add("主题", submenu=True)
        for tid, tlabel in (("auto", "跟随系统"), ("light", "亮色"), ("dark", "暗色")):
            child = Dbusmenu.Menuitem.new()
            child.property_set("label", tlabel)
            child.property_set("type", "standard")
            child.property_set("toggle-type", "checkmark")
            child.property_set_int("toggle-state", 1 if tid == theme else 0)
            child.connect("item-activated", lambda *_a, t=tid: self._on_theme(t))
            theme_root.child_append(child)
        add_sep()

        # 退出
        add("退出", on_click=self._on_quit)

        self._server.set_root(root)