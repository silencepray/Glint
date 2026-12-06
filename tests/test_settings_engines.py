# -*- coding: utf-8 -*-
"""设置页"引擎"这块的回归测试：新引擎的输入框接得对不对。

不用假 Tk：真跑一遍 SettingsWindow，才能验出"切引擎后参数区没重画"、
"多密钥文本框读的是哪几行"这类接线问题。
"""

from __future__ import annotations

import copy
import time
import tkinter as tk

import pytest

import run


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


def _pump(root: tk.Tk, seconds: float = 0.05) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        root.update()
        time.sleep(0.01)


def _open(root, cfg):
    from settings import SettingsWindow

    win = SettingsWindow(root, cfg, cfg_path="", on_closed=None)
    _pump(root)
    return win


def test_六种引擎都在单选里(root, cfg):
    from settings import ENGINE_OPTIONS

    names = [k for k, _ in ENGINE_OPTIONS]
    for want in ("mymemory", "baidu", "deepl", "youdao", "caiyun", "openai"):
        assert want in names
    assert "deepl" in cfg["engine"] and "youdao" in cfg["engine"] and "caiyun" in cfg["engine"]


def test_切到_deepl_能填主_key_与备用列表(root, cfg):
    win = _open(root, cfg)
    try:
        win.var_engine.set("deepl")
        win._render_engine_detail()
        _pump(root)

        assert "key" in win._detail_vars
        assert "endpoint" in win._detail_vars
        win._detail_vars["key"][0].set("main:fx")
        box, fields = win._detail_creds["deepl"]
        assert fields == ("key",)
        box.delete("1.0", "end")
        box.insert("1.0", "k2:fx\nk3\n\n")

        out = win._collect_into(copy.deepcopy(cfg))
        assert out["engine"]["name"] == "deepl"
        assert out["engine"]["deepl"]["key"] == "main:fx"
        assert out["engine"]["deepl"]["keys"] == ["k2:fx", "k3"]
    finally:
        win.close()


def test_主_key_空时备用第一行顶上(root, cfg):
    win = _open(root, cfg)
    try:
        win.var_engine.set("deepl")
        win._render_engine_detail()
        _pump(root)
        box, _ = win._detail_creds["deepl"]
        box.delete("1.0", "end")
        box.insert("1.0", "first:fx\nsecond:fx")

        out = win._collect_into(copy.deepcopy(cfg))
        assert out["engine"]["deepl"]["key"] == "first:fx"
        assert out["engine"]["deepl"]["keys"] == ["second:fx"]
    finally:
        win.close()


def test_百度备用_appid_解析成凭证列表(root, cfg):
    win = _open(root, cfg)
    try:
        win.var_engine.set("baidu")
        win._render_engine_detail()
        _pump(root)
        win._detail_vars["appid"][0].set("id1")
        win._detail_vars["secret"][0].set("s1")
        box, fields = win._detail_creds["baidu"]
        assert fields == ("appid", "secret")
        box.delete("1.0", "end")
        box.insert("1.0", "id2,s2\nid3，s3")

        out = win._collect_into(copy.deepcopy(cfg))
        assert out["engine"]["baidu"]["appid"] == "id1"
        assert out["engine"]["baidu"]["credentials"] == [
            {"appid": "id2", "secret": "s2"},
            {"appid": "id3", "secret": "s3"},
        ]
    finally:
        win.close()


def test_有道与彩云的字段各不相同(root, cfg):
    win = _open(root, cfg)
    try:
        win.var_engine.set("youdao")
        win._render_engine_detail()
        _pump(root)
        assert "app_key" in win._detail_vars and "app_secret" in win._detail_vars

        win.var_engine.set("caiyun")
        win._render_engine_detail()
        _pump(root)
        assert "token" in win._detail_vars
        win._detail_vars["token"][0].set("tok")
        out = win._collect_into(copy.deepcopy(cfg))
        assert out["engine"]["caiyun"]["token"] == "tok"
    finally:
        win.close()


def test_凭据不全时算作没配好(root, cfg):
    from settings import SettingsWindow

    empty = copy.deepcopy(cfg)
    assert SettingsWindow._engine_incomplete("deepl", empty) is True
    empty["engine"]["deepl"]["key"] = "abc:fx"
    assert SettingsWindow._engine_incomplete("deepl", empty) is False

    assert SettingsWindow._engine_incomplete("caiyun", copy.deepcopy(cfg)) is True
    assert SettingsWindow._engine_incomplete("mymemory", copy.deepcopy(cfg)) is False


def test_词典开关与检查更新开关能存下来(root, cfg):
    win = _open(root, cfg)
    try:
        win.var_dictionary.set(False)
        win.var_update_check.set(False)
        out = win._collect_into(copy.deepcopy(cfg))
        assert out["engine"]["dictionary"] is False
        assert out["update"]["check_on_start"] is False
    finally:
        win.close()


def test_快捷键页有整窗翻译那一行():
    from settings import build_hotkey_rows

    rows = build_hotkey_rows({})
    keys = [k for k, _, _ in rows]
    assert "window" in keys
    assert "ocr" in keys