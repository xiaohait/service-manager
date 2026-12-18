"""unit 名与路径校验（DESIGN.md §7.2）。纯函数，无副作用，供 scanner/config/controller 共用。"""
from __future__ import annotations

import re
from pathlib import Path

# systemd unit 名（service 类型）合法字符集；长度上限 256
_UNIT_RE = re.compile(r"^[A-Za-z0-9_:.@\-]+\.service$")

# fragment 路径目录白名单（EnableUnitFiles 只接受这些目录下的路径，§7.2）
_ALLOWED_FRAGMENT_DIRS = (
    "/etc/systemd/system/",
    "/usr/lib/systemd/system/",
    "/run/systemd/system/",
    "/lib/systemd/system/",
)


def is_valid_unit_name(name: str) -> bool:
    """校验 unit 名：合法字符集 + 长度 + 拒绝 .. / 空白与控制字符。"""
    if not name or len(name) > 256:
        return False
    if ".." in name or "/" in name:
        return False
    if any(ch.isspace() or ord(ch) < 32 for ch in name):
        return False
    return bool(_UNIT_RE.match(name))


def is_allowed_fragment_path(path: str, home: Path | None = None) -> bool:
    """fragment 路径必须位于预期目录内（用户级另允许 ~/.config/systemd/user/）。"""
    if not path or not path.startswith("/"):
        return False
    p = Path(path)
    if any(seg in (".", "..") for seg in p.parts):
        return False
    if path.startswith(_ALLOWED_FRAGMENT_DIRS):
        return True
    user_dir = (home or Path.home()) / ".config" / "systemd" / "user"
    try:
        p.relative_to(user_dir)
        return True
    except ValueError:
        return False
