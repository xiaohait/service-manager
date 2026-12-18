"""操作编排（DESIGN.md §4.2）：启停/重启/自启/重置，经 D-Bus 执行。

线程模型（§3.3）：公开方法全部非阻塞——D-Bus 调用在工作线程执行，
结果经 GLib.idle_add 回投主线程后交给 on_result 回调。核心层不 import GTK。

on_result(ok, kind, detail, job_path)：
- ok=True：job 类操作表示「job 已入队」（最终成败看 monitor 的 JobRemoved）；
  enable/disable/reset 类操作表示「已完成」。
- kind：None | "denied"（polkit 拒绝/无授权代理）| "start-limit" | "failed"
- detail：错误原文（Toast/AlertDialog 展示用）
- job_path：job 对象路径（job 类操作）
"""
from __future__ import annotations

import re
import sys
import threading
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

from .audit import AuditLog
from .scope import Scope, bus_get_sync

DEST = "org.freedesktop.systemd1"
MANAGER_PATH = "/org/freedesktop/systemd1"
UNIT_IFACE = DEST + ".Unit"
SERVICE_IFACE = DEST + ".Service"
PROPS_IFACE = "org.freedesktop.DBus.Properties"
CALL_TIMEOUT_MS = 8000

# unit 名校验（§7.2）：发 D-Bus 前必过
UNIT_NAME_RE = re.compile(r"^[A-Za-z0-9_:.@\-]{1,256}\.service$")

# FragmentPath 允许所在的目录（§7.2；"~" 展开为当前用户 home）
_FRAGMENT_DIRS: dict[str, tuple[str, ...]] = {
    "system": (
        "/etc/systemd/system",
        "/usr/lib/systemd/system",
        "/run/systemd/system",
        "/lib/systemd/system",
    ),
    "user": (
        "~/.config/systemd/user",
        "/usr/lib/systemd/user",
    ),
}


def valid_unit_name(unit: str) -> bool:
    """§7.2 输入校验：合法返回 True。拒绝 ..、/、空白、控制字符、超长。"""
    if not unit or len(unit) > 256 or ".." in unit or "/" in unit:
        return False
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in unit):
        return False
    return bool(UNIT_NAME_RE.match(unit))


def validate_fragment_path(scope: str, path: str) -> bool:
    """§7.2：EnableUnitFiles 用的路径必须来自 GetAll 实时读取且位于预期目录。"""
    if not path:
        return False
    home = str(Path.home())
    for d in _FRAGMENT_DIRS.get(scope, ()):
        dd = d.replace("~", home)
        if path == dd or path.startswith(dd + "/"):
            return True
    return False


def classify_error(exc: BaseException) -> tuple[str, str]:
    """D-Bus 异常 → (kind, detail)。

    kind："denied"（polkit 拒绝或无授权代理）/ "start-limit" / "failed"。
    实测（systemd 259）：拒绝是 g-dbus-error-quark code=9（ACCESS_DENIED）；
    无 polkit agent 时是 InteractiveAuthorizationRequired（code 36，不在枚举里）。
    """
    code = getattr(exc, "code", None)
    text = str(exc)
    low = text.lower()
    if code == 9 or "accessdenied" in low or "interactiveauthorization" in low \
            or "not authorized" in low or "disallowed" in low:
        return ("denied", text)
    if "start-limit" in low or "start request repeated too quickly" in low:
        return ("start-limit", text)
    return ("failed", text)


def _idle(fn) -> None:
    GLib.idle_add(fn)


def call_get_all(conn, path: str, iface: str) -> dict:
    """Properties.GetAll（阻塞，只在工作线程调用），返回 {prop: 已解包值}。

    兼容两种回复形态（实测 systemd 259 + PyGObject）：
    - reply_type="(a{sv})" 成功 → unpack() 得 (dict,) 元组；
    - 若环境按裸 "a{sv}" 返回 → 类型不匹配报错后回退重试。
    值为深层解包后的原生 Python 类型（str/int/bool/list…）。
    """
    last_exc: Exception | None = None
    for rt in ("(a{sv})", "a{sv}"):
        try:
            res = conn.call_sync(
                DEST, path, PROPS_IFACE, "GetAll",
                GLib.Variant("(s)", (iface,)),
                GLib.VariantType(rt),
                Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None,
            )
        except GLib.Error as exc:
            last_exc = exc
            if "returned type" in str(exc):
                continue  # 换另一种期望类型重试
            raise
        u = res.unpack()
        return u[0] if isinstance(u, tuple) else u
    assert last_exc is not None
    raise last_exc


def read_unit_properties(scope: str, unit: str, on_done) -> None:
    """只读 GetAll（Unit + Service 接口），供详情面板补充缓存外字段。

    非阻塞：工作线程执行，on_done(props: dict) 在主线程回调；失败回空 dict。
    """
    if not valid_unit_name(unit):
        _idle(lambda: on_done({}))
        return

    def work():
        try:
            conn = bus_get_sync(Scope(scope))
            res = conn.call_sync(
                # LoadUnit 而非 GetUnit：GetUnit 是纯内存查找（systemd 259
                # dbus-manager.c bus_get_unit_by_name），已停止且无引用的 unit 会被
                # GC，GetUnit 抛 NoSuchUnit；LoadUnit 按需加载，与 systemctl 语义一致
                DEST, MANAGER_PATH, DEST + ".Manager", "LoadUnit",
                GLib.Variant("(s)", (unit,)),
                GLib.VariantType("(o)"),
                Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None,
            )
            path = res.unpack()[0]
            merged: dict = {}
            for iface in (UNIT_IFACE, SERVICE_IFACE):
                try:
                    merged.update(call_get_all(conn, path, iface))
                except Exception:
                    continue  # 非 service unit 没有 Service 接口，忽略
            _idle(lambda: on_done(merged))
        except Exception as exc:  # noqa: BLE001
            print(f"[controller] 读取 {scope}/{unit} 属性失败: {exc}", file=sys.stderr)
            _idle(lambda: on_done({}))

    threading.Thread(target=work, daemon=True, name="svc-props").start()


class Controller:
    """D-Bus 操作入口。audit 为 None 时使用默认路径。"""

    def __init__(self, audit: AuditLog | None = None):
        self._audit = audit or AuditLog()

    # ---- 公开 API（非阻塞；on_result 在主线程回调）----

    def start(self, scope: str, unit: str, on_result) -> None:
        self._job_op(scope, unit, "start", "StartUnit", on_result)

    def stop(self, scope: str, unit: str, on_result) -> None:
        self._job_op(scope, unit, "stop", "StopUnit", on_result)

    def restart(self, scope: str, unit: str, on_result) -> None:
        self._job_op(scope, unit, "restart", "RestartUnit", on_result)

    def set_enabled(self, scope: str, unit: str, enabled: bool, on_result) -> None:
        action = "enable" if enabled else "disable"
        if not self._guard(scope, unit, action, on_result):
            return
        self._sync_op(scope, unit, action, on_result,
                      lambda conn: self._enable_disable(conn, scope, unit, enabled))

    def reset_failed(self, scope: str, unit: str, on_result) -> None:
        if not self._guard(scope, unit, "reset-failed", on_result):
            return
        self._sync_op(scope, unit, "reset-failed", on_result,
                      lambda conn: self._reset_failed(conn, unit))

    def batch_job(
        self,
        action: str,
        items: list[tuple[str, str]],
        on_item,
        on_done,
    ) -> None:
        """§7.1 批量操作：单工作线程顺序执行 start/stop/restart。

        - items = [(scope, unit), ...]，支持混合 scope（_do 按条取对应总线连接）；
        - 出错继续（不中止整批），逐条审计（§4.2）；
        - 非法 scope/unit 本地拒绝、绝不送进 D-Bus（§7.2）；
        - on_item(i, scope, unit, ok, kind, detail) 逐条、on_done(results) 收尾，
          均经 _idle 回投主线程；results 元素为
          (i, scope, unit, ok, kind, detail, job_path)。
        """
        method = {"start": "StartUnit", "stop": "StopUnit", "restart": "RestartUnit"}.get(action)
        if method is None:
            _idle(lambda: on_done([]))
            return

        def work():
            results = []
            for i, (scope, unit) in enumerate(items):
                if scope not in ("system", "user") or not valid_unit_name(unit):
                    err = f"非法 scope/unit: {scope!r}/{unit!r}"
                    print(f"[controller] {scope}/{unit} {action} 拒绝: {err}", file=sys.stderr)
                    self._audit.record(scope, unit, action, False, error=err)
                    results.append((i, scope, unit, False, "rejected", err, None))
                    _idle(lambda i=i, scope=scope, unit=unit, err=err: on_item(i, scope, unit, False, "rejected", err))
                    continue
                job_path, kind, detail = self._do(
                    scope, unit, action,
                    lambda conn: self._start_stop_restart(conn, method, unit),
                )
                ok = kind is None
                self._audit.record(scope, unit, action, ok, error=detail if not ok else None)
                results.append((i, scope, unit, ok, kind, detail, job_path))
                _idle(
                    lambda i=i, scope=scope, unit=unit, ok=ok, kind=kind, detail=detail:
                    on_item(i, scope, unit, ok, kind, detail)
                )
            _idle(lambda: on_done(results))

        self._spawn(work)

    # ---- 内部 ----

    def _guard(self, scope: str, unit: str, action: str, on_result) -> bool:
        """§7.2：非法 unit 名本地拒绝，绝不送进 D-Bus。返回 True=通过。"""
        if scope not in ("system", "user"):
            self._reject(scope, unit, action, on_result, f"非法 scope: {scope!r}")
            return False
        elif not valid_unit_name(unit):
            self._reject(scope, unit, action, on_result, f"非法 unit 名: {unit!r}")
            return False
        return True

    def _reject(self, scope: str, unit: str, action: str, on_result, msg: str) -> None:
        self._audit.record(scope, unit, action, False, error=msg)
        _idle(lambda: on_result(False, "failed", msg, None))

    def _job_op(self, scope: str, unit: str, action: str, method: str, on_result) -> None:
        if not self._guard(scope, unit, action, on_result):
            return

        def work():
            job_path, kind, detail = self._do(scope, unit, method, lambda conn: self._start_stop_restart(conn, method, unit))
            ok = kind is None
            self._audit.record(scope, unit, action, ok, error=detail if not ok else None)
            _idle(lambda: on_result(ok, kind, detail, job_path))

        self._spawn(work)

    def _sync_op(self, scope: str, unit: str, action: str, on_result, fn) -> None:
        def work():
            _, kind, detail = self._do(scope, unit, action, fn)
            ok = kind is None
            self._audit.record(scope, unit, action, ok, error=detail if not ok else None)
            _idle(lambda: on_result(ok, kind, detail, None))

        self._spawn(work)

    def _do(self, scope: str, unit: str, action: str, fn):
        """在工作线程执行 fn(conn)；返回 (result, kind, detail)。"""
        try:
            conn = bus_get_sync(Scope(scope))
            return fn(conn), None, None
        except Exception as exc:  # noqa: BLE001 —— D-Bus 异常种类多，统一分类
            kind, detail = classify_error(exc)
            print(f"[controller] {scope}/{unit} {action} 失败: {detail}", file=sys.stderr)
            return None, kind, detail

    def _spawn(self, fn) -> None:
        threading.Thread(target=fn, daemon=True, name="svc-ctl").start()

    # ---- D-Bus 调用（仅在工作线程执行）----

    def _start_stop_restart(self, conn, method: str, unit: str):
        res = conn.call_sync(
            DEST, MANAGER_PATH, DEST + ".Manager", method,
            GLib.Variant("(ss)", (unit, "replace")),
            GLib.VariantType("(o)"),
            Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None,
        )
        return res.unpack()[0]  # job 对象路径

    def _enable_disable(self, conn, scope: str, unit: str, enabled: bool):
        # 1. LoadUnit → unit 对象路径（必须用 LoadUnit：GetUnit 是纯内存查找，
        # 已停止且被 GC 的 unit 会抛 NoSuchUnit "not loaded"——宿主验收 §6 实测确认；
        # LoadUnit 按需加载，不存在的 unit 也返回 not-found 路径，后续 FragmentPath
        # 校验会拦住无效路径）
        res = conn.call_sync(
            DEST, MANAGER_PATH, DEST + ".Manager", "LoadUnit",
            GLib.Variant("(s)", (unit,)),
            GLib.VariantType("(o)"),
            Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None,
        )
        unit_path = res.unpack()[0]
        # 2. GetAll → FragmentPath（实时读取，不缓存，§7.2）
        props = call_get_all(conn, unit_path, UNIT_IFACE)
        fragment = props.get("FragmentPath") or ""
        if not validate_fragment_path(scope, fragment):
            raise ValueError(f"FragmentPath 校验失败（不在预期目录）: {fragment!r}")
        # 3. EnableUnitFiles / DisableUnitFiles（runtime=false 写持久化 wants）
        if enabled:
            conn.call_sync(
                DEST, MANAGER_PATH, DEST + ".Manager", "EnableUnitFiles",
                GLib.Variant("(asbb)", ([fragment], False, True)),
                GLib.VariantType("(ba(sss))"),
                Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None,
            )
        else:
            # DisableUnitFiles 只接受 unit 名（v259 do_unit_file_disable 对参数直接
            # unit_name_is_valid，传文件路径会 -EUCLEAN "Invalid unit name"——宿主验收
            # §6 实测确认）；EnableUnitFiles 名/路径皆收（names_or_paths），保留
            # fragment 路径以精确指向目标文件。fragment 校验照旧执行（§7.2 守卫）。
            conn.call_sync(
                DEST, MANAGER_PATH, DEST + ".Manager", "DisableUnitFiles",
                GLib.Variant("(asb)", ([unit], False)),
                GLib.VariantType("(a(sss))"),
                Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None,
            )
        return None

    def _reset_failed(self, conn, unit: str):
        conn.call_sync(
            DEST, MANAGER_PATH, DEST + ".Manager", "ResetFailedUnit",
            GLib.Variant("(s)", (unit,)),
            None,
            Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None,
        )
        return None
