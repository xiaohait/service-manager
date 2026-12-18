"""notifier 测试（DESIGN.md §4.4）：防抖、配置开关、降级。"""
from __future__ import annotations

import time

from service_manager.core.notifier import DEBOUNCE_SECONDS, Notifier
from service_manager.core.scanner import ServiceInfo


def make_info(unit="openclaw-gateway.service", scope="user", sub="failed"):
    return ServiceInfo(scope=scope, unit=unit, description="x",
                       active_state="failed", sub_state=sub)


def make_notifier(**kw):
    sent: list[tuple] = []
    fallbacks: list[tuple] = []
    n = Notifier(
        alias_getter=kw.pop("alias_getter", lambda s, u: "网关服务"),
        on_fallback=lambda t, b: fallbacks.append((t, b)),
        **kw,
    )
    n._send_libnotify = lambda title, body, key: sent.append((title, body, key))
    return n, sent, fallbacks


def test_failed_sends_notification_with_alias():
    n, sent, _ = make_notifier()
    n.on_failed(make_info())
    assert len(sent) == 1
    title, body, key = sent[0]
    assert title == "服务异常：网关服务"
    assert "failed" in body
    assert key == ("user", "openclaw-gateway.service")


def test_debounce_within_5s():
    n, sent, _ = make_notifier()
    n.on_failed(make_info())
    n.on_failed(make_info())  # restart 风暴：5 秒内第二次应被防抖
    n.on_failed(make_info())
    assert len(sent) == 1


def test_debounce_expires_after_window(monkeypatch):
    n, sent, _ = make_notifier()
    n.on_failed(make_info())
    assert len(sent) == 1
    # 把上次通知时间拨回窗口之外
    key = ("user", "openclaw-gateway.service")
    n._last[key] = time.monotonic() - DEBOUNCE_SECONDS - 1
    n.on_failed(make_info())
    assert len(sent) == 2


def test_notify_disabled_by_config():
    n, sent, _ = make_notifier(notify_enabled=lambda: False)
    n.on_failed(make_info())
    assert sent == []


def test_fallback_when_libnotify_unavailable():
    fallbacks_seen: list[tuple] = []
    n = Notifier(
        alias_getter=lambda s, u: None,
        on_fallback=lambda t, b: fallbacks_seen.append((t, b)),
    )

    def boom(title, body, key):
        raise RuntimeError("no notification server")

    n._send_libnotify = boom
    n.on_failed(make_info(unit="x.service"))
    assert len(fallbacks_seen) == 1
    title, body = fallbacks_seen[0]
    assert "x.service" in title  # 无别名时回退 unit 名
    assert "failed" in body


def test_log_provider_included_in_body():
    n, sent, _ = make_notifier(log_provider=lambda s, u: "OOM killed")
    n.on_failed(make_info())
    assert "OOM killed" in sent[0][1]
