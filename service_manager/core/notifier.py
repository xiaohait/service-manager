"""异常通知（DESIGN.md §4.4）。

- 触发：monitor 边沿检测 active→failed（on_failed 回调，主线程）；
- 实现：libnotify（gi Notify 0.7）；标题「服务异常：<别名或 unit 名>」，
  正文含 SubState + 最近日志摘要（log_provider 可选注入）；
- 防抖：同一 unit 5 秒内不重复（restart 风暴防护）；
- 点击通知：libnotify 无点击回调（宿主实测 0.7 typelib 仅 closed 信号），
  点击行为由桌面环境处理（可能聚焦应用窗口）；打开详情面板 = 主窗口点服务行；
- 降级：通知不可用（无通知服务/未安装）→ on_fallback(title, body)（应用内 Toast），不抛错；
- 配置：notify_enabled() 读 config.notify.on_failure（默认开）。
"""
from __future__ import annotations

import sys
import time
from typing import Callable

DEBOUNCE_SECONDS = 5.0


class Notifier:
    def __init__(
        self,
        alias_getter: Callable[[str, str], str | None] | None = None,
        log_provider: Callable[[str, str], str] | None = None,
        on_fallback: Callable[[str, str], None] | None = None,
        notify_enabled: Callable[[], bool] | None = None,
    ) -> None:
        self._alias_getter = alias_getter
        self._log_provider = log_provider
        self._on_fallback = on_fallback
        self._notify_enabled = notify_enabled
        self._last: dict[tuple[str, str], float] = {}
        self._notify_ready = False

    def on_failed(self, info) -> None:
        """monitor 的 on_failed 直接绑定到此（info: ServiceInfo）。"""
        if self._notify_enabled is not None and not self._notify_enabled():
            return
        key = (info.scope, info.unit)
        now = time.monotonic()
        if now - self._last.get(key, 0.0) < DEBOUNCE_SECONDS:
            return  # 防抖：5 秒内同一 unit 不重复通知
        self._last[key] = now

        alias = None
        if self._alias_getter is not None:
            try:
                alias = self._alias_getter(info.scope, info.unit)
            except Exception:
                alias = None
        title = f"服务异常：{alias or info.unit}"

        body = f"状态：{info.active_state} / {info.sub_state}"
        if self._log_provider is not None:
            try:
                line = self._log_provider(info.scope, info.unit)
            except Exception:
                line = ""
            if line:
                body += f"\n最近日志：{line}"

        self._send(title, body, key)

    def clear_debounce(self, scope: str, unit: str) -> None:
        self._last.pop((scope, unit), None)

    # ---- 内部 ----

    def _send(self, title: str, body: str, key: tuple[str, str]) -> None:
        try:
            self._send_libnotify(title, body, key)
        except Exception as exc:  # noqa: BLE001 —— 无通知服务/未安装都走降级
            print(f"[notifier] 桌面通知不可用，降级应用内提示: {exc}", file=sys.stderr)
            if self._on_fallback is not None:
                try:
                    self._on_fallback(title, body)
                except Exception:
                    pass

    def _send_libnotify(self, title: str, body: str, key: tuple[str, str]) -> None:
        import gi

        gi.require_version("Notify", "0.7")
        from gi.repository import Notify

        if not self._notify_ready:
            if not Notify.init("系统服务管理器"):
                raise RuntimeError("Notify.init 失败")
            self._notify_ready = True

        n = Notify.Notification.new(title, body, "dialog-error-symbolic")
        # 宿主实测（2026-12-18）：本机 libnotify 无 "clicked" 信号（仅 "closed"），
        # connect("clicked") 抛 unknown signal name 会让整条通知走降级。
        # libnotify 不提供点击回调——点击行为由桌面环境处理（见模块 docstring）。
        n.show()
