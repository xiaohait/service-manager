"""回归测试：别名原位编辑（M1 验收第 6 条 bug 修复，DESIGN.md §9.4）。

Bug 根因：AdwPreferencesGroup 没有行级 insert API；dir() 里看到的 insert_after
是通用控件树方法（self 为被插入件），且行挂在组内部 ListBox 里——调用它触发
GTK 断言失败，编辑器永远换不进来（而原行已被移除 → 点铅笔后界面什么都不显示）。
修复：改用按面板顺序重建组内子件（只用已验证的 add/remove），并加
「确认是子件才移除」的安全删除与编辑切换竞态处理。
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, GLib, Gdk

from service_manager.core.config import AppConfig, ConfigStore, PanelEntry
from service_manager.core.scanner import Scanner
from service_manager.core.monitor import Monitor
from service_manager.main_window import MainWindow

_app_seq = 0


def _make_window(tmp_path: Path):
    global _app_seq
    _app_seq += 1
    store = ConfigStore(path=tmp_path / "config.json")
    cfg = AppConfig()
    cfg.panel.append(PanelEntry(unit="dsh-web.service", scope="user"))
    cfg.panel.append(PanelEntry(unit="ssh.service", scope="system", alias="SSH 服务"))
    monitor = Monitor(Scanner())  # 不 start()：不连 D-Bus
    app = Adw.Application(application_id=f"test.alias-edit.{_app_seq}")
    win = MainWindow(
        application=app, store=store, cfg=cfg, scanner=Scanner(), monitor=monitor
    )
    return win, cfg


def _pump(times: int = 10) -> None:
    ctx = GLib.MainContext.default()
    for _ in range(times):
        while ctx.pending():
            ctx.iteration(False)


def _walk(w):
    yield w
    c = w.get_first_child() if hasattr(w, "get_first_child") else None
    while c is not None:
        yield from _walk(c)
        c = c.get_next_sibling()


def _row_labels(win):
    """面板可见行的 (类型, 文本) 序列；editor=正在编辑的 EntryRow。"""
    out = []
    for w in _walk(win):
        if isinstance(w, Adw.EntryRow):
            out.append(("editor", w.get_text()))
        elif isinstance(w, Adw.ActionRow):
            out.append(("row", w.get_title()))
    return out


def _find_editor(win):
    return next(w for w in _walk(win) if isinstance(w, Adw.EntryRow))


def test_pencil_swaps_editor_in_place(tmp_path):
    """点铅笔 → 编辑器顶替该行且位置不变（bug 本体：此前编辑器根本不出现）。"""
    win, _cfg = _make_window(tmp_path)
    k1 = ("user", "dsh-web.service")
    assert [t for _, t in _row_labels(win)] == ["dsh-web.service", "SSH 服务"]
    win._rows[k1]._on_pencil()
    _pump(15)
    labels = _row_labels(win)
    assert labels[0][0] == "editor"
    assert labels[1] == ("row", "SSH 服务")


def test_commit_saves_alias(tmp_path):
    """回车提交 → 写 config、行标题刷新、行恢复。"""
    win, cfg = _make_window(tmp_path)
    k1 = ("user", "dsh-web.service")
    win._rows[k1]._on_pencil()
    _pump(15)
    editor = _find_editor(win)
    editor.set_text("DSH 网页服务")
    editor.emit("entry-activated")
    _pump(10)
    entry = cfg.find("user", "dsh-web.service")
    assert entry is not None and entry.alias == "DSH 网页服务"
    assert win._rows[k1].title_text == "DSH 网页服务"
    assert _row_labels(win)[0] == ("row", "DSH 网页服务")


def test_escape_cancels_without_saving(tmp_path):
    """Esc 取消 → 行恢复、别名不写入。"""
    win, cfg = _make_window(tmp_path)
    k1 = ("user", "dsh-web.service")
    win._rows[k1]._on_pencil()
    _pump(15)
    editor = _find_editor(win)
    kc = next(
        c for c in editor.observe_controllers()
        if isinstance(c, Gtk.EventControllerKey)
    )
    kc.emit("key-pressed", Gdk.KEY_Escape, 1, 0)
    _pump(15)
    assert _row_labels(win)[0][0] == "row"
    entry = cfg.find("user", "dsh-web.service")
    assert entry is not None and not entry.alias


def test_switch_edit_cancels_previous(tmp_path):
    """编辑 A 时点 B 的铅笔 → A 的编辑器被取消，B 的编辑器顶替（竞态防护）。"""
    win, _cfg = _make_window(tmp_path)
    k1 = ("user", "dsh-web.service")
    k2 = ("system", "ssh.service")
    win._rows[k1]._on_pencil()
    _pump(15)
    win._rows[k2]._on_pencil()
    _pump(15)
    labels = _row_labels(win)
    assert labels[0][0] == "row"
    assert labels[1][0] == "editor"


def test_rebuild_panel_clears_editor(tmp_path):
    """编辑中发生面板重建（如扫描添加）→ 编辑器被清理，不残留重复行。"""
    win, cfg = _make_window(tmp_path)
    k1 = ("user", "dsh-web.service")
    win._rows[k1]._on_pencil()
    _pump(15)
    assert _row_labels(win)[0][0] == "editor"
    cfg.add_to_panel("user", "nginx.service")
    win.rebuild_panel()
    _pump(5)
    labels = _row_labels(win)
    assert all(t != "editor" for t, _ in labels), f"编辑器残留: {labels}"
    assert len(labels) == 3
