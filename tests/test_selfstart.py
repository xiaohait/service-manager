"""开机自启模块单测（DESIGN.md §4.7）。运行：python3 -m pytest"""
from __future__ import annotations

import stat
from pathlib import Path

import pytest

from service_manager.core import selfstart


@pytest.fixture
def fake_run(tmp_path):
    """伪造一个可执行的 run.sh。"""
    p = tmp_path / "run.sh"
    p.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    p.chmod(0o755)
    return p


class TestPaths:
    def test_desktop_path_under_home(self, tmp_path):
        p = selfstart.desktop_path(tmp_path)
        assert p == tmp_path / ".config" / "autostart" / "service-manager.desktop"

    def test_resolve_exec_path_points_to_repo_run_sh(self):
        p = selfstart.resolve_exec_path()
        assert p.name == "run.sh"
        assert p.is_file()  # 真实仓库内必然存在


class TestInstall:
    def test_install_writes_correct_content(self, tmp_path, fake_run):
        info = selfstart.install(home=tmp_path, exec_path=fake_run)
        path = Path(info["path"])
        assert path.is_file()
        text = path.read_text(encoding="utf-8")
        assert "[Desktop Entry]" in text
        assert "Type=Application" in text
        assert "Name=系统服务管理器" in text
        assert f"Exec={fake_run}" in text
        assert "Icon=service-manager" in text
        assert "X-GNOME-Autostart-enabled=true" in text

    def test_install_creates_parent_dirs(self, tmp_path, fake_run):
        info = selfstart.install(home=tmp_path, exec_path=fake_run)
        assert Path(info["path"]).parent.is_dir()

    def test_install_chmods_run_sh_when_not_executable(self, tmp_path, fake_run):
        fake_run.chmod(0o644)
        selfstart.install(home=tmp_path, exec_path=fake_run)
        assert fake_run.stat().st_mode & stat.S_IXUSR

    def test_install_missing_run_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            selfstart.install(home=tmp_path, exec_path=tmp_path / "nope.sh")
        # 失败时不得留下半成品文件
        assert not selfstart.desktop_path(tmp_path).exists()

    def test_install_quotes_path_with_spaces(self, tmp_path, fake_run):
        spaced = tmp_path / "my dir" / "run.sh"
        spaced.parent.mkdir()
        spaced.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
        spaced.chmod(0o755)
        info = selfstart.install(home=tmp_path, exec_path=spaced)
        text = Path(info["path"]).read_text(encoding="utf-8")
        assert f'Exec="{spaced}"' in text


class TestUninstall:
    def test_uninstall_removes_file(self, tmp_path, fake_run):
        selfstart.install(home=tmp_path, exec_path=fake_run)
        assert selfstart.is_installed(tmp_path)
        assert selfstart.uninstall(tmp_path) is True
        assert not selfstart.is_installed(tmp_path)

    def test_uninstall_missing_returns_false(self, tmp_path):
        assert selfstart.uninstall(tmp_path) is False


class TestSyncConfig:
    def test_sync_detects_manual_removal(self, tmp_path, fake_run):
        selfstart.install(home=tmp_path, exec_path=fake_run)
        cfg = {"installed": True, "start_hidden": False}
        assert selfstart.sync_config(cfg, tmp_path) is False  # 一致，无变化
        selfstart.uninstall(tmp_path)
        assert selfstart.sync_config(cfg, tmp_path) is True  # 用户手动删了文件
        assert cfg["installed"] is False
        assert cfg["start_hidden"] is False  # 其他字段不动

    def test_sync_detects_manual_install(self, tmp_path, fake_run):
        cfg = {"installed": False}
        selfstart.install(home=tmp_path, exec_path=fake_run)
        assert selfstart.sync_config(cfg, tmp_path) is True
        assert cfg["installed"] is True