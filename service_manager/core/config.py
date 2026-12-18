"""配置管理（DESIGN.md §4.5）

- 路径：~/.config/service-manager/config.json（尊重 XDG_CONFIG_HOME）
- 原子写：临时文件 + os.replace；文件 0600、目录 0700
- 损坏文件：隔离为 config.corrupt-<ts>.json 后回落默认配置（stderr 告警）
- 版本高于应用：抛 ConfigVersionTooNew（应用层提示升级）
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from .units import is_valid_unit_name

CONFIG_VERSION = 1
THEMES = ("auto", "light", "dark")
SCOPES = ("system", "user")


class ConfigError(Exception):
    """配置错误（损坏已隔离回落默认；版本过新为致命）。"""


class ConfigVersionTooNew(ConfigError):
    """配置文件版本高于应用支持版本。"""


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    return root / "service-manager"


def config_path() -> Path:
    return config_dir() / "config.json"


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass
class PanelEntry:
    unit: str
    scope: str  # "system" | "user"
    alias: str | None = None
    added_at: str = ""

    def key(self) -> tuple[str, str]:
        return (self.scope, self.unit)


@dataclass
class AppConfig:
    version: int = CONFIG_VERSION
    theme: str = "auto"
    panel: list[PanelEntry] = field(default_factory=list)
    notify: dict = field(default_factory=lambda: {"on_failure": True, "on_stop": False})
    selfstart: dict = field(default_factory=lambda: {"installed": False, "start_hidden": False})
    confirm_destructive: bool = True
    tray: dict = field(default_factory=lambda: {"enabled": True})

    # ---- 面板操作（唯一入口；调用方负责 save + 广播变更）----

    def find(self, scope: str, unit: str) -> PanelEntry | None:
        for e in self.panel:
            if e.scope == scope and e.unit == unit:
                return e
        return None

    def add_to_panel(self, scope: str, unit: str, alias: str | None = None) -> bool:
        """添加进面板；已存在返回 False（去重）。非法输入抛 ValueError。"""
        if scope not in SCOPES:
            raise ValueError(f"非法 scope: {scope!r}")
        if not is_valid_unit_name(unit):
            raise ValueError(f"非法 unit 名: {unit!r}")
        if self.find(scope, unit):
            return False
        self.panel.append(PanelEntry(unit=unit, scope=scope, alias=alias, added_at=_now_iso()))
        return True

    def remove_from_panel(self, scope: str, unit: str) -> bool:
        e = self.find(scope, unit)
        if not e:
            return False
        self.panel.remove(e)
        return True

    def set_alias(self, scope: str, unit: str, alias: str | None) -> bool:
        e = self.find(scope, unit)
        if not e:
            return False
        alias = (alias or "").strip()
        e.alias = alias or None
        return True


class ConfigStore:
    """配置读写。path 可注入（测试用）。"""

    def __init__(self, path: Path | None = None):
        self.path = path or config_path()

    # ---- 读 ----

    def load(self) -> AppConfig:
        if not self.path.exists():
            return AppConfig()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
            self._quarantine()
            print(f"[config] 配置文件损坏，已隔离备份并回落默认配置: {exc}", file=sys.stderr)
            return AppConfig()
        if not isinstance(raw, dict):
            self._quarantine()
            print("[config] 配置文件不是 JSON 对象，已隔离备份并回落默认配置", file=sys.stderr)
            return AppConfig()

        version = raw.get("version", CONFIG_VERSION)
        if not isinstance(version, int) or version > CONFIG_VERSION:
            raise ConfigVersionTooNew(
                f"配置文件版本 {version!r} 高于应用支持的 {CONFIG_VERSION}，请升级应用"
            )

        cfg = AppConfig(version=CONFIG_VERSION)
        theme = raw.get("theme", "auto")
        cfg.theme = theme if theme in THEMES else "auto"
        cfg.confirm_destructive = bool(raw.get("confirm_destructive", True))
        _merge_dict(cfg.notify, raw.get("notify"), {"on_failure": True, "on_stop": False})
        _merge_dict(cfg.selfstart, raw.get("selfstart"), {"installed": False, "start_hidden": False})
        _merge_dict(cfg.tray, raw.get("tray"), {"enabled": True})

        for item in raw.get("panel", []):
            if not isinstance(item, dict):
                continue
            unit, scope = item.get("unit"), item.get("scope")
            if scope not in SCOPES or not isinstance(unit, str) or not is_valid_unit_name(unit):
                continue
            if cfg.find(scope, unit):  # 文件内去重
                continue
            alias = item.get("alias")
            cfg.panel.append(
                PanelEntry(
                    unit=unit,
                    scope=scope,
                    alias=(alias.strip() or None) if isinstance(alias, str) else None,
                    added_at=item.get("added_at", "") if isinstance(item.get("added_at"), str) else "",
                )
            )
        return cfg

    # ---- 写 ----

    def save(self, cfg: AppConfig) -> None:
        """原子写：tmp + os.replace；失败抛 OSError（调用方 Toast 报错，§4.5）。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(
            json.dumps(cfg_to_dict(cfg), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    # ---- 内部 ----

    def _quarantine(self) -> None:
        try:
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup = self.path.with_name(f"config.corrupt-{ts}.json")
            os.replace(self.path, backup)
        except OSError:
            pass


def _merge_dict(target: dict, raw: object, defaults: dict) -> None:
    """把文件里的 dict 合并进 target（只认 defaults 里有的键，类型须一致）。"""
    if not isinstance(raw, dict):
        return
    for k, v in defaults.items():
        if k in raw and isinstance(raw[k], type(v)):
            target[k] = raw[k]


def cfg_to_dict(cfg: AppConfig) -> dict:
    """配置序列化（save 与导出共用，§8 M3 配置导出）。"""
    return {
        "version": cfg.version,
        "theme": cfg.theme,
        "panel": [asdict(e) for e in cfg.panel],
        "notify": cfg.notify,
        "selfstart": cfg.selfstart,
        "confirm_destructive": cfg.confirm_destructive,
        "tray": cfg.tray,
    }


def parse_config_text(text: str) -> AppConfig:
    """解析导入的配置文本（§8 M3 配置导入）。

    严格前置校验（JSON 合法 / 对象 / 版本不高于本机），随后复用 load() 的
    宽松解析（非法 panel 条目跳过、字段缺省回落）。与 load() 不同：**绝不
    隔离文件、绝不静默回落默认**——校验失败一律抛异常由调用方提示。

    抛：ValueError（JSON 非法/非对象）、ConfigVersionTooNew（版本过新）。
    """
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"不是合法 JSON：{exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("配置文件不是 JSON 对象")
    version = raw.get("version", CONFIG_VERSION)
    if not isinstance(version, int) or version > CONFIG_VERSION:
        raise ConfigVersionTooNew(
            f"配置版本 {version!r} 高于应用支持的 {CONFIG_VERSION}，请升级应用"
        )
    # 前置校验已通过 → load() 不会触发隔离；写临时文件复用其解析逻辑
    import tempfile

    fd, tmp = tempfile.mkstemp(suffix=".json", prefix="svc-mgr-import-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        return ConfigStore(Path(tmp)).load()
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
