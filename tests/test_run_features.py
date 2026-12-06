# -*- coding: utf-8 -*-
"""主程序里新增的几条"纯逻辑"：托盘更新文案、词典分流、整窗目标窗口挑选。

这些地方坏起来都是静默的（菜单不变、单词被当整句翻），所以要盯住。
"""

from __future__ import annotations

import copy

import pytest

import run
import updates


def test_没有新版时菜单是检查更新():
    assert run.update_menu_label(None) == "检查更新…"
    assert run.update_menu_label(None, checking=True) == "正在检查更新…"


def test_有新版时菜单带红点与版本号():
    info = updates.UpdateInfo(version="1.5.0", url="https://example.com")
    text = run.update_menu_label(info)
    assert "1.5.0" in text
    assert "🔴" in text
    assert "下载" in text


def test_默认热键里有整窗翻译():
    assert run.DEFAULT_CONFIG["hotkeys"]["window"] == "<ctrl>+<alt>+w"


def test_默认配置带新引擎与开关():
    eng = run.DEFAULT_CONFIG["engine"]
    for name in ("deepl", "youdao", "caiyun"):
        assert name in eng
    assert eng["dictionary"] is True
    assert run.DEFAULT_CONFIG["update"]["check_on_start"] is True
    assert run.DEFAULT_CONFIG["window"]["max_chars"] > 0


def test_老配置合并后也带上新键():
    old = {"engine": {"name": "baidu", "baidu": {"appid": "a", "secret": "b"}}}
    cfg = run.deep_merge(copy.deepcopy(run.DEFAULT_CONFIG), old)
    assert cfg["engine"]["name"] == "baidu"
    assert cfg["engine"]["baidu"]["appid"] == "a"
    assert "deepl" in cfg["engine"]
    assert cfg["hotkeys"]["window"]


def test_单词分流只认单个英文词():
    import dictionary

    assert dictionary.is_word("hello") is True
    assert dictionary.is_word("hello world") is False
    assert dictionary.is_word("你好") is False


def test_整窗翻译跳过自己的窗口():
    import window_text

    assert window_text.should_skip(0) is True
    # 句柄 0 之外：传一个不存在的句柄也不该抛异常
    assert window_text.should_skip(99999999) in (True, False)