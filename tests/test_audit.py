"""审计日志测试（DESIGN.md §4.2 / §9.1）。"""
from __future__ import annotations

import json

from service_manager.core.audit import MAX_BYTES, AuditLog


def test_record_appends_valid_json(tmp_path):
    log = AuditLog(path=tmp_path / "audit.log")
    log.record("user", "dsh-web.service", "start", True)
    log.record("system", "ssh.service", "stop", False, error="Access denied")
    lines = (tmp_path / "audit.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    e1, e2 = json.loads(lines[0]), json.loads(lines[1])
    assert e1 == {**e1, "scope": "user", "unit": "dsh-web.service",
                  "action": "start", "ok": True}
    assert "ts" in e1 and e1["ts"]
    assert "error" not in e1
    assert e2["ok"] is False and e2["error"] == "Access denied"


def test_unicode_unit_and_alias_safe(tmp_path):
    log = AuditLog(path=tmp_path / "audit.log")
    log.record("user", "测试.service", "start", True)
    line = (tmp_path / "audit.log").read_text(encoding="utf-8").splitlines()[0]
    assert "测试.service" in line  # ensure_ascii=False 保留原文


def test_truncation_keeps_tail(tmp_path):
    p = tmp_path / "audit.log"
    log = AuditLog(path=p)
    # 写入超过 1MB 的内容（每条 ~80 字节 → ~15000 条）
    for i in range(15000):
        log.record("user", f"unit{i:06d}.service", "start", True)
    size = p.stat().st_size
    assert size <= MAX_BYTES + 200_000, f"截断后仍过大: {size}"
    lines = p.read_text(encoding="utf-8").splitlines()
    assert len(lines) < 15000  # 确实截断了
    # 尾部保留：最后一行仍是合法 JSON 且是最后写入的 unit
    last = json.loads(lines[-1])
    assert last["unit"] == "unit014999.service"  # 最后写入的 unit 保留在尾部


def test_unwritable_path_does_not_raise(tmp_path):
    bad = tmp_path / "no-such-dir" / "audit.log"
    # 让父目录成为文件 → mkdir 失败
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    bad = blocker / "audit.log"
    log = AuditLog(path=bad)
    log.record("user", "x.service", "start", True)  # 不应抛异常
