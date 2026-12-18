"""扫描过滤逻辑单测（DESIGN.md §9.1）：硬屏蔽匹配、合并、标签。

用内联样例 JSON（字段结构取自 systemd 259 实测，DESIGN.md 附录 B），不碰真实系统。
"""
from __future__ import annotations

import pytest

from service_manager.core.scanner import (
    BlockRule,
    Scanner,
    ServiceInfo,
    _merge,
    _tag,
    load_block_rules,
    match_block,
)


@pytest.fixture
def rules(tmp_path):
    p = tmp_path / "hardblock.txt"
    p.write_text(
        "\n".join(
            [
                "# 注释",
                "prefix:systemd-",
                "exact:dbus.service",
                "prefix:getty@",
                "prefix:user@",
                "prefix:session-",
                "exact:NetworkManager.service",
                "exact:ssh.service",
                "#prefix:docker",
            ]
        ),
        encoding="utf-8",
    )
    return load_block_rules(p)


class TestBlockRules:
    def test_parse(self, rules):
        assert BlockRule("prefix", "systemd-") in rules
        assert BlockRule("exact", "dbus.service") in rules
        assert len(rules) == 7  # 注释行与 #prefix:docker 不计入

    def test_missing_file_empty(self, tmp_path):
        assert load_block_rules(tmp_path / "nope.txt") == []

    @pytest.mark.parametrize(
        "unit,blocked",
        [
            ("systemd-journald.service", True),
            ("systemd-udevd.service", True),
            ("dbus.service", True),
            ("dbus-broker.service", False),  # exact 不匹配前缀
            ("getty@tty1.service", True),
            ("user@1000.service", True),
            ("session-2.scope", True),
            ("NetworkManager.service", True),
            ("ssh.service", True),
            ("sshd.service", False),
            ("dsh-web.service", False),
            ("cron.service", False),
            ("openclaw-gateway.service", False),
        ],
    )
    def test_match(self, rules, unit, blocked):
        assert bool(match_block(unit, rules)) is blocked


SAMPLE_UNIT_FILES = [
    {"unit_file": "dsh-web.service", "state": "enabled", "preset": "disabled"},
    {"unit_file": "openclaw-gateway.service", "state": "enabled", "preset": None},
    {"unit_file": "cron.service", "state": "enabled", "preset": "enabled"},
    {"unit_file": "alsa-state.service", "state": "static", "preset": None},
    {"unit_file": "alsa-utils.service", "state": "masked", "preset": "enabled"},
    {"unit_file": "systemd-journald.service", "state": "static", "preset": "enabled"},
    {"unit_file": "ssh.service", "state": "enabled", "preset": "enabled"},
    {"unit_file": "ghost.service", "state": "not-found", "preset": None},
]

SAMPLE_UNITS = [
    {"unit": "dsh-web.service", "load": "loaded", "active": "active", "sub": "running", "description": "DeepSeek Harness Web Service"},
    {"unit": "cron.service", "load": "loaded", "active": "active", "sub": "waiting", "description": "Regular background program processing daemon"},
    {"unit": "alsa-state.service", "load": "loaded", "active": "inactive", "sub": "dead", "description": "Restore Sound Card State"},
]


class TestMerge:
    def test_basic_merge(self):
        infos = _merge("user", SAMPLE_UNIT_FILES, SAMPLE_UNITS)
        by_unit = {i.unit: i for i in infos}
        assert len(infos) == len(SAMPLE_UNIT_FILES)  # 全量基准 = unit-files

        dsh = by_unit["dsh-web.service"]
        assert dsh.active_state == "active" and dsh.sub_state == "running"
        assert dsh.description == "DeepSeek Harness Web Service"
        assert dsh.is_enabled is True and dsh.unit_file_state == "enabled"

        # 只在 unit-files 出现（未加载）→ 降级状态
        ghost = by_unit["ghost.service"]
        assert ghost.load_state == "not-found"
        assert ghost.active_state == "unknown"
        assert ghost.can_start is False and ghost.can_stop is False

    def test_sort(self):
        infos = _merge("user", SAMPLE_UNIT_FILES, SAMPLE_UNITS)
        units = [i.unit for i in infos]
        assert units == sorted(units, key=str.lower)

    def test_tagging(self):
        infos = _merge("user", SAMPLE_UNIT_FILES, SAMPLE_UNITS)
        by_unit = {i.unit: i for i in infos}
        assert "static" in by_unit["alsa-state.service"].tags
        assert "masked" in by_unit["alsa-utils.service"].tags
        assert by_unit["alsa-utils.service"].can_start is False  # masked 不可启动
        assert "broken" in by_unit["ghost.service"].tags
        assert by_unit["dsh-web.service"].tags == ()


class TestScannerEndToEnd:
    """Scanner.scan 的过滤段逻辑（不打真实 systemctl）：直接构造 infos 走屏蔽+打标。"""

    def test_blocked_and_tag_pipeline(self, rules):
        infos = _merge("system", SAMPLE_UNIT_FILES, SAMPLE_UNITS)
        for info in infos:
            reason = match_block(info.unit, rules)
            if reason:
                info.blocked = True
                info.block_reason = reason
                info.tags = info.tags + ("core",)
            _tag(info)
        by_unit = {i.unit: i for i in infos}
        assert by_unit["systemd-journald.service"].blocked
        assert by_unit["systemd-journald.service"].block_reason == "prefix:systemd-"
        assert "core" in by_unit["ssh.service"].tags
        assert not by_unit["cron.service"].blocked
        # Scanner 默认清单与 fixture 行为一致性由 DEFAULT_HARDBLOCK 文件保证
        assert Scanner().rules  # 项目自带 data/hardblock.txt 可解析
