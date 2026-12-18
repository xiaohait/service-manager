"""日志查看（DESIGN.md §4.6）：journalctl 跟随子进程 + 环形缓冲。

- 系统级：journalctl -u <unit> -f -n 200 -o cat
- 用户级：journalctl --user -u <unit> -f -n 200 -o cat
- 级别过滤：-p <level>（emerg/alert/crit/err/warning/notice/info/debug）
- 独立线程阻塞读 stdout，按行 GLib.idle_add 喂 on_line；主线程永不等待；
- 环形缓冲 2000 行（deque maxlen），超出自动裁剪头部；
- stop() terminate → 超时 kill，保证无残留进程（M2 验收 #5）。
"""
from __future__ import annotations

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib

import grp
import os
import subprocess
import sys
import threading
from collections import deque

MAX_LINES = 2000


def _dispatch(on_line, line: str) -> None:
    """主线程派发（可被测试替换为同步执行）。"""
    GLib.idle_add(on_line, line)


def has_system_journal_access() -> bool:
    """系统级 journal 读取权限：用户在 adm / systemd-journal / root 组（§4.6）。"""
    names = set()
    try:
        for gid in os.getgroups():
            try:
                names.add(grp.getgrgid(gid).gr_name)
            except (KeyError, OverflowError):
                continue
        names.add(grp.getgrgid(os.getgid()).gr_name)
    except Exception:
        return True  # 检测不了就不拦（用户级仍可用）
    return bool(names & {"adm", "systemd-journal", "root"})


class LogAdapter:
    """一个实例对应一个 unit 的日志跟随；调用方负责 start/stop 生命周期。"""

    def __init__(self, scope: str, unit: str, level: str | None = None):
        self._scope = scope
        self._unit = unit
        self._level = level
        self.lines: deque[str] = deque(maxlen=MAX_LINES)
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._stopping = threading.Event()

    @property
    def running(self) -> bool:
        return self._proc is not None

    def start(self, on_line) -> None:
        """拉起 journalctl 跟随；on_line(line: str) 在主线程回调（idle 派发）。"""
        if self._proc is not None:
            return
        cmd = ["journalctl"]
        if self._scope == "user":
            cmd.append("--user")
        cmd += ["-u", self._unit, "-f", "-n", "200", "-o", "cat"]
        if self._level:
            cmd += ["-p", self._level]
        self._stopping.clear()
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            print(f"[logadapter] journalctl 启动失败: {exc}", file=sys.stderr)
            self._proc = None
            return
        self._thread = threading.Thread(target=self._read_loop, args=(on_line,), daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """终止跟随并回收子进程（terminate → 2s 超时 kill），线程 join。"""
        self._stopping.set()
        proc, self._proc, self._thread = self._proc, None, None
        if proc is not None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        pass
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None

    def set_level(self, level: str | None) -> None:
        """切换级别过滤 = 停止后由调用方重新 start。"""
        self._level = level

    # ---- 内部 ----

    def _read_loop(self, on_line) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            for raw in proc.stdout:
                if self._stopping.is_set():
                    break
                line = raw.rstrip("\n")
                self.lines.append(line)
                _dispatch(on_line, line)
        except (ValueError, OSError):
            pass  # 管道关闭（stop 或 journalctl 退出）
        finally:
            try:
                proc.stdout.close()
            except OSError:
                pass
