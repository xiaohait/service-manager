"""状态监听与缓存（DESIGN.md §4.3、§6.2）

- 订阅：被 watch 的 unit 对象路径 PropertiesChanged；manager 级
  UnitFilesChanged / JobNew / JobRemoved / UnitNew / UnitRemoved
- StateCache：(scope, unit) → ServiceInfo；UI 只读缓存，不直接发 D-Bus 查询
- 刷新合并：脏集合 + GLib.idle_add 下一主循环批次统一通知（同帧多次变化只刷一次）
- 边沿检测：ActiveState 进入 failed → on_failed（notifier M4 接入）；
  JobRemoved → on_job（M2 pending 态接入）
- 重连：按 scope 指数退避（1s→30s），恢复后全量重扫该 scope
- 线程：连接与订阅在主线程建立（信号由主循环驱动）；GetAll 等阻塞调用走工作线程（§3.3）
"""
from __future__ import annotations

import threading
import time
from typing import Callable

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

from .scanner import Scanner, ServiceInfo
from .scope import Scope, bus_get_sync
from .controller import call_get_all

DEST = "org.freedesktop.systemd1"
MANAGER_PATH = "/org/freedesktop/systemd1"
UNIT_IFACE = "org.freedesktop.systemd1.Unit"
SERVICE_IFACE = "org.freedesktop.systemd1.Service"

# D-Bus 属性 → ServiceInfo 字段（只跟踪这些，其余忽略）
PROPERTY_MAP = {
    "Description": "description",
    "LoadState": "load_state",
    "ActiveState": "active_state",
    "SubState": "sub_state",
    "UnitFileState": "unit_file_state",
    "ExecMainPID": "exec_main_pid",
    "NRestarts": "n_restarts",
    "ActiveEnterTimestamp": "active_enter_ts",
    "FragmentPath": "fragment_path",
}

_MAX_BACKOFF = 30.0
_RESCAN_MIN_INTERVAL = 1.0  # UnitFilesChanged 去抖：1s 内最多重扫一次


class Monitor:
    """状态监听器。on_change/on_status/on_failed/on_job 均为可选回调。"""

    def __init__(
        self,
        scanner: Scanner,
        on_change: Callable[[ServiceInfo], None] | None = None,
        on_status: Callable[[dict], None] | None = None,
        on_failed: Callable[[ServiceInfo], None] | None = None,
        on_job: Callable[[str, str, str], None] | None = None,
    ):
        self.scanner = scanner
        self.on_change = on_change
        self.on_status = on_status
        self.on_failed = on_failed
        self.on_job = on_job  # (scope, unit, job_state)

        self._cache: dict[tuple[str, str], ServiceInfo] = {}
        self._watched: set[tuple[str, str]] = set()
        self._paths: dict[tuple[str, str], str] = {}  # (scope, unit) → unit 对象路径
        self._conns: dict[str, Gio.DBusConnection] = {}
        self._avail: dict[str, bool] = {s.value: False for s in Scope}
        self._retry: dict[str, int] = {s.value: 0 for s in Scope}
        self._retry_timer: dict[str, int] = {}
        self._unit_subs: dict[tuple[str, str], int] = {}
        self._manager_subs: dict[str, list[int]] = {s.value: [] for s in Scope}
        self._dirty: set[tuple[str, str]] = set()
        self._flush_scheduled = False
        self._stopping = False
        self._last_rescan: dict[str, float] = {}

    # ---- 生命周期 ----

    def start(self) -> None:
        """建立连接与 manager 级订阅（主线程调用；失败自动进入重连退避）。"""
        for scope in Scope:
            self._try_connect(scope.value)

    def stop(self) -> None:
        self._stopping = True
        for scope, conn in self._conns.items():
            for sub in self._manager_subs.get(scope, []):
                try:
                    conn.signal_unsubscribe(sub)
                except Exception:
                    pass
            for key, sub in list(self._unit_subs.items()):
                if key[0] == scope:
                    try:
                        conn.signal_unsubscribe(sub)
                    except Exception:
                        pass
        self._manager_subs = {s.value: [] for s in Scope}
        self._unit_subs.clear()
        self._paths.clear()
        for timer_id in self._retry_timer.values():
            try:
                GLib.source_remove(timer_id)
            except Exception:
                pass
        self._retry_timer.clear()

    def is_available(self, scope: str) -> bool:
        return self._avail.get(scope, False)

    def peek(self, scope: str, unit: str) -> ServiceInfo | None:
        """只读缓存快照（面板重建时用已有数据避免闪烁）。"""
        return self._cache.get((scope, unit))

    # ---- 面板同步（DESIGN.md §6.2 watch/unwatch 的批量形态）----

    def set_watched(self, keys: set[tuple[str, str]]) -> None:
        """与面板条目同步：新增的 watch，移除的 unwatch。主线程调用。"""
        for key in list(self._watched - keys):
            self._teardown_unit(key)
        for key in keys - self._watched:
            self._watched.add(key)
            self._spawn(self._setup_unit, key)

    def unwatch(self, scope: str, unit: str) -> None:
        key = (scope, unit)
        self._watched.discard(key)
        self._cache.pop(key, None)
        self._teardown_unit(key)

    # ---- 全量刷新 ----

    def refresh_scope(self, scope: str) -> None:
        """重扫并重建该 scope 缓存（重连成功后调用，§4.3）。工作线程执行。"""
        self._spawn(self._refresh_scope_sync, scope)

    def _refresh_scope_sync(self, scope: str) -> None:
        self._last_rescan[scope] = time.monotonic()
        infos, status = self.scanner.scan()
        GLib.idle_add(self._merge_scan_result, scope, infos, status)

    def _merge_scan_result(self, scope: str, infos: list, status: dict) -> bool:
        """主线程：合并扫描结果进缓存，通知变化。返回 False 移除 idle 源。"""
        fresh = {i.key: i for i in infos if i.scope == scope}
        for key in list(self._cache):
            if key[0] == scope and key not in fresh:
                del self._cache[key]
        for key, info in fresh.items():
            prev = self._cache.get(key)
            self._cache[key] = info
            if prev is None or _runtime_differs(prev, info):
                self._dirty.add(key)
        self._schedule_flush()
        self._emit_status(scope, status)
        return False

    def _emit_status(self, scope: str, status: dict) -> None:
        if not self.on_status:
            return
        ok = status.get("system_ok") if scope == "system" else status.get("user_ok")
        err = status.get("system_error") if scope == "system" else status.get("user_error")
        self.on_status({"scope": scope, "ok": bool(ok), "error": err})

    # ---- 连接与订阅 ----

    def _try_connect(self, scope: str) -> None:
        if self._stopping:
            return
        try:
            conn = bus_get_sync(Scope(scope))
            conn.call_sync(
                DEST, MANAGER_PATH, "org.freedesktop.DBus.Introspectable", "Introspect",
                None, GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 3000, None,
            )  # 探活：确认 systemd 在总线上
            self._conns[scope] = conn
            self._avail[scope] = True
            self._retry[scope] = 0
            self._subscribe_manager(scope, conn)
            # 已有 watch 的 unit 补订阅
            for key in [k for k in self._watched if k[0] == scope]:
                self._spawn(self._setup_unit, key)
            self.refresh_scope(scope)
            if self.on_status:
                self.on_status({"scope": scope, "ok": True, "error": None, "recovered": True})
        except Exception as exc:
            self._avail[scope] = False
            self._conns.pop(scope, None)
            self._schedule_retry(scope, str(exc))

    def _schedule_retry(self, scope: str, err: str) -> None:
        if self._stopping or scope in self._retry_timer:
            return
        n = self._retry.get(scope, 0)
        delay = min(_MAX_BACKOFF, 1.0 * (2 ** n))
        self._retry[scope] = n + 1
        if self.on_status:
            self.on_status({"scope": scope, "ok": False, "error": err, "retry_in": delay})
        self._retry_timer[scope] = GLib.timeout_add_seconds(
            int(max(1, delay)), self._retry_now, scope
        )

    def _retry_now(self, scope: str) -> bool:
        self._retry_timer.pop(scope, None)
        self._try_connect(scope)
        return False

    def _subscribe_manager(self, scope: str, conn: Gio.DBusConnection) -> None:
        for member in ("UnitFilesChanged", "JobNew", "JobRemoved", "UnitNew", "UnitRemoved"):
            sub = conn.signal_subscribe(
                DEST, "org.freedesktop.systemd1.Manager", member, MANAGER_PATH,
                None, Gio.DBusSignalFlags.NONE, self._on_manager_signal, scope,
            )
            self._manager_subs[scope].append(sub)

    def _on_manager_signal(self, conn, sender, signal_name, object_path, interface, params, user_data) -> None:
        scope = user_data
        if signal_name == "UnitFilesChanged":
            GLib.timeout_add(500, self._debounced_rescan, scope)
        elif signal_name == "JobRemoved" and self.on_job:
            try:
                vals = params.unpack() if params is not None else ()
                # 实测签名：JobRemoved (u id, o job, s unit, s result)
                if len(vals) >= 4:
                    self.on_job(scope, vals[2], vals[3])  # unit, result
            except Exception:
                pass

    def _debounced_rescan(self, scope: str) -> bool:
        last = self._last_rescan.get(scope, 0.0)
        if time.monotonic() - last < _RESCAN_MIN_INTERVAL:
            return False
        self.refresh_scope(scope)
        return False

    # ---- 单 unit 订阅 ----

    def _setup_unit(self, key: tuple[str, str]) -> None:
        scope, unit = key
        conn = self._conns.get(scope)
        if conn is None or self._stopping:
            return
        try:
            res = conn.call_sync(
                # LoadUnit 而非 GetUnit：GetUnit 纯内存查找，已停止且被 GC 的 unit
                # 会抛 NoSuchUnit，导致订阅缺失、错过状态变化（宿主验收实测确认）；
                # LoadUnit 按需加载，保证 watched unit 总能拿到对象路径完成订阅
                DEST, MANAGER_PATH, DEST + ".Manager", "LoadUnit",
                GLib.Variant("(s)", (unit,)), GLib.VariantType("(o)"),
                Gio.DBusCallFlags.NONE, 5000, None,
            )
            path = res.unpack()[0]
            self._paths[key] = path
            props = self._get_all(conn, path)
            info = self._cache.get(key) or ServiceInfo(scope=scope, unit=unit)
            self._apply_props(info, props)
            self._cache[key] = info
            sub = conn.signal_subscribe(
                DEST, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                path, None, Gio.DBusSignalFlags.NONE, self._on_properties_changed, key,
            )
            self._unit_subs[key] = sub
            self._dirty.add(key)
            self._schedule_flush()
        except Exception:
            # unit 可能刚被移除/未加载：忽略，等下次刷新
            pass

    def _teardown_unit(self, key: tuple[str, str]) -> None:
        sub = self._unit_subs.pop(key, None)
        conn = self._conns.get(key[0])
        if sub is not None and conn is not None:
            try:
                conn.signal_unsubscribe(sub)
            except Exception:
                pass
        self._paths.pop(key, None)

    def _get_all(self, conn: Gio.DBusConnection, path: str) -> dict:
        merged: dict = {}
        for iface in (UNIT_IFACE, SERVICE_IFACE):
            try:
                merged.update(call_get_all(conn, path, iface))
            except Exception:
                continue  # 非 service unit 没有 Service 接口，忽略
        return merged

    def _on_properties_changed(self, conn, sender, signal_name, object_path, interface, params, user_data) -> None:
        key = user_data
        info = self._cache.get(key)
        if info is None:
            return
        try:
            _iface, changed, _invalidated = params.unpack()
        except Exception:
            return
        prev_active = info.active_state
        self._apply_props(info, changed)
        if info.active_state == "failed" and prev_active != "failed" and self.on_failed:
            self.on_failed(info)
        self._dirty.add(key)
        self._schedule_flush()

    def _apply_props(self, info: ServiceInfo, props: dict) -> None:
        for dbus_name, field in PROPERTY_MAP.items():
            if dbus_name in props:
                value = props[dbus_name]
                if isinstance(value, GLib.Variant):  # 信号回调里的值是 Variant
                    value = value.unpack()
                setattr(info, field, value)
        if "UnitFileState" in props:
            ufs = props["UnitFileState"]
            if isinstance(ufs, GLib.Variant):
                ufs = ufs.unpack()
            info.is_enabled = str(ufs).startswith("enabled")

    # ---- 刷新合并 ----

    def _schedule_flush(self) -> None:
        if self._flush_scheduled or self._stopping:
            return
        self._flush_scheduled = True
        GLib.idle_add(self._flush)

    def _flush(self) -> bool:
        self._flush_scheduled = False
        dirty, self._dirty = self._dirty, set()
        for key in dirty:
            info = self._cache.get(key)
            if info is not None and self.on_change:
                self.on_change(info)
        return False

    # ---- 工作线程 ----

    def _spawn(self, fn, *args) -> None:
        threading.Thread(target=fn, args=args, daemon=True).start()


def _runtime_differs(a: ServiceInfo, b: ServiceInfo) -> bool:
    """扫描结果与缓存的运行时字段是否有差异（决定是否通知 UI）。"""
    return (
        a.active_state != b.active_state
        or a.sub_state != b.sub_state
        or a.unit_file_state != b.unit_file_state
        or a.exec_main_pid != b.exec_main_pid
        or a.n_restarts != b.n_restarts
    )
