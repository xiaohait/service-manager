"""JSONL 审计日志（DESIGN.md §4.2）。

每次操作写一行 JSON：{ts, scope, unit, action, ok, error?}；
文件 >1 MB 时截断保留尾部（KEEP_BYTES 以上部分丢弃）。
审计写入失败绝不影响主流程——只打 stderr。
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

MAX_BYTES = 1_000_000  # 1 MB
KEEP_BYTES = 512_000   # 截断后至少保留的尾部字节


def default_audit_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME", "").strip()
    if not base:
        base = str(Path.home() / ".local" / "state")
    return Path(base) / "service-manager" / "audit.log"


class AuditLog:
    def __init__(self, path: Path | str | None = None):
        self._path = Path(path) if path else default_audit_path()

    @property
    def path(self) -> Path:
        return self._path

    def record(
        self,
        scope: str,
        unit: str,
        action: str,
        ok: bool,
        error: str | None = None,
    ) -> None:
        entry: dict = {
            "ts": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "scope": scope,
            "unit": unit,
            "action": action,
            "ok": bool(ok),
        }
        if error:
            entry["error"] = error
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._maybe_truncate()
            with open(self._path, "a", encoding="utf-8") as f:
                f.write(line)
        except OSError as exc:
            print(f"[audit] 写入失败: {exc}", file=sys.stderr)

    def _maybe_truncate(self) -> None:
        try:
            size = self._path.stat().st_size
        except OSError:
            return
        if size <= MAX_BYTES:
            return
        try:
            with open(self._path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
            kept: list[str] = []
            total = 0
            for ln in reversed(lines):
                b = len(ln.encode("utf-8"))
                if kept and total + b > KEEP_BYTES:
                    break
                kept.append(ln)
                total += b
            kept.reverse()
            tmp = self._path.with_name(self._path.name + ".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                f.writelines(kept)
            os.replace(tmp, self._path)
        except OSError as exc:
            print(f"[audit] 截断失败: {exc}", file=sys.stderr)
