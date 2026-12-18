"""selfstart —— 管理器自身 XDG autostart 安装/卸载（DESIGN.md §4.7）。

安装 = 写 ~/.config/autostart/service-manager.desktop（登录时由桌面环境拉起，
天然拥有图形会话与 session bus）；卸载 = 删除该文件。
纯文件操作、无 D-Bus/GTK 依赖；配置持久化由调用方（app）负责。
"""
from __future__ import annotations

import os
from pathlib import Path

APP_ID = "service-manager"
APP_TITLE = "系统服务管理器"
DESKTOP_FILENAME = f"{APP_ID}.desktop"

_DESKTOP_TEMPLATE = """[Desktop Entry]
Type=Application
Name={title}
Exec={exec_path}
Icon={app_id}
X-GNOME-Autostart-enabled=true
"""


def autostart_dir(home: Path | None = None) -> Path:
    return (home or Path.home()) / ".config" / "autostart"


def desktop_path(home: Path | None = None) -> Path:
    return autostart_dir(home) / DESKTOP_FILENAME


def resolve_exec_path() -> Path:
    """run.sh 绝对路径：本文件位于 <root>/service_manager/core/，项目根在其上两级。"""
    root = Path(__file__).resolve().parent.parent.parent
    return root / "run.sh"


def _quote_exec(path: Path) -> str:
    """Desktop Entry Exec 字段最小转义：含空格/特殊字符时整体加双引号。"""
    s = str(path)
    if any(c in s for c in (' ', "\\", '"', "'", "$", "`")):
        s = s.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{s}"'
    return s


def is_installed(home: Path | None = None) -> bool:
    """是否已安装开机自启（以真实文件为准，而非配置记录）。"""
    return desktop_path(home).is_file()


def install(home: Path | None = None, exec_path: Path | None = None) -> dict:
    """安装开机自启：写 .desktop 文件。返回 {"path":…, "exec":…}。

    - run.sh 不存在 → FileNotFoundError（不写无效条目）；
    - run.sh 缺执行位 → 自动补 +x（自有脚本，安全）。
    """
    ep = exec_path or resolve_exec_path()
    if not ep.is_file():
        raise FileNotFoundError(f"启动脚本不存在: {ep}")
    if not os.access(ep, os.X_OK):
        ep.chmod(ep.stat().st_mode | 0o111)
    path = desktop_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    content = _DESKTOP_TEMPLATE.format(
        title=APP_TITLE, exec_path=_quote_exec(ep), app_id=APP_ID
    )
    path.write_text(content, encoding="utf-8")
    return {"path": str(path), "exec": str(ep)}


def uninstall(home: Path | None = None) -> bool:
    """卸载开机自启：删除 .desktop 文件；返回是否实际删除。"""
    try:
        desktop_path(home).unlink()
        return True
    except FileNotFoundError:
        return False


def sync_config(cfg_selfstart: dict, home: Path | None = None) -> bool:
    """以真实文件状态校正配置 installed 字段（用户可能手动删过文件）。

    返回配置是否发生变化（调用方据此决定是否持久化）。
    """
    actual = is_installed(home)
    if cfg_selfstart.get("installed") != actual:
        cfg_selfstart["installed"] = actual
        return True
    return False
