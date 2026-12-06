# -*- coding: utf-8 -*-
"""真窗口的 UI 测试：这三条都是"看起来能用、其实早坏了"的地方。

* 钉住以后还会不会自己消失
* 关闭对照后宽度有没有还原（不然下一次翻译还是宽的那一版）
* 录制快捷键时按 Esc 会不会真的回滚

用真的 Tk 窗口跑，因为要验的就是 Tk 的行为（after、几何、pack）。
没有可用桌面（比如无头 CI）时整组跳过，不拖累别的用例。
"""

from __future__ import annotations

import copy
import time
import tkinter as tk

import pytest

import run
from translator import Result


def _pump(root: tk.Tk, seconds: float) -> None:
    """跑 Tk 的事件循环若干秒：after() 排的活儿才会真的执行。"""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        root.update()
        time.sleep(0.01)


@pytest.fixture()
def root():
    run.set_dpi_awareness()
    win = None
    # 刚被别的进程销毁的 Tk 偶发"can't connect"，重试一次再判跳过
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


def test_钉住后不会自动隐藏(root, cfg):
    from popup import Popup

    cfg["popup"]["auto_hide_sec"] = 0.25      # 缩短等待，别让测试跑几秒
    cfg["popup"]["fade"] = False
    p = Popup(root, cfg)

    p.show("hello", "zh-CN", (200, 200), loading=True)
    _pump(root, 0.05)
    assert p.visible is True

    p.toggle_pin()
    assert p._pinned is True
    _pump(root, 0.6)                          # 超过 auto_hide 两倍多
    assert p.visible is True, "钉住了还自己消失，钉住就白做了"

    # 再点一次取消钉住，才应该按时收起来
    p.toggle_pin()
    assert p._pinned is False
    # after() 的定时器在机器忙的时候会晚到，轮询等它，别用固定睡眠（会偶发红）
    deadline = time.monotonic() + 3.0
    while p.visible and time.monotonic() < deadline:
        _pump(root, 0.05)
    assert p.visible is False


def test_对照关闭后宽度还原(root, cfg):
    from popup import Popup

    cfg["popup"]["fade"] = False
    p = Popup(root, cfg)
    base = p.base_width

    rid = p.show("原文", "zh-CN", (200, 200), loading=True)
    p.update_in_place(
        rid, "zh-CN", "原文", result=Result(text="译文", target_lang="zh-CN", engine="a"),
    )
    _pump(root, 0.05)
    assert p.width == base

    p.show_compare(rid, Result(text="另一个引擎的译文", target_lang="zh-CN", engine="b"))
    _pump(root, 0.05)
    assert p._cmp_active is True
    assert p.width > base, "开了对照要放宽，否则右栏挤成一列字"

    # 下一次翻译（不点对照）必须回到原宽度
    p.show("新的一次", "zh-CN", (200, 200), loading=True)
    _pump(root, 0.05)
    assert p._cmp_active is False
    assert p.width == base, "对照关了宽度还留着，下一次翻译就一直胖着"


def test_录制时按_Esc_取消不改变原键位(root, cfg):
    from settings import SettingsWindow

    cfg["hotkeys"]["en"] = "<ctrl>+<alt>+e"
    win = SettingsWindow(root, cfg, cfg_path="", on_closed=None)
    try:
        _pump(root, 0.05)
        before = win.hotkey_vars["en"].get()

        win._begin_record("en")
        assert win._recording == "en"
        win.hotkey_vars["en"].set("<ctrl>+<alt>+9")     # 假装录进去了一个
        win._on_rec_key(_fake_key("Escape"))

        assert win._recording is None
        assert win.hotkey_vars["en"].get() == before, "Esc 取消就该回到原来的键位"
        assert "取消" in win.hotkey_msg.cget("text")
    finally:
        win.close()


def _fake_key(keysym: str, state: int = 0, keycode: int = 0):
    from types import SimpleNamespace

    return SimpleNamespace(keysym=keysym, state=state, keycode=keycode)


def test_加一种语言就多一行_删掉就没了(root, cfg):
    """快捷键页不能只有写死的三种语言：用户可能要译成德语、俄语。"""
    from settings import SettingsWindow

    win = SettingsWindow(root, cfg, cfg_path="", on_closed=None)
    try:
        _pump(root, 0.05)
        assert "fr" not in win.hotkey_vars

        win._add_lang_row("fr")
        _pump(root, 0.05)
        assert "fr" in win.hotkey_vars
        assert win.hotkey_vars["fr"].get() == ""        # 新加的行默认空着，等录键
        assert "fr" in win.hotkey_labels

        # 重复添加不该多出一行（配置里就一个键）
        before = list(win.hotkey_vars)
        win._add_lang_row("fr")
        assert list(win.hotkey_vars) == before

        win._remove_lang_row("fr")
        _pump(root, 0.05)
        assert "fr" not in win.hotkey_vars
        assert "fr" not in win.cfg["hotkeys"], "删掉的行不能还留在配置里"
    finally:
        win.close()