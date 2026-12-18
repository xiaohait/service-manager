"""Scope 抽象与 D-Bus 连接选择（DESIGN.md §4.2 双 scope 适配）。

本模块保持无 GTK 依赖；gi 采用惰性导入，保证核心模块可在无显示环境下单测。
"""
from __future__ import annotations

from enum import Enum


class Scope(str, Enum):
    SYSTEM = "system"  # 系统级：system bus + polkit
    USER = "user"      # 用户级：session bus，免密

    @property
    def label(self) -> str:
        return "系统级" if self is Scope.SYSTEM else "用户级"


def bus_get_sync(scope: Scope):
    """取得对应 D-Bus 连接（阻塞式；调用方不得在 UI 热路径调用，§3.3）。"""
    import gi

    gi.require_version("Gio", "2.0")
    from gi.repository import Gio

    bus = Gio.BusType.SYSTEM if scope is Scope.SYSTEM else Gio.BusType.SESSION
    return Gio.bus_get_sync(bus, None)
