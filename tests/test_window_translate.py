# -*- coding: utf-8 -*-
"""整窗翻译的两块逻辑：UIA 取字（用假控件树验）和侧栏（真 Tk 窗口验）。

真窗口那部分只在有桌面时跑；取字部分不碰系统，随时能跑。
"""

from __future__ import annotations

import copy
import contextlib
import sys
import time
import tkinter as tk
from types import SimpleNamespace

import pytest

import run
import window_text
from translator import Result


# --------------------------------------------------------------------------
# UIA 取字
# --------------------------------------------------------------------------


class _Range:
    """TextRange：正文只能经它取（TextPattern 本身没有 GetText）。"""

    def __init__(self, text: str):
        self.text = text

    def GetText(self, limit: int = -1) -> str:
        return self.text if limit < 0 else self.text[:limit]


class _ValuePattern:
    def __init__(self, text: str):
        self.Value = text


class _TextPattern:
    def __init__(self, text: str):
        self.text = text

    @property
    def DocumentRange(self) -> _Range:
        return _Range(self.text)


class _Ctrl:
    def __init__(self, name="", text="", children=(), ctype="TextControl", value=""):
        self.Name = name
        self.ControlTypeName = ctype
        self._text = text
        self._value = value
        self._children = list(children)

    def GetChildren(self):
        return self._children

    def GetTextPattern(self):
        return _TextPattern(self._text) if self._text else None

    def GetValuePattern(self):
        return _ValuePattern(self._value) if self._value else None


def _install_fake_uia(monkeypatch, root_ctrl):
    fake = SimpleNamespace(
        SetGlobalSearchTimeout=lambda *_a, **_k: None,
        UIAutomationInitializerInThread=contextlib.nullcontext,
        ControlFromHandle=lambda hwnd: root_ctrl,
    )
    monkeypatch.setitem(sys.modules, "uiautomation", fake)
    monkeypatch.setattr(window_text, "window_title", lambda hwnd: "记事本 - 测试.txt")
    return fake


def test_collect_按树顺序拼接并按段去重(monkeypatch):
    tree = _Ctrl(
        ctype="WindowControl",
        children=[
            _Ctrl(text="第一段"),
            _Ctrl(ctype="GroupControl", children=[_Ctrl(text="第二段"), _Ctrl(text="第一段")]),
            _Ctrl(text="第一段"),          # 容器重复吐同一段，只留一次
        ],
    )
    _install_fake_uia(monkeypatch, tree)
    got = window_text.collect(1234)
    assert got.title == "记事本 - 测试.txt"
    assert got.blocks == ["第一段", "第二段"]
    assert got.text == "第一段\n第二段"
    assert got.ok is True
    assert got.truncated is False


def test_collect_编辑框走_ValuePattern(monkeypatch):
    tree = _Ctrl(ctype="WindowControl", children=[_Ctrl(ctype="EditControl", value="输入框里的字")])
    _install_fake_uia(monkeypatch, tree)
    assert window_text.collect(1).text == "输入框里的字"


def test_collect_文档节点优先正文而不是_URL(monkeypatch):
    # Chrome 的文档节点：ValuePattern 是页面地址，正文只在 TextPattern 里。
    # 短页面上地址比正文长，按"谁长用谁"会翻出一串 URL。
    doc = _Ctrl(
        ctype="DocumentControl",
        text="hello",
        value="file:///C:/Users/Lenovo/AppData/Local/Temp/glint_word_test.html",
    )
    # Chrome 窗口里还有一堆界面零件的名字，文档正文再短也不该把它们混进来
    tree = _Ctrl(ctype="WindowControl", children=[doc, _Ctrl(name="垂直标签栏大小调整手柄（可拖动）")])
    _install_fake_uia(monkeypatch, tree)
    assert window_text.collect(1).text == "hello"


def test_value_of_认得出整串_URL():
    assert window_text._looks_like_url("https://example.com/a b") is False
    assert window_text._looks_like_url("https://example.com/a") is True
    assert window_text._looks_like_url("file:///C:/tmp/a.html") is True
    assert window_text._looks_like_url("hello") is False


def test_collect_容器名不当正文(monkeypatch):
    # Pane 的 Name 往往就是窗口标题，收了会和大标题重复
    tree = _Ctrl(
        ctype="WindowControl",
        children=[_Ctrl(name="文档标题也在这", ctype="PaneControl"), _Ctrl(text="正文")],
    )
    _install_fake_uia(monkeypatch, tree)
    assert window_text.collect(1).blocks == ["正文"]


def test_collect_超长截断并标记(monkeypatch):
    tree = _Ctrl(ctype="WindowControl", children=[_Ctrl(text="一二三四五六七八九十" * 3)])
    _install_fake_uia(monkeypatch, tree)
    got = window_text.collect(1, max_chars=10)
    assert len(got.text) == 10
    assert got.truncated is True


def test_collect_空树给空结果(monkeypatch):
    _install_fake_uia(monkeypatch, _Ctrl(ctype="WindowControl"))
    got = window_text.collect(1)
    assert got.text == "" and got.ok is False


def test_collect_拿不到根节点不炸(monkeypatch):
    _install_fake_uia(monkeypatch, None)
    got = window_text.collect(1)
    assert got.ok is False


def test_collect_超时后停下(monkeypatch):
    # 一个很宽的树 + 已经过期的 deadline，应该立刻收手并标 truncated
    kids = [_Ctrl(text=f"第{i}段") for i in range(50)]
    _install_fake_uia(monkeypatch, _Ctrl(ctype="WindowControl", children=kids))
    real = time.monotonic
    state = {"n": 0}

    def fake_clock():
        # 第一次调用用来算 deadline（正常时间），之后每一次都"跳"10 秒
        state["n"] += 1
        return real() + (0 if state["n"] <= 1 else 10)

    monkeypatch.setattr(window_text.time, "monotonic", fake_clock)
    got = window_text.collect(1, timeout=0.5)
    assert got.truncated is True


def test_should_skip_拒绝空句柄():
    assert window_text.should_skip(0) is True


def test_root_hwnd_空句柄原样返回():
    assert window_text.root_hwnd(0) == 0


def test_should_skip_自家窗口的外层句柄也算自己(monkeypatch):
    # Tk 的 Toplevel 在 Windows 上套两层：winfo_id 给里层，前台拿到外层。
    # 只记里层会漏判，于是整窗翻译会把侧栏自己的标题当成源窗口标题。
    monkeypatch.setattr(window_text, "root_hwnd", lambda h: 500)
    assert window_text.should_skip(500, {500}) is True
    assert window_text.should_skip(200, {500}) is True


def test_侧栏标题不会把自家前缀越套越长():
    from reader_window import _strip_own_prefix
    from version import APP_TITLE

    inner = f"{APP_TITLE} — 整窗翻译 · 测试.txt - 记事本"
    assert _strip_own_prefix(f"{APP_TITLE} — 整窗翻译 · {inner}") == "测试.txt - 记事本"
    assert _strip_own_prefix("普通的窗口标题") == "普通的窗口标题"
    assert _strip_own_prefix("") == ""


# --------------------------------------------------------------------------
# 侧栏
# --------------------------------------------------------------------------


@pytest.fixture()
def root():
    run.set_dpi_awareness()
    win = None
    last = None
    for _ in range(2):
        try:
            win = tk.Tk()
            break
        except tk.TclError as e:
            last = e
            time.sleep(0.3)
    if win is None:
        pytest.skip(f"没有可用的 Tk：{last}")
    win.withdraw()
    yield win
    try:
        win.destroy()
    except tk.TclError:
        pass


@pytest.fixture()
def cfg():
    return copy.deepcopy(run.DEFAULT_CONFIG)


def _pump(root: tk.Tk, seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        root.update()
        time.sleep(0.01)


def test_侧栏左右分栏且能更新译文(root, cfg):
    from reader_window import ReaderWindow

    w = ReaderWindow(root, cfg)
    try:
        w.show(title="记事本 - 测试.txt", origin="Hello world", translated="你好世界",
               target_lang="zh-CN", source_lang="en", engine="mymemory")
        _pump(root, 0.05)
        assert w.origin_box.get("1.0", "end-1c") == "Hello world"
        assert w.result_box.get("1.0", "end-1c") == "你好世界"
        assert "记事本" in w.win.title()
        assert w.visible is True

        w.update_result("你好，世界", engine="deepl")
        _pump(root, 0.05)
        assert w.result_box.get("1.0", "end-1c") == "你好，世界"

        w.hide()
        _pump(root, 0.05)
        assert w.visible is False
    finally:
        w.destroy()


def test_侧栏加载态先占位(root, cfg):
    from reader_window import ReaderWindow

    w = ReaderWindow(root, cfg)
    try:
        w.show(title="", origin="abc", target_lang="zh-CN", loading=True)
        _pump(root, 0.03)
        assert "翻译" in w.result_box.get("1.0", "end-1c")
    finally:
        w.destroy()


def test_侧栏复制译文(root, cfg):
    from reader_window import ReaderWindow

    w = ReaderWindow(root, cfg)
    try:
        w.show(title="t", origin="a", translated="译文内容", target_lang="zh-CN")
        _pump(root, 0.03)
        w.copy_result()
        _pump(root, 0.03)
        assert root.clipboard_get() == "译文内容"
    finally:
        w.destroy()


def test_侧栏多次_show_复用同一个窗口(root, cfg):
    from reader_window import ReaderWindow

    w = ReaderWindow(root, cfg)
    try:
        w.show(title="一", origin="a", translated="甲", target_lang="zh-CN")
        _pump(root, 0.03)
        first = str(w.win)
        w.show(title="二", origin="b", translated="乙", target_lang="zh-CN")
        _pump(root, 0.03)
        assert str(w.win) == first
        assert w.origin_box.get("1.0", "end-1c") == "b"
    finally:
        w.destroy()


def test_滚动同步是默认开的(root, cfg):
    from reader_window import ReaderWindow

    w = ReaderWindow(root, cfg)
    try:
        w.show(title="t", origin="a\n" * 400, translated="b\n" * 400, target_lang="zh-CN")
        _pump(root, 0.05)
        assert w._sync_var.get() is True
        event = SimpleNamespace(delta=-120)
        w._on_wheel_all(event)
        _pump(root, 0.05)
        # 两栏的高度不一定完全一样，只要求"都动了"（同步滚动的本意）
        assert w.origin_box.yview()[0] > 0
        assert w.result_box.yview()[0] > 0
    finally:
        w.destroy()