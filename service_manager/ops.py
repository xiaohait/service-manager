"""操作中枢（DESIGN.md §4.2 / §7.3）：确认矩阵、pending 跟踪、30s 超时、结果提示。

职责：
- request(scope, unit, action)：UI 入口（行按钮/菜单）；
- 确认矩阵：系统级 stop/restart 且 confirm_destructive → Adw.AlertDialog 二次确认；
  用户级 stop/restart 直接执行；start/enable/disable/reset-failed 不弹；
- pending：job 类操作（start/stop/restart）派发成功后进入 pending（行按钮禁用 +
  spinner）；monitor 的 JobRemoved 到达后清除；30s 超时自动回退并提示；
- enable/disable/reset-failed 为同步操作，不进 pending；
- 结果提示：denied → AlertDialog「需要管理员授权」（可重试）；start-limit → Toast
  建议重置失败状态；job 失败 → Toast 显示 Result/StatusText；其他失败 → Toast。

线程：所有公开方法都在主线程调用（controller 的 on_result 经 idle 回投主线程）。
"""
from __future__ import annotations

import time
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib

from .core.controller import read_unit_properties
from .widgets.servicerow import ServiceRow

# job 类操作：派发成功 → pending → 等 JobRemoved
_JOB_ACTIONS = ("start", "stop", "restart")
# 需要二次确认的操作（仅系统级，§7.3）
_CONFIRM_ACTIONS = ("stop", "restart")
# 批量动作的中文动词（提示文案）
_VERBS = {"start": "启动", "stop": "停止", "restart": "重启"}


class OperationHub:
    """操作中枢。toast: (text, error=False)；name_getter: (scope, unit) -> 展示名。"""

    PENDING_TIMEOUT_S = 30
    # M4 宿主回归修复：快 job 完成记录。/bin/false 类 unit 秒失败，
    # JobRemoved 可能先于 _set_pending 登记 pending 到达；若无此记录会误触 30s 超时。
    _RECENT_DONE_WINDOW_S = 2.0

    def __init__(
        self,
        controller,
        cfg,
        toast: Callable[[str, bool], None],
        name_getter: Callable[[str, str], str] | None = None,
        parent_getter: Callable[[], object] | None = None,
    ) -> None:
        self._controller = controller
        self._cfg = cfg
        self._toast = toast
        self._name_getter = name_getter or (lambda s, u: u)
        self._parent_getter = parent_getter
        self._rows: dict[tuple[str, str], ServiceRow] = {}
        self._pending: set[tuple[str, str]] = set()
        self._timeouts: dict[tuple[str, str], int] = {}
        self._recent_done: dict[tuple[str, str], float] = {}
        self._batch_running = False  # 批量防重入（§7.1）
        self._polkit_noted = False  # 会话内是否已预告过 polkit 授权（§7.1）

    # ---- 行注册（主窗口 rebuild_panel 时调用）----

    def register_row(self, key: tuple[str, str], row: ServiceRow) -> None:
        self._rows[key] = row

    def unregister_row(self, key: tuple[str, str]) -> None:
        self._rows.pop(key, None)
        # 行没了：清理 pending 与超时器（不提示）
        self._pending.discard(key)
        tid = self._timeouts.pop(key, None)
        if tid:
            GLib.source_remove(tid)

    def is_pending(self, key: tuple[str, str]) -> bool:
        return key in self._pending

    # ---- 入口 ----

    def request(self, scope: str, unit: str, action: str) -> None:
        """UI 入口。action ∈ start|stop|restart|enable|disable|reset-failed。"""
        key = (scope, unit)
        if action in _JOB_ACTIONS and key in self._pending:
            return  # 防重入：同一服务已有未结束的 job
        if (
            action in _CONFIRM_ACTIONS
            and scope == "system"
            and getattr(self._cfg, "confirm_destructive", True)
        ):
            self._confirm_destructive(scope, unit, action)
            return
        self._dispatch(scope, unit, action)

    # ---- 批量操作（M4，§7.1 / §7.3）----

    def batch_request(self, action: str, keys) -> None:
        """批量入口：keys 为选中的 (scope, unit) 集合；action ∈ start|stop|restart。

        §7.3：含系统级且 action ∈ stop/restart 且 confirm_destructive → AlertDialog；
        §7.1：首次系统级批量前预告 polkit 授权；顺序执行、逐条审计由 controller 负责。
        """
        if action not in _JOB_ACTIONS:
            self._toast(f"未知批量操作：{action}", True)
            return
        items = sorted(set(keys))
        if not items or self._batch_running:
            return  # 空选择 / 上一批未结束：防重入
        has_system = any(scope == "system" for scope, _ in items)
        if (
            action in _CONFIRM_ACTIONS
            and has_system
            and getattr(self._cfg, "confirm_destructive", True)
        ):
            self._confirm_batch(action, items)
            return
        self._dispatch_batch(action, items)

    def _confirm_batch(self, action: str, items: list) -> None:
        verb = _VERBS[action]
        dlg = self._make_alert()
        dlg.set_heading(f"确认{verb} {len(items)} 个服务？")
        lines = "\n".join(
            f"• {self._name_getter(scope, unit)}（{'系统级' if scope == 'system' else '用户级'}）"
            for scope, unit in items
        )
        body = lines
        if not self._polkit_noted:
            body += "\n\n其中系统级服务将请求管理员授权（polkit）；授权后本会话内不再弹窗。"
        dlg.set_body(body)
        dlg.add_response("cancel", "取消")
        dlg.add_response("confirm", verb)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")
        dlg.set_response_appearance("confirm", Adw.ResponseAppearance.DESTRUCTIVE)
        parent = self._parent_getter() if self._parent_getter else None
        if parent is not None:
            dlg.set_transient_for(parent)

        def on_response(_d, response) -> None:
            if response == "confirm":
                self._dispatch_batch(action, items)

        dlg.connect("response", on_response)
        dlg.present()

    def _dispatch_batch(self, action: str, items: list) -> None:
        verb = _VERBS[action]
        self._batch_running = True
        if any(scope == "system" for scope, _ in items):
            self._polkit_noted = True  # §7.1：本会话后续批量不再预告

        def on_item(i, scope, unit, ok, kind, detail):
            key = (scope, unit)
            if ok:
                # job 已入队 → 行 spinner + 30s 兜底（与单操作一致）
                self._set_pending(key, True)
                return
            name = self._name_getter(scope, unit)
            if kind == "denied":
                self._toast(f"{name}：未获得管理员授权（{detail or '被拒绝'}）", True)
            elif kind == "start-limit":
                self._toast(f"{name}：启动频率超限，可在详情面板重置失败状态", True)
            else:
                self._toast(f"{name}：批量{verb}失败（{detail or '未知错误'}）", True)

        def on_done(results):
            self._batch_running = False
            ok_n = sum(1 for r in results if r[3])
            if ok_n == len(results):
                self._toast(f"批量{verb}完成：{ok_n} 个全部成功")
            else:
                self._toast(f"批量{verb}完成：成功 {ok_n}/{len(results)}", True)

        self._controller.batch_job(action, items, on_item, on_done)

    # ---- 确认矩阵 ----

    def _make_alert(self):
        """对话框工厂（测试可替换）。"""
        return Adw.AlertDialog()

    def _confirm_destructive(self, scope: str, unit: str, action: str) -> None:
        verb = "停止" if action == "stop" else "重启"
        dlg = self._make_alert()
        dlg.set_heading(f"确认{verb}系统服务？")
        dlg.set_body(
            f"「{self._name_getter(scope, unit)}」是系统级服务，{verb}可能影响系统功能。"
        )
        dlg.add_response("cancel", "取消")
        dlg.add_response("confirm", verb)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")
        parent = self._parent_getter() if self._parent_getter else None
        if parent is not None:
            dlg.set_transient_for(parent)

        def on_response(_d, response) -> None:
            if response == "confirm":
                self._dispatch(scope, unit, action)

        dlg.connect("response", on_response)
        dlg.present()

    def _show_denied(self, scope: str, unit: str, action: str, detail: str | None) -> None:
        dlg = self._make_alert()
        dlg.set_heading("需要管理员授权")
        body = "操作系统级服务需要管理员授权（polkit）。"
        if detail:
            body += f"\n{detail}"
        dlg.set_body(body)
        dlg.add_response("cancel", "取消")
        dlg.add_response("retry", "重试")
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")
        parent = self._parent_getter() if self._parent_getter else None
        if parent is not None:
            dlg.set_transient_for(parent)

        def on_response(_d, response) -> None:
            if response == "retry":
                self._dispatch(scope, unit, action)

        dlg.connect("response", on_response)
        dlg.present()

    # ---- 派发与结果 ----

    def _dispatch(self, scope: str, unit: str, action: str) -> None:
        def cb(ok, kind, detail, job_path):
            self._on_result((scope, unit), action, ok, kind, detail, job_path)

        c = self._controller
        if action == "start":
            c.start(scope, unit, cb)
        elif action == "stop":
            c.stop(scope, unit, cb)
        elif action == "restart":
            c.restart(scope, unit, cb)
        elif action == "enable":
            c.set_enabled(scope, unit, True, cb)
        elif action == "disable":
            c.set_enabled(scope, unit, False, cb)
        elif action == "reset-failed":
            c.reset_failed(scope, unit, cb)
        else:
            self._toast(f"未知操作：{action}", True)

    def _on_result(self, key, action, ok, kind, detail, job_path) -> None:
        scope, unit = key
        name = self._name_getter(scope, unit)
        if not ok:
            if kind == "denied":
                self._show_denied(scope, unit, action, detail)
            elif kind == "start-limit":
                self._toast(f"{name}：启动频率超限，可在详情面板重置失败状态", True)
            else:
                self._toast(f"{name} 操作失败：{detail or '未知错误'}", True)
            return
        if action == "enable":
            self._toast(f"{name} 已设为自启动")
        elif action == "disable":
            self._toast(f"{name} 已取消自启动")
        elif action == "reset-failed":
            self._toast(f"{name} 失败状态已重置")
        if action in _JOB_ACTIONS and job_path:
            self._set_pending(key, True)

    # ---- pending 生命周期 ----

    def _set_pending(self, key, pending: bool) -> None:
        row = self._rows.get(key)
        if pending:
            # 快 job 竞态：JobRemoved 已先于登记到达 → 不进 pending（无 spinner、无 30s 超时）
            if time.monotonic() - self._recent_done.get(key, 0.0) < self._RECENT_DONE_WINDOW_S:
                return
            self._pending.add(key)
            if row is not None:
                row.set_pending(True)
            # 30s 兜底：job 信号丢失/超时也能回退
            tid = GLib.timeout_add_seconds(
                self.PENDING_TIMEOUT_S, self._on_timeout, key
            )
            self._timeouts[key] = tid
        else:
            self._clear_pending(key)

    def _clear_pending(self, key) -> None:
        self._pending.discard(key)
        tid = self._timeouts.pop(key, None)
        if tid:
            GLib.source_remove(tid)
        row = self._rows.get(key)
        if row is not None and row.pending:
            row.set_pending(False)

    def _on_timeout(self, key) -> bool:
        self._timeouts.pop(key, None)
        if key not in self._pending:
            return False  # 已正常完成
        self._pending.discard(key)
        row = self._rows.get(key)
        if row is not None:
            row.set_pending(False)
        scope, unit = key
        self._toast(
            f"{self._name_getter(scope, unit)} 操作超时（{self.PENDING_TIMEOUT_S} 秒），请检查服务状态",
            True,
        )
        return False

    def job_finished(self, scope: str, unit: str, result: str) -> None:
        """monitor.on_job → 这里。result ∈ done|failed|canceled|timeout|..."""
        key = (scope, unit)
        now = time.monotonic()
        # 即使当前不在 pending 也记录完成时刻（快 job 可能先于登记完成）；窗口外条目顺手剪除
        self._recent_done[key] = now
        self._recent_done = {
            k: t for k, t in self._recent_done.items()
            if now - t < self._RECENT_DONE_WINDOW_S
        }
        if key not in self._pending:
            return  # 不是本中枢发起的 job（或已超时回退）
        self._clear_pending(key)
        if result == "done":
            return
        if result == "canceled":
            return  # 用户/系统取消，不算错误
        # failed / timeout / 其他 → 读 Result/StatusText 提示
        name = self._name_getter(scope, unit)

        def on_props(props):
            detail = props.get("Result") or props.get("StatusText") or ""
            low = str(detail).lower()
            if "start-limit" in low or "start request repeated" in low:
                self._toast(f"{name}：启动频率超限，可在详情面板重置失败状态", True)
            else:
                self._toast(f"{name}：操作未成功（{detail or result}）", True)

        read_unit_properties(scope, unit, on_props)
