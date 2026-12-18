"""OperationHub 测试（DESIGN.md §4.2 / §7.3 / §9.1）：确认矩阵、pending、超时、提示。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import service_manager.ops as ops_mod
from service_manager.core.scanner import ServiceInfo
from service_manager.ops import OperationHub
from service_manager.widgets.servicerow import ServiceRow


# ---- 假件 ----


class FakeDialog:
    def __init__(self):
        self.heading = ""
        self.body = ""
        self.responses: list[tuple[str, str]] = []
        self.default = None
        self.close = None
        self.appearance: dict = {}
        self.presented = False
        self.transient = None
        self._handlers: dict = {}

    def set_heading(self, h):
        self.heading = h

    def set_body(self, b):
        self.body = b

    def add_response(self, rid, label):
        self.responses.append((rid, label))

    def set_default_response(self, r):
        self.default = r

    def set_close_response(self, r):
        self.close = r

    def set_response_appearance(self, rid, ap):
        self.appearance[rid] = ap

    def set_transient_for(self, w):
        self.transient = w

    def connect(self, sig, fn):
        self._handlers[sig] = fn

    def present(self):
        self.presented = True

    def respond(self, rid):
        fn = self._handlers.get("response")
        if fn:
            fn(self, rid)


class FakeController:
    """记录调用；可脚本化 on_result 回调。"""

    def __init__(self):
        self.calls: list[tuple[str, str, str]] = []  # (method, scope, unit)
        self.cbs: dict[tuple, tuple] = {}  # (method, scope, unit) -> (cb, args)
        self.batches: list[tuple[str, list]] = []  # (action, items)
        self.batch_fail_at: int | None = None  # 第 i 条批量项失败（None=全部成功）

    def _rec(self, method, scope, unit, cb, *extra):
        self.calls.append((method, scope, unit))
        self.cbs[(method, scope, unit)] = (cb, extra)

    def start(self, scope, unit, cb):
        self._rec("start", scope, unit, cb)

    def stop(self, scope, unit, cb):
        self._rec("stop", scope, unit, cb)

    def restart(self, scope, unit, cb):
        self._rec("restart", scope, unit, cb)

    def set_enabled(self, scope, unit, enabled, cb):
        self._rec("set_enabled", scope, unit, cb, enabled)

    def reset_failed(self, scope, unit, cb):
        self._rec("reset_failed", scope, unit, cb)

    def fire(self, method, scope, unit, ok=True, kind=None, detail=None, job_path=None):
        cb, extra = self.cbs[(method, scope, unit)]
        cb(ok, kind, detail, job_path)

    def batch_job(self, action, items, on_item, on_done):
        """同步模拟批量：逐条回调 + 收尾（batch_fail_at 控制第几条失败）。"""
        items = list(items)
        self.batches.append((action, items))
        results = []
        for i, (scope, unit) in enumerate(items):
            if self.batch_fail_at == i:
                ok, kind, detail = False, "failed", "boom"
            else:
                ok, kind, detail = True, None, None
            results.append((i, scope, unit, ok, kind, detail, "/job/1"))
            on_item(i, scope, unit, ok, kind, detail)
        on_done(results)


class FakeRow(ServiceRow):
    """记录 pending 变化。"""

    def __init__(self, info):
        super().__init__(info)
        self.pending_changes: list[bool] = []

    def set_pending(self, pending):
        self.pending_changes.append(bool(pending))
        super().set_pending(pending)


def make_row(scope="system", unit="ssh.service", **kw) -> FakeRow:
    base = dict(scope=scope, unit=unit, description="d", load_state="loaded")
    base.update(kw)
    return FakeRow(ServiceInfo(**base))


@pytest.fixture
def hub_env(monkeypatch):
    toasts: list[tuple[str, bool]] = []
    dialogs: list[FakeDialog] = []
    ctrl = FakeController()
    cfg = SimpleNamespace(confirm_destructive=True)

    def fake_make_alert(self):
        d = FakeDialog()
        dialogs.append(d)
        return d

    monkeypatch.setattr(OperationHub, "_make_alert", fake_make_alert)
    # read_unit_properties 同步化
    monkeypatch.setattr(
        ops_mod, "read_unit_properties",
        lambda scope, unit, on_done: on_done({"Result": "start-limit-hit", "StatusText": ""}),
    )
    hub = OperationHub(
        controller=ctrl,
        cfg=cfg,
        toast=lambda text, error=False: toasts.append((text, error)),
        name_getter=lambda s, u: f"别名-{u}",
        parent_getter=lambda: None,
    )
    return SimpleNamespace(hub=hub, ctrl=ctrl, toasts=toasts, dialogs=dialogs, cfg=cfg)


# ---- 确认矩阵（§7.3）----


def test_system_stop_requires_confirm(hub_env):
    hub_env.hub.request("system", "ssh.service", "stop")
    assert hub_env.ctrl.calls == []          # 未直接派发
    assert len(hub_env.dialogs) == 1         # 弹了确认框
    assert "停止" in hub_env.dialogs[0].heading


def test_confirm_cancel_does_not_dispatch(hub_env):
    hub_env.hub.request("system", "ssh.service", "stop")
    hub_env.dialogs[0].respond("cancel")
    assert hub_env.ctrl.calls == []


def test_confirm_confirm_dispatches(hub_env):
    hub_env.hub.request("system", "ssh.service", "stop")
    hub_env.dialogs[0].respond("confirm")
    assert hub_env.ctrl.calls == [("stop", "system", "ssh.service")]


def test_system_restart_confirm(hub_env):
    hub_env.hub.request("system", "ssh.service", "restart")
    assert len(hub_env.dialogs) == 1
    assert "重启" in hub_env.dialogs[0].heading


def test_confirm_off_dispatches_directly(hub_env):
    hub_env.cfg.confirm_destructive = False
    hub_env.hub.request("system", "ssh.service", "stop")
    assert hub_env.ctrl.calls == [("stop", "system", "ssh.service")]
    assert hub_env.dialogs == []


def test_user_stop_no_confirm(hub_env):
    hub_env.hub.request("user", "dsh-web.service", "stop")
    assert hub_env.ctrl.calls == [("stop", "user", "dsh-web.service")]
    assert hub_env.dialogs == []


def test_start_enable_never_confirm(hub_env):
    for action in ("start", "enable", "disable", "reset-failed"):
        hub_env.hub.request("system", "ssh.service", action)
    assert hub_env.dialogs == []
    methods = [c[0] for c in hub_env.ctrl.calls]
    assert methods == ["start", "set_enabled", "set_enabled", "reset_failed"]


# ---- pending 生命周期 ----


def test_job_op_sets_pending_and_job_done_clears(hub_env):
    row = make_row()
    hub_env.hub.register_row(row.key, row)
    hub_env.hub.request("system", "ssh.service", "start")
    hub_env.ctrl.fire("start", "system", "ssh.service", job_path="/job/1")
    assert row.pending_changes == [True]

    hub_env.hub.job_finished("system", "ssh.service", "done")
    assert row.pending_changes == [True, False]


def test_reentry_blocked_while_pending(hub_env):
    row = make_row()
    hub_env.hub.register_row(row.key, row)
    hub_env.hub.request("system", "ssh.service", "start")
    hub_env.ctrl.fire("start", "system", "ssh.service", job_path="/job/1")
    hub_env.hub.request("system", "ssh.service", "start")  # pending 中再点 → 忽略
    assert len(hub_env.ctrl.calls) == 1


def test_job_failed_shows_toast_with_result(hub_env):
    row = make_row()
    hub_env.hub.register_row(row.key, row)
    hub_env.hub.request("system", "ssh.service", "start")
    hub_env.ctrl.fire("start", "system", "ssh.service", job_path="/job/1")
    hub_env.hub.job_finished("system", "ssh.service", "failed")
    assert row.pending_changes == [True, False]
    assert len(hub_env.toasts) == 1
    text, error = hub_env.toasts[0]
    assert error is True
    # Result=start-limit-hit → 走 start-limit 分支：固定建议文案
    assert "启动频率超限" in text
    assert "重置失败状态" in text


def test_job_failed_generic_result_shows_detail(hub_env, monkeypatch):
    monkeypatch.setattr(
        ops_mod, "read_unit_properties",
        lambda scope, unit, on_done: on_done({"Result": "exit-code", "StatusText": ""}),
    )
    row = make_row()
    hub_env.hub.register_row(row.key, row)
    hub_env.hub.request("system", "ssh.service", "start")
    hub_env.ctrl.fire("start", "system", "ssh.service", job_path="/job/9")
    hub_env.hub.job_finished("system", "ssh.service", "failed")
    text, error = hub_env.toasts[0]
    assert error is True
    assert "exit-code" in text  # 非 start-limit：显示原始 Result


def test_job_canceled_silent(hub_env):
    hub_env.cfg.confirm_destructive = False
    row = make_row()
    hub_env.hub.register_row(row.key, row)
    hub_env.hub.request("system", "ssh.service", "stop")
    hub_env.ctrl.fire("stop", "system", "ssh.service", job_path="/job/2")
    hub_env.hub.job_finished("system", "ssh.service", "canceled")
    assert row.pending_changes == [True, False]
    assert hub_env.toasts == []


def test_timeout_reverts_pending(hub_env):
    row = make_row()
    hub_env.hub.register_row(row.key, row)
    hub_env.hub.request("system", "ssh.service", "start")
    hub_env.ctrl.fire("start", "system", "ssh.service", job_path="/job/3")
    assert hub_env.hub._on_timeout(row.key) is False  # 手动触发超时
    assert row.pending_changes == [True, False]
    assert len(hub_env.toasts) == 1
    assert "超时" in hub_env.toasts[0][0]


def test_unregister_row_cleans_pending(hub_env):
    row = make_row()
    hub_env.hub.register_row(row.key, row)
    hub_env.hub.request("system", "ssh.service", "start")
    hub_env.ctrl.fire("start", "system", "ssh.service", job_path="/job/4")
    hub_env.hub.unregister_row(row.key)
    assert row.key not in hub_env.hub._pending
    assert row.key not in hub_env.hub._timeouts


# ---- 结果提示 ----


def test_denied_shows_alert_with_retry(hub_env):
    hub_env.hub.request("system", "ssh.service", "start")
    hub_env.ctrl.fire("start", "system", "ssh.service", ok=False, kind="denied", detail="Access denied")
    assert len(hub_env.dialogs) == 1
    assert "管理员授权" in hub_env.dialogs[0].heading
    # 重试 → 重新派发
    hub_env.dialogs[0].respond("retry")
    assert len(hub_env.ctrl.calls) == 2


def test_failed_toast(hub_env):
    hub_env.cfg.confirm_destructive = False
    hub_env.hub.request("system", "ssh.service", "stop")
    hub_env.ctrl.fire("stop", "system", "ssh.service", ok=False, kind="failed", detail="boom")
    assert len(hub_env.toasts) == 1
    assert "boom" in hub_env.toasts[0][0]
    assert hub_env.toasts[0][1] is True


def test_enable_success_toast_no_pending(hub_env):
    row = make_row()
    hub_env.hub.register_row(row.key, row)
    hub_env.hub.request("user", "dsh-web.service", "enable")
    hub_env.ctrl.fire("set_enabled", "user", "dsh-web.service", ok=True)
    assert row.pending_changes == []       # enable 不进 pending
    assert any("自启动" in t for t, _ in hub_env.toasts)


# ---- 批量操作（M4，§7.1 / §7.3）----


def test_batch_user_scope_dispatches_without_dialog(hub_env):
    hub_env.hub.batch_request("stop", [("user", "a.service")])
    assert hub_env.ctrl.batches == [("stop", [("user", "a.service")])]
    assert hub_env.dialogs == []  # 用户级默认不弹确认（§7.3）
    assert any("全部成功" in t and not e for t, e in hub_env.toasts)


def test_batch_system_stop_shows_confirm_with_polkit_note(hub_env):
    hub_env.hub.batch_request(
        "stop", [("system", "ssh.service"), ("user", "a.service")]
    )
    assert hub_env.ctrl.batches == []  # 确认前不派发
    dlg = hub_env.dialogs[0]
    assert "确认停止 2 个服务" in dlg.heading
    assert "ssh.service" in dlg.body and "a.service" in dlg.body
    assert "将请求管理员授权" in dlg.body  # §7.1 首次预告
    dlg.respond("confirm")
    assert hub_env.ctrl.batches == [
        ("stop", [("system", "ssh.service"), ("user", "a.service")])
    ]


def test_batch_confirm_cancel_no_dispatch(hub_env):
    hub_env.hub.batch_request("stop", [("system", "ssh.service")])
    hub_env.dialogs[0].respond("cancel")
    assert hub_env.ctrl.batches == []


def test_batch_confirm_destructive_false_skips_dialog(hub_env):
    hub_env.cfg.confirm_destructive = False
    hub_env.hub.batch_request("stop", [("system", "ssh.service")])
    assert hub_env.dialogs == []
    assert hub_env.ctrl.batches == [("stop", [("system", "ssh.service")])]


def test_batch_polkit_note_only_first_time(hub_env):
    hub_env.hub.batch_request("stop", [("system", "ssh.service")])
    assert "将请求管理员授权" in hub_env.dialogs[0].body
    hub_env.dialogs[0].respond("confirm")
    hub_env.hub.batch_request("stop", [("system", "ssh.service")])
    # 会话内 polkit 已缓存 → 不再预告（§7.1）
    assert "将请求管理员授权" not in hub_env.dialogs[1].body


def test_batch_reentry_guard(hub_env):
    class HangCtl(FakeController):
        def batch_job(self, action, items, on_item, on_done):
            self.batches.append((action, list(items)))  # 不回调 → 模拟进行中

    hub_env.hub._controller = HangCtl()
    hub_env.hub.batch_request("start", [("user", "a.service")])
    n = len(hub_env.hub._controller.batches)
    hub_env.hub.batch_request("start", [("user", "b.service")])
    assert len(hub_env.hub._controller.batches) == n  # 防重入


def test_batch_partial_failure_toasts(hub_env):
    hub_env.ctrl.batch_fail_at = 0
    hub_env.hub.batch_request("stop", [("user", "a.service"), ("user", "b.service")])
    assert any("批量停止失败" in t and e for t, e in hub_env.toasts)  # 逐条失败提示
    assert any("成功 1/2" in t and e for t, e in hub_env.toasts)     # 收尾计数


# ---- M4 宿主回归：快 job 的 pending 竞态（JobRemoved 先于登记到达）----


def test_fast_job_finishes_before_pending_registered(hub_env):
    """/bin/false 类 unit 秒失败：JobRemoved 先于 _set_pending → 不进 pending，
    不挂 spinner、不埋 30s 超时（否则误弹「操作超时」）。"""
    hub_env.hub.job_finished("user", "fast.service", "failed")
    hub_env.hub._set_pending(("user", "fast.service"), True)
    assert ("user", "fast.service") not in hub_env.hub._pending
    assert ("user", "fast.service") not in hub_env.hub._timeouts


def test_slow_job_pending_still_tracked(hub_env):
    """正常流程不受影响：先登记 pending，后 JobRemoved → 照常清除。"""
    hub_env.hub._set_pending(("user", "slow.service"), True)
    assert ("user", "slow.service") in hub_env.hub._pending
    hub_env.hub.job_finished("user", "slow.service", "done")
    assert ("user", "slow.service") not in hub_env.hub._pending
    assert ("user", "slow.service") not in hub_env.hub._timeouts
