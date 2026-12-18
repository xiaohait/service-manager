"""服务扫描与三级过滤（DESIGN.md §4.1）

- 数据源：systemctl list-unit-files / list-units --type=service --output=json
  （systemd 259 实测字段：unit_file/state/preset 与 unit/load/active/sub/description）
- 三级过滤：类型过滤（--type=service）→ 硬屏蔽（data/hardblock.txt）→ 启发式标签
- 用户级不可达 → 优雅降级（status.user_ok=False），不抛错（§4.1）
- 本模块为同步阻塞实现：调用方必须放工作线程执行，绝不在 UI 热路径（§3.3）
"""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .units import is_valid_unit_name

# 项目根/data/hardblock.txt（service_manager/core/scanner.py → 上三级）
DEFAULT_HARDBLOCK = Path(__file__).resolve().parents[2] / "data" / "hardblock.txt"


@dataclass
class ServiceInfo:
    """服务快照（DESIGN.md §6.1）。运行时字段由 monitor 增量更新，故为可变 dataclass。"""

    scope: str  # "system" | "user"
    unit: str
    description: str = ""
    load_state: str = "not-found"
    active_state: str = "unknown"
    sub_state: str = "unknown"
    unit_file_state: str = ""
    is_enabled: bool = False
    can_start: bool = True
    can_stop: bool = True
    fragment_path: str = ""
    n_restarts: int = 0
    exec_main_pid: int = 0
    active_enter_ts: int = 0
    blocked: bool = False
    block_reason: str = ""
    tags: tuple[str, ...] = ()

    @property
    def key(self) -> tuple[str, str]:
        return (self.scope, self.unit)


@dataclass(frozen=True)
class BlockRule:
    kind: str  # "prefix" | "exact"
    value: str


def load_block_rules(path: Path = DEFAULT_HARDBLOCK) -> list[BlockRule]:
    """解析硬屏蔽清单；文件不存在返回空清单（不报错）。"""
    rules: list[BlockRule] = []
    if not path.exists():
        return rules
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        kind, _, value = line.partition(":")
        kind, value = kind.strip(), value.strip()
        if kind in ("prefix", "exact") and value:
            rules.append(BlockRule(kind, value))
    return rules


def match_block(unit: str, rules: list[BlockRule]) -> str:
    """返回命中的规则文本；未命中返回 ""。"""
    for r in rules:
        if r.kind == "exact" and unit == r.value:
            return f"exact:{r.value}"
        if r.kind == "prefix" and unit.startswith(r.value):
            return f"prefix:{r.value}"
    return ""


def _run_json(args: list[str], timeout: float = 15.0) -> list:
    """运行 systemctl … --output=json 并解析；失败抛 RuntimeError。"""
    proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(
            f"{' '.join(args)} 失败 (rc={proc.returncode}): {proc.stderr.strip()[:200]}"
        )
    data = json.loads(proc.stdout or "[]")
    if not isinstance(data, list):
        raise RuntimeError("systemctl JSON 输出不是数组")
    return data


def _merge(scope: str, unit_files: list, units: list) -> list[ServiceInfo]:
    """两路 JSON 按 unit 名合并（§4.1）：unit-files 为全量基准，list-units 补运行态与描述。"""
    runtime: dict[str, dict] = {}
    for u in units:
        if not isinstance(u, dict):
            continue
        name = u.get("unit")
        if isinstance(name, str) and is_valid_unit_name(name):
            runtime[name] = u

    out: list[ServiceInfo] = []
    for item in unit_files:
        if not isinstance(item, dict):
            continue
        name = item.get("unit_file")
        if not isinstance(name, str) or not is_valid_unit_name(name):
            continue
        state = item.get("state") or ""
        rt = runtime.get(name, {})
        info = ServiceInfo(
            scope=scope,
            unit=name,
            description=rt.get("description") or "",
            load_state=rt.get("load") or "not-found",
            active_state=rt.get("active") or "unknown",
            sub_state=rt.get("sub") or "unknown",
            unit_file_state=state,
            is_enabled=state.startswith("enabled"),
        )
        if state == "masked" or info.load_state == "not-found":
            info.can_start = info.can_stop = False
        _tag(info)
        out.append(info)

    # 注：只出现在 list-units 而不在 list-unit-files 的条目（模板实例，如
    # getty@tty1.service / user@1000.service）不收——管理面板以 unit 文件为基准，
    # 实例既不能 enable/disable 也不该进面板（M1 验收 #1 要求计数与
    # list-unit-files 完全一致）。
    out.sort(key=lambda e: e.unit.lower())
    return out


def _tag(info: ServiceInfo) -> None:
    """启发式标签（§4.1 第三级）：只打标不隐藏；追加式，不覆盖已有标签（如 core）。"""
    tags = list(info.tags)
    if info.load_state == "not-found" and "broken" not in tags:
        tags.append("broken")
    if info.unit_file_state == "masked":
        if "masked" not in tags:
            tags.append("masked")
    elif info.unit_file_state == "static":
        if "static" not in tags:
            tags.append("static")
    info.tags = tuple(tags)


def _user_error_hint(exc: Exception) -> str:
    return (
        "用户级服务不可用（未登录图形会话或 user manager 未运行）"
        f"：{str(exc)[:120]}"
    )


class Scanner:
    """扫描入口。同步阻塞实现——调用方必须放工作线程（§3.3）。"""

    def __init__(self, hardblock_path: Path | None = None):
        self.hardblock_path = hardblock_path or DEFAULT_HARDBLOCK
        self._rules: list[BlockRule] | None = None

    @property
    def rules(self) -> list[BlockRule]:
        if self._rules is None:
            self._rules = load_block_rules(self.hardblock_path)
        return self._rules

    def reload_rules(self) -> list[BlockRule]:
        """hardblock.txt 被用户编辑后调用，重扫描即生效（§4.1）。"""
        self._rules = load_block_rules(self.hardblock_path)
        return self._rules

    def scan(self) -> tuple[list[ServiceInfo], dict]:
        """全量扫描两个 scope。

        返回 (清单, status)；status = {system_ok, user_ok, user_error, system_error, scanned_at}。
        用户级不可达不抛错，仅置 user_ok=False（优雅降级，§4.1）。
        """
        status: dict = {
            "system_ok": False,
            "user_ok": False,
            "user_error": None,
            "system_error": None,
            "scanned_at": datetime.now().isoformat(timespec="seconds"),
        }
        infos: list[ServiceInfo] = []

        try:
            uf = _run_json(["systemctl", "list-unit-files", "--type=service", "--output=json"])
            ul = _run_json(["systemctl", "list-units", "--type=service", "--all", "--output=json"])
            infos.extend(_merge("system", uf, ul))
            status["system_ok"] = True
        except (RuntimeError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
            status["system_error"] = str(exc)[:200]

        try:
            uf = _run_json(["systemctl", "--user", "list-unit-files", "--type=service", "--output=json"])
            ul = _run_json(["systemctl", "--user", "list-units", "--type=service", "--all", "--output=json"])
            infos.extend(_merge("user", uf, ul))
            status["user_ok"] = True
        except (RuntimeError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
            status["user_error"] = _user_error_hint(exc)

        rules = self.rules
        for info in infos:
            reason = match_block(info.unit, rules)
            if reason:
                info.blocked = True
                info.block_reason = reason
                info.tags = info.tags + ("core",)
            # 标签已由 _merge 内的 _tag 完成；此处只追加 core
        return infos, status
