#!/usr/bin/env bash
# tests/host_check.sh — 宿主会话集成测试（DESIGN.md §9.2 / §9.4）
#
# ╔═══════════════════════════════════════════════════════════════════════╗
# ║  必须在宿主会话运行！DSH bwrap 沙箱内 systemctl --user 不可达（§2 警告1） ║
# ║  严禁本脚本触碰 dsh-web.service —— 它是当前会话 Web GUI 的载体（§2 警告2） ║
# ╚═══════════════════════════════════════════════════════════════════════╝
set -euo pipefail

cd "$(dirname "$0")/.."

PASS=0
FAIL=0
ok()   { echo "  ✅ $1"; PASS=$((PASS + 1)); }
fail() { echo "  ❌ $1"; FAIL=$((FAIL + 1)); }
check() { if eval "$2"; then ok "$1"; else fail "$1"; fi; }

# ---- 一次性测试 unit（§9.2）；trap 保证异常退出也清理 ----
UNIT_USER="svc-mgr-test-$$.service"
UNIT_FAIL="svc-mgr-test-fail-$$.service"
UNIT_DIR="$HOME/.config/systemd/user"
cleanup() {
  systemctl --user stop "$UNIT_USER" "$UNIT_FAIL" 2>/dev/null || true
  systemctl --user disable "$UNIT_USER" "$UNIT_FAIL" 2>/dev/null || true
  rm -f "$UNIT_DIR/$UNIT_USER" "$UNIT_DIR/$UNIT_FAIL"
  systemctl --user daemon-reload 2>/dev/null || true
}
trap cleanup EXIT

echo "== 0. 环境前置 =="
check "systemctl --user 可用" "systemctl --user show-environment >/dev/null 2>&1"

# R1 黑名单断言（§9.2 / 风险表 R1）：操作对象严禁涉及 dsh-web（当前会话载体）
case "$UNIT_USER $UNIT_FAIL" in
  *dsh-web*|*dsh_web*)
    echo "❌ R1 断言失败：测试 unit 涉及 dsh-web"; exit 1 ;;
esac
ok "R1 黑名单断言通过（测试 unit 不涉及 dsh-web）"

echo "== 1. 写入测试 unit 并 daemon-reload（§9.2-1）=="
mkdir -p "$UNIT_DIR"
cat > "$UNIT_DIR/$UNIT_USER" <<EOF
[Unit]
Description=Service Manager integration test unit
[Service]
ExecStart=/bin/sleep 600
Restart=no
[Install]
WantedBy=default.target
EOF
cat > "$UNIT_DIR/$UNIT_FAIL" <<EOF
[Unit]
Description=Service Manager failed-state test unit
[Service]
ExecStart=/bin/false
Restart=no
[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
check "测试 unit 出现在 list-unit-files" "systemctl --user list-unit-files | grep -q \"^$UNIT_USER\""

# 应用扫描通路（支撑 M1 验收 #1/#2）：Scanner 用户级清单与 systemctl 一致；硬屏蔽样本命中
if python3 - <<'PYEOF'
import json, subprocess, sys
sys.path.insert(0, ".")
from service_manager.core.scanner import Scanner
from service_manager.core.units import is_valid_unit_name

infos, st = Scanner().scan()
if not st["user_ok"]:
    print(f"  ✗ 用户级扫描失败: {st.get('user_error')}")
    sys.exit(1)
app_units = {i.unit for i in infos if i.scope == "user"}
raw = json.loads(subprocess.run(
    ["systemctl", "--user", "list-unit-files", "--type=service", "--output=json"],
    capture_output=True, text=True, check=True).stdout)
sys_names = {d.get("unit_file") for d in raw if isinstance(d, dict)}
sys_valid = {n for n in sys_names if isinstance(n, str) and is_valid_unit_name(n)}
if app_units != sys_valid:
    print(f"  ✗ 清单不一致: Scanner={len(app_units)} systemctl(过滤后)={len(sys_valid)} 原始={len(sys_names)}")
    dropped = sorted(sys_valid - app_units)
    extra = sorted(app_units - sys_valid)
    if dropped:
        print("    Scanner 缺少:", dropped[:8])
    if extra:
        print("    Scanner 多出:", extra[:8])
    sys.exit(1)
print(f"  一致（{len(app_units)} 个用户级服务）")
PYEOF
then
  ok "App Scanner 用户级清单与 systemctl 一致"
else
  fail "App Scanner 用户级清单与 systemctl 一致"
fi

check "硬屏蔽样本可见且被屏蔽（存在者）" "
  python3 -c '
from service_manager.core.scanner import Scanner
infos, st = Scanner().scan()
present = {i.unit for i in infos}
required = {\"systemd-journald.service\", \"dbus.service\", \"ssh.service\", \"NetworkManager.service\"}
blocked = {i.unit for i in infos if i.blocked}
missing_present = required & present - blocked
absent = required - present
if missing_present:
    print(\"未屏蔽:\", sorted(missing_present)); raise SystemExit(1)
if absent:
    print(\"本机不存在(跳过):\", sorted(absent))
raise SystemExit(0)'"

echo "== 2. start / stop / restart 状态机（§9.2-2）=="
systemctl --user start "$UNIT_USER"
astate=""; sstate=""
for _ in $(seq 1 25); do
  # 注意：两个 -p 合并输出经 tr 后带尾随空格，必须分属性比较
  astate=$(systemctl --user show -p ActiveState --value "$UNIT_USER" 2>/dev/null)
  sstate=$(systemctl --user show -p SubState --value "$UNIT_USER" 2>/dev/null)
  [ "$astate" = "active" ] && [ "$sstate" = "running" ] && break
  sleep 0.2
done
check "start → active/running" '[ "$astate" = "active" ] && [ "$sstate" = "running" ]'

# restart 验证：NRestarts 只统计自动重启（手动 restart 不增加），
# 改用主进程身份（ExecMainPID / ExecMainStartTimestamp）变化证明真实重启
pid_before=$(systemctl --user show -p ExecMainPID --value "$UNIT_USER")
ts_before=$(systemctl --user show -p ExecMainStartTimestamp --value "$UNIT_USER")
systemctl --user restart "$UNIT_USER"
for _ in $(seq 1 25); do
  st2=$(systemctl --user show -p ActiveState --value "$UNIT_USER" 2>/dev/null)
  [ "$st2" = "active" ] && break
  sleep 0.2
done
pid_after=$(systemctl --user show -p ExecMainPID --value "$UNIT_USER")
ts_after=$(systemctl --user show -p ExecMainStartTimestamp --value "$UNIT_USER")
check "restart → 进程身份变化（PID $pid_before→$pid_after）" \
  '[ "$pid_after" != "$pid_before" ] || [ "$ts_after" != "$ts_before" ]'

systemctl --user stop "$UNIT_USER"
sleep 0.3
check "stop → inactive" '[ "$(systemctl --user show -p ActiveState --value "$UNIT_USER")" = "inactive" ]'

echo "== 3. enable / disable 符号链接（§9.2-3）=="
systemctl --user enable "$UNIT_USER"
check "enable → .wants 符号链接存在" \
  "find \"$UNIT_DIR\" -path '*.wants/$UNIT_USER' | grep -q ."
systemctl --user disable "$UNIT_USER"
check "disable → .wants 符号链接消失" \
  "! find \"$UNIT_DIR\" -path '*.wants/$UNIT_USER' | grep -q ."

echo "== 4. failed 态（§9.2-4，供 M4 通知测试）=="
systemctl --user start "$UNIT_FAIL" 2>/dev/null || true
sleep 0.5
check "ExecStart=/bin/false → failed" \
  '[ "$(systemctl --user show -p ActiveState --value "$UNIT_FAIL")" = "failed" ]'

# ══════════ M2 扩展（操作闭环 / 审计 / 日志流）══════════
# 说明：Controller 回调经 GLib.idle_add 派发，内嵌脚本需自旋主上下文。

echo "== 5. M2 · Controller 操作闭环（App 代码通路）+ 审计日志 =="
if python3 - "$UNIT_USER" <<'PYEOF'
import json, subprocess, sys, tempfile, time
from pathlib import Path

import gi
gi.require_version("Gio", "2.0")
from gi.repository import GLib

from service_manager.core.audit import AuditLog
from service_manager.core.controller import Controller

unit = sys.argv[1]
audit_path = Path(tempfile.mkdtemp(prefix="svc-mgr-audit-")) / "audit.log"
ctrl = Controller(audit=AuditLog(audit_path))
ctx = GLib.MainContext.default()

def pump_until(pred, timeout=10.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        while ctx.pending():
            ctx.iteration(False)
        if pred():
            return True
        time.sleep(0.05)
    return False

results = {}
def cb(name):
    def f(ok, kind, detail, job_path):
        results[name] = (ok, kind, detail, job_path)
    return f

def show(prop):
    return subprocess.run(
        ["systemctl", "--user", "show", "-p", prop, "--value", unit],
        capture_output=True, text=True,
    ).stdout.strip()

errors = []

ctrl.start("user", unit, cb("start"))
if not pump_until(lambda: "start" in results):
    errors.append("start 回调超时")
elif not results["start"][0]:
    errors.append(f"start 失败: {results['start']}")
if not pump_until(lambda: show("ActiveState") == "active", 5):
    errors.append("start 后未达 active")

pid0 = show("ExecMainPID")
ts0 = show("ExecMainStartTimestamp")
ctrl.restart("user", unit, cb("restart"))
if not pump_until(lambda: "restart" in results):
    errors.append("restart 回调超时")
elif not results["restart"][0]:
    errors.append(f"restart 失败: {results['restart']}")
if not pump_until(lambda: show("ActiveState") == "active", 5):
    errors.append("restart 后未达 active")
# NRestarts 只计自动重启，手动 restart 不增加——用进程身份变化验证
pid1 = show("ExecMainPID")
ts1 = show("ExecMainStartTimestamp")
if pid1 == pid0 and ts1 == ts0:
    errors.append("restart 后进程身份未变（PID/启动时间均未变化）")

ctrl.stop("user", unit, cb("stop"))
if not pump_until(lambda: "stop" in results):
    errors.append("stop 回调超时")
elif not results["stop"][0]:
    errors.append(f"stop 失败: {results['stop']}")
if not pump_until(lambda: show("ActiveState") == "inactive", 5):
    errors.append("stop 后未达 inactive")

lines = [l for l in audit_path.read_text(encoding="utf-8").splitlines() if l.strip()]
if len(lines) < 3:
    errors.append(f"审计日志行数不足（{len(lines)} < 3）")
for l in lines:
    d = json.loads(l)  # 非法 JSON 会抛异常 → 非零退出
    for k in ("ts", "scope", "unit", "action", "ok"):
        if k not in d:
            errors.append(f"审计缺字段 {k}: {d}")

if errors:
    print("\n".join(f"  ✗ {e}" for e in errors))
    sys.exit(1)
print(f"  start/restart/stop 成功；进程身份 {pid0}→{pid1}；审计 {len(lines)} 行均为合法 JSON")
PYEOF
then
  ok "M2 Controller 操作闭环 + 审计日志"
else
  fail "M2 Controller 操作闭环 + 审计日志"
fi

echo "== 6. M2 · Controller enable/disable（.wants 符号链接）=="
if python3 - "$UNIT_USER" "$UNIT_DIR" <<'PYEOF'
import subprocess, sys, time
from pathlib import Path

import gi
gi.require_version("Gio", "2.0")
from gi.repository import GLib

from service_manager.core.controller import Controller

unit, unit_dir = sys.argv[1], Path(sys.argv[2])
ctrl = Controller()
ctx = GLib.MainContext.default()

def pump_until(pred, timeout=10.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        while ctx.pending():
            ctx.iteration(False)
        if pred():
            return True
        time.sleep(0.05)
    return False

results = {}
def cb(name):
    def f(ok, kind, detail, job_path):
        results[name] = (ok, kind, detail, job_path)
    return f

def wants_link():
    return any(unit_dir.rglob(f"*.wants/{unit}"))

def show_props(*props):
    r = subprocess.run(
        ["systemctl", "--user", "show", "--value", unit]
        + [arg for p in props for arg in ("-p", p)],
        capture_output=True, text=True,
    )
    return " | ".join(r.stdout.split())

errors = []

# enable：若 systemd 报 NoSuchUnit（unit 不在其视野），打印诊断信息并 daemon-reload 后重试一次
enable_ok = False
for attempt in (1, 2):
    results.clear()
    ctrl.set_enabled("user", unit, True, cb("enable"))
    if not pump_until(lambda: "enable" in results, 10):
        errors.append("enable 回调超时")
        break
    if results["enable"][0]:
        enable_ok = True
        break
    detail = str(results["enable"][2])
    if "NoSuchUnit" in detail and attempt == 1:
        print("  [诊断] enable 报 NoSuchUnit —— 检查 systemd 是否仍认识该 unit：")
        print("   show:", show_props("LoadState", "FragmentPath", "ActiveState"))
        print("   unit 文件存在:", (unit_dir / unit).exists())
        print("   daemon-reload 后重试一次…")
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, text=True)
        time.sleep(0.5)
        continue
    errors.append(f"enable 失败: {results['enable']}")
    break

if enable_ok and not pump_until(wants_link, 5):
    errors.append("enable 后 .wants 符号链接未出现")

ctrl.set_enabled("user", unit, False, cb("disable"))
if not pump_until(lambda: "disable" in results):
    errors.append("disable 回调超时")
elif not results["disable"][0]:
    errors.append(f"disable 失败: {results['disable']}")
if wants_link():
    errors.append("disable 后 .wants 符号链接仍存在")

if errors:
    print("\n".join(f"  ✗ {e}" for e in errors))
    sys.exit(1)
print("  enable → .wants 链接出现；disable → 链接消失")
PYEOF
then
  ok "M2 Controller enable/disable 符号链接"
else
  fail "M2 Controller enable/disable 符号链接"
fi

echo "== 7. M2 · Controller reset_failed（failed → inactive）=="
if python3 - "$UNIT_FAIL" <<'PYEOF'
import subprocess, sys, time

import gi
gi.require_version("Gio", "2.0")
from gi.repository import GLib

from service_manager.core.controller import Controller

unit = sys.argv[1]
ctrl = Controller()
ctx = GLib.MainContext.default()

def pump_until(pred, timeout=10.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        while ctx.pending():
            ctx.iteration(False)
        if pred():
            return True
        time.sleep(0.05)
    return False

def state():
    r = subprocess.run(
        ["systemctl", "--user", "show", "-p", "ActiveState", "--value", unit],
        capture_output=True, text=True,
    )
    return r.stdout.strip()

if state() != "failed":
    print(f"  ✗ 前置失败：{unit} 不是 failed（{state()}）")
    sys.exit(1)

results = {}
ctrl.reset_failed("user", unit, lambda ok, kind, detail, jp: results.update(ok=ok, detail=detail))
if not pump_until(lambda: "ok" in results):
    print("  ✗ reset_failed 回调超时"); sys.exit(1)
if not results["ok"]:
    print(f"  ✗ reset_failed 失败: {results}"); sys.exit(1)
if not pump_until(lambda: state() == "inactive", 5):
    print(f"  ✗ reset_failed 后仍非 inactive（{state()}）"); sys.exit(1)
print("  failed → reset_failed → inactive")
PYEOF
then
  ok "M2 reset_failed 状态清除"
else
  fail "M2 reset_failed 状态清除"
fi

echo "== 8. M2 · LogAdapter 日志流 + 无残留进程 =="
if python3 - "$UNIT_USER" <<'PYEOF'
import subprocess, sys, time

import gi
gi.require_version("Gio", "2.0")
from gi.repository import GLib

from service_manager.core.logadapter import LogAdapter

unit = sys.argv[1]
ctx = GLib.MainContext.default()

def pump(seconds):
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.05)

lines: list[str] = []
ad = LogAdapter("user", unit)
ad.start(lines.append)
pump(2.5)
was_running = ad.running  # running 是 @property，不是方法
ad.stop()
pump(0.5)

errors = []
if not was_running:
    errors.append("LogAdapter 未进入 running")
if not lines:
    errors.append("未收到任何日志行")
if ad.running:
    errors.append("stop 后仍在 running")

# 验收 #5：无残留 journalctl 进程
r = subprocess.run(["pgrep", "-f", f"journalctl.*{unit}"], capture_output=True, text=True)
if r.returncode == 0:
    errors.append(f"残留 journalctl 进程: {r.stdout.strip()}")

if errors:
    print("\n".join(f"  ✗ {e}" for e in errors))
    sys.exit(1)
print(f"  收到 {len(lines)} 行日志；stop 后无残留 journalctl")
PYEOF
then
  ok "M2 LogAdapter 日志流 + 无残留进程"
else
  fail "M2 LogAdapter 日志流 + 无残留进程"
fi

# ══════════ M3 扩展（托盘 / 配置导入导出）══════════

echo "== 9. M3 · 托盘探测 + SNI 端到端注册 =="
if python3 - <<'PYEOF'
import sys
sys.path.insert(0, ".")
from service_manager.core.tray import TrayController, probe_tray

ok, reason = probe_tray()
if not ok:
    print(f"  ✗ 托盘探测失败: {reason}")
    sys.exit(1)
print(f"  探测通过: {reason}")

ctrl = TrayController(
    get_services=lambda: [{
        "label": "host-check",
        "key": ("user", "svc-mgr-test-host.service"),
        "emoji": "⚪",
        "disabled": True,
    }],
    on_show_window=lambda: None,
    on_quit=lambda: None,
    on_service_action=lambda k, a: None,
    on_theme=lambda t: None,
    get_theme=lambda: "auto",
)
if not ctrl.start():
    print(f"  ✗ SNI 注册失败: {ctrl.reason}")
    sys.exit(1)
if not ctrl.started:
    print("  ✗ started 状态异常")
    sys.exit(1)
ctrl.destroy()
print("  SNI 条目注册成功并已干净销毁（托盘图标会短暂出现）")
PYEOF
then
  ok "M3 托盘探测 + SNI 端到端"
else
  fail "M3 托盘探测 + SNI 端到端"
fi

echo "== 10. M3 · 配置导出/导入回环 =="
if python3 - <<'PYEOF'
import json, sys
sys.path.insert(0, ".")
from service_manager.core.config import (
    AppConfig, PanelEntry, cfg_to_dict, parse_config_text,
)

cfg = AppConfig(theme="dark")
cfg.panel.append(PanelEntry(unit="svc-mgr-test-host.service", scope="user", alias="宿主检查"))
text = json.dumps(cfg_to_dict(cfg), ensure_ascii=False)
parsed = parse_config_text(text)
assert parsed.theme == "dark", parsed.theme
assert len(parsed.panel) == 1, parsed.panel
assert parsed.panel[0].alias == "宿主检查"
assert parsed.panel[0].unit == "svc-mgr-test-host.service"
print("  导出 → 导入回环一致（theme/panel/alias）")
PYEOF
then
  ok "M3 配置导出/导入回环"
else
  fail "M3 配置导出/导入回环"
fi

# ══════════ M4 扩展（失败通知闭环）══════════

echo "== 11. M4 · 失败通知闭环（monitor.on_failed 边沿检测）=="
if python3 - "$UNIT_FAIL" <<'PYEOF'
import subprocess, sys, time
sys.path.insert(0, ".")
import gi

gi.require_version("Gio", "2.0")
from gi.repository import GLib
from service_manager.core.monitor import Monitor
from service_manager.core.scanner import Scanner

unit = sys.argv[1]
key = ("user", unit)
ctx = GLib.MainContext.default()


def pump(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.02)


def run(*args):
    subprocess.run(["systemctl", "--user", *args], capture_output=True)


def active_state():
    r = subprocess.run(
        ["systemctl", "--user", "show", "-p", "ActiveState", "--value", unit],
        capture_output=True, text=True,
    )
    return r.stdout.strip()


def wait_until(pred, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if pred():
            return True
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.02)
    return pred()


# 0) 归一化：stop + reset-failed，从干净状态开始
run("stop", unit)
run("reset-failed", unit)

# 1) start → /bin/false 立即失败；用 systemctl 轮询到 failed（不依赖 monitor）
run("start", unit)
if not wait_until(lambda: active_state() == "failed", 10):
    print("  ✗ unit 未进入 failed 态")
    sys.exit(1)

# 2) 监听 + settle 到缓存建立（缓存在 signal_subscribe 之前一刻写入）
fired = []
mon = Monitor(Scanner())
mon.on_failed = lambda info: fired.append(info)
mon.start()
if not wait_until(lambda: mon.is_available("user"), 5):
    print("  ✗ Monitor 用户总线不可用")
    sys.exit(1)
mon.set_watched({key})
if not wait_until(lambda: mon.peek("user", unit) is not None, 5):
    print("  ✗ Monitor 订阅缓存未建立")
    sys.exit(1)
pump(0.5)  # signal_subscribe 为本地总线毫秒级往返，留足裕量

# 3) 订阅活性证明：reset-failed → 缓存必须经信号观察到 failed→inactive 转换
run("reset-failed", unit)
if not wait_until(
    lambda: (i := mon.peek("user", unit)) is not None and i.active_state == "inactive", 5
):
    print("  ✗ 缓存未观察到 reset-failed 转换（订阅未生效？）")
    sys.exit(1)

# 4) 触发边沿：再 start → failed → on_failed 必须 fires
run("start", unit)
if not wait_until(lambda: bool(fired), 10):
    print("  ✗ on_failed 未在 10 秒内触发")
    sys.exit(1)

info = fired[0]
assert info.scope == "user" and info.unit == unit, info
assert info.active_state == "failed", info
print(f"  on_failed 已触发：{info.scope}/{info.unit} state={info.active_state}")
mon.stop()
PYEOF
then
  ok "M4 失败通知闭环（on_failed 边沿检测）"
else
  fail "M4 失败通知闭环（on_failed 边沿检测）"
fi

echo
echo "结果：$PASS 通过，$FAIL 失败"
[ "$FAIL" -eq 0 ]
