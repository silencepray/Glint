"""
全局热键。

为什么不用 pynput 自带的 GlobalHotKeys：
Windows 上 pynput 的键盘钩子对字母键只给出虚拟键码（KeyCode(vk=84)，char 为 None），
而 HotKey.parse("<ctrl>+<alt>+t") 得到的是 KeyCode.from_char('t')。
两者 char 不同，比较不相等，热键就永远不会命中——而且真实按键和模拟按键都一样，
不是测试环境的问题。

这里改成：把整个组合统一换算成虚拟键码 + 修饰键集合，再由自己维护按下状态来匹配。
"""

from __future__ import annotations

import ctypes
import logging
import time
from typing import Callable

from pynput import keyboard

_MOD_NAMES = {
    "ctrl", "ctrl_l", "ctrl_r",
    "alt", "alt_l", "alt_r", "alt_gr",
    "shift", "shift_l", "shift_r",
    "cmd", "cmd_l", "cmd_r",
}


def mod_name(key) -> str | None:
    """把左右修饰键归一成 ctrl / alt / shift / cmd。"""
    if isinstance(key, keyboard.Key) and key.name in _MOD_NAMES:
        name = key.name
        if name.startswith("ctrl"):
            return "ctrl"
        if name.startswith("alt"):
            # alt_gr 在 Windows 上等价于 ctrl+alt
            return "alt"
        if name.startswith("shift"):
            return "shift"
        return "cmd"
    return None


def to_vk(key) -> int | None:
    """取虚拟键码。带 vk 的直接用，只有字符的用 VkKeyScanW 换算。"""
    if isinstance(key, keyboard.KeyCode):
        if key.vk is not None:
            return int(key.vk)
        if key.char:
            # VkKeyScanW 要的是宽字符，不是 int；传 ord() 会 TypeError
            code = ctypes.windll.user32.VkKeyScanW(key.char)
            vk = code & 0xFF
            if vk != 0xFF:
                return int(vk)
        return None
    if isinstance(key, keyboard.Key):
        value = key.value
        if isinstance(value, keyboard.KeyCode) and value.vk is not None:
            return int(value.vk)
    return None


def parse_combo(combo: str) -> tuple[frozenset, int]:
    """
    把 "<ctrl>+<alt>+t" 解析成 (修饰键集合, 主键虚拟键码)。

    主键缺失时抛 ValueError，方便配置写错时尽早发现。
    """
    hotkey = keyboard.HotKey.parse(combo)
    mods = set()
    vk = None
    for key in hotkey:
        name = mod_name(key)
        if name:
            mods.add(name)
            continue
        value = to_vk(key)
        if value is not None:
            vk = value
    if vk is None:
        raise ValueError(f"组合键里没有主键：{combo}")
    return frozenset(mods), vk


class HotkeyListener:
    """替代 keyboard.GlobalHotKeys。组合键精确匹配修饰键，长按不重复触发。"""

    def __init__(
        self,
        mapping: dict[str, Callable[[], None]],
        on_press_extra: Callable[[object], None] | None = None,
    ) -> None:
        self._specs: list[tuple[frozenset, int, Callable[[], None], str]] = []
        for combo, callback in mapping.items():
            try:
                mods, vk = parse_combo(combo)
            except Exception as e:
                logging.warning("热键配置跳过 %r：%s", combo, e)
                continue
            self._specs.append((mods, vk, callback, combo))

        self._mods: set[str] = set()
        # 记录每个组合最近一次触发的时间，而不是"按下中"的集合。
        # 原因：某些情况下（模拟按键、焦点切换、系统吞掉 keyup）抬起事件会丢，
        # 用集合会把组合永远标成"按住"，之后按同一组合全被吞掉 —— 表现就是热键失灵。
        self._last_fire: dict[str, float] = {}
        self._extra = on_press_extra
        self._listener = keyboard.Listener(
            on_press=self._on_press, on_release=self._on_release
        )
        self._listener.daemon = True

    @property
    def combos(self) -> list[str]:
        return [s[3] for s in self._specs]

    def start(self) -> None:
        self._listener.start()

    def stop(self) -> None:
        try:
            self._listener.stop()
        except Exception:
            pass

    def _on_press(self, key) -> None:
        if self._extra is not None:
            try:
                self._extra(key)
            except Exception:
                logging.exception("额外按键回调出错")

        name = mod_name(key)
        if name:
            self._mods.add(name)
            return

        vk = to_vk(key)
        if vk is None:
            return

        held = frozenset(self._mods)
        now = time.monotonic()
        for mods, spec_vk, callback, combo in self._specs:
            if spec_vk != vk or mods != held:
                continue
            # 按住不放时系统会连发 press，0.8 秒内的重复按当作长按
            if now - self._last_fire.get(combo, -10.0) < 0.8:
                continue
            self._last_fire[combo] = now
            try:
                callback()
            except Exception:
                logging.exception("热键回调出错 %s", combo)

    def _on_release(self, key) -> None:
        name = mod_name(key)
        if name:
            self._mods.discard(name)
            return

        # 抬起时把组合的"刚触发过"标记清掉，这样连按两次也能各生效一次
        vk = to_vk(key)
        if vk is None:
            return
        for _mods, spec_vk, _callback, combo in self._specs:
            if spec_vk == vk:
                self._last_fire.pop(combo, None)
