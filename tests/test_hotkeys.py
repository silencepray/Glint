# -*- coding: utf-8 -*-
"""组合键的写法转换与保存前校验（设置窗口那一页的底层逻辑）。"""

from __future__ import annotations

import pytest

from hotkeys import (
    combo_from_press,
    format_combo,
    normalize_combo,
    parse_combo,
    token_of_vk,
    validate_hotkeys,
)

LABELS = {"zh-CN": "译成简体中文", "en": "译成英语", "search": "搜索"}


# ------------------------------------------------------------------ 显示与归一

@pytest.mark.parametrize(
    "raw, shown",
    [
        ("<ctrl>+<alt>+t", "Ctrl + Alt + T"),
        ("<ctrl>+/", "Ctrl + /"),
        ("<alt>+<f9>", "Alt + F9"),
        ("<ctrl>+<shift>+<alt>+j", "Ctrl + Alt + Shift + J"),
    ],
)
def test_给人看的写法(raw, shown):
    assert format_combo(raw) == shown


def test_空值显示未设置():
    assert format_combo("") == "未设置"
    assert format_combo(None) == "未设置"


def test_修饰键顺序归一():
    # 手写时顺序随便，存盘前统一，免得同一个组合有两种字符串
    assert normalize_combo("<alt>+<ctrl>+t") == "<ctrl>+<alt>+t"
    assert normalize_combo("<ctrl> + <alt> + T") == "<ctrl>+<alt>+T"


def test_解析不了的写法原样返回():
    assert normalize_combo("<ctrl>+<alt>+") == "<ctrl>+<alt>+"


# ------------------------------------------------------------------ 录制态换算

@pytest.mark.parametrize(
    "vk, mods, combo",
    [
        (0x54, {"ctrl"}, "<ctrl>+t"),            # T
        (0xBF, {"ctrl"}, "<ctrl>+/"),            # 斜杠
        (0x78, {"ctrl", "alt"}, "<ctrl>+<alt>+<f9>"),
        (0x31, {"alt"}, "<alt>+1"),
        (0xBD, {"ctrl"}, "<ctrl>+-"),
    ],
)
def test_按键换算成组合键(vk, mods, combo):
    assert combo_from_press(vk, mods) == combo


def test_没有修饰键不成立():
    assert combo_from_press(0x54, set()) is None
    assert combo_from_press(0x54, {"shift"}) is not None


def test_不认识的键返回None():
    assert token_of_vk(0x99) is None
    assert combo_from_press(0x99, {"ctrl"}) is None


def test_换算结果能被解析回同样的键():
    combo = combo_from_press(0xBF, {"ctrl"})
    mods, vk = parse_combo(combo)
    assert mods == frozenset({"ctrl"})
    assert vk == 0xBF


# ------------------------------------------------------------------ 保存前校验

def test_两个动作抢同一组合是错误():
    errors, warns = validate_hotkeys(
        {"zh-CN": "<ctrl>+<alt>+t", "en": "<ctrl>+<alt>+t"}, LABELS,
    )
    assert errors and "同一个组合键" in errors[0]
    assert warns == []


def test_没有修饰键是错误():
    errors, _ = validate_hotkeys({"zh-CN": "t"}, LABELS)
    assert errors and "至少要带" in errors[0]


def test_写法无效是错误():
    errors, _ = validate_hotkeys({"zh-CN": "<ctrl>+<alt>+"}, LABELS)
    assert errors and "写法无效" in errors[0]


def test_撞上复制粘贴只警告不拦():
    errors, warns = validate_hotkeys({"en": "<ctrl>+c"}, LABELS)
    assert errors == []
    assert warns and "Ctrl+C" in warns[0]


def test_留空表示不注册():
    errors, warns = validate_hotkeys({"zh-CN": "<ctrl>+<alt>+t", "en": ""}, LABELS)
    assert errors == [] and warns == []


def test_默认组合本身没有冲突():
    from run import DEFAULT_CONFIG

    errors, warns = validate_hotkeys(DEFAULT_CONFIG["hotkeys"], LABELS)
    assert errors == [] and warns == []