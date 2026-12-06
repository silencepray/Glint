# -*- coding: utf-8 -*-
"""配置合并与兼容清理。不读磁盘上的真实配置，全部走临时文件。"""

from __future__ import annotations

import json

import pytest

import run


def test_深层合并保留默认值():
    base = {"a": 1, "nested": {"x": 1, "y": 2}}
    out = run.deep_merge(base, {"nested": {"y": 9}})
    assert out["nested"] == {"x": 1, "y": 9}
    assert out["a"] == 1


def test_标量直接覆盖():
    assert run.deep_merge({"a": 1}, {"a": 2})["a"] == 2


def test_空覆盖不改变原字典():
    base = {"a": {"b": 1}}
    assert run.deep_merge(base, {}) == base
    assert run.deep_merge(base, None) == base


def test_合并结果不污染入参():
    base = {"nested": {"x": 1}}
    run.deep_merge(base, {"nested": {"x": 2}})
    assert base["nested"]["x"] == 1


def test_老配置里的code热键被丢掉(tmp_path, monkeypatch):
    p = tmp_path / "config.json"
    p.write_text(
        json.dumps({"hotkeys": {"code": "<ctrl>+<alt>+x", "search": "<ctrl>+/"}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(run, "CONFIG_PATH", str(p))

    cfg = run.load_config()
    assert "code" not in cfg["hotkeys"]
    assert cfg["hotkeys"]["search"] == "<ctrl>+/"
    # 默认表里也不该再冒出这个键
    assert "code" not in run.DEFAULT_CONFIG["hotkeys"]


def test_默认配置含搜索引擎():
    # 清单里点过：codegen 读 search.engine，默认配置必须显式写着，用户才知道能改
    assert run.DEFAULT_CONFIG["search"]["engine"] == "baidu"


def test_配置损坏时退回默认(tmp_path, monkeypatch, caplog):
    p = tmp_path / "config.json"
    p.write_text("{ 这不是 json", encoding="utf-8")
    monkeypatch.setattr(run, "CONFIG_PATH", str(p))

    cfg = run.load_config()
    assert cfg["target_lang"] == run.DEFAULT_CONFIG["target_lang"]


def test_首次运行记录版本(tmp_path, monkeypatch):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"target_lang": "en"}), encoding="utf-8")
    monkeypatch.setattr(run, "CONFIG_PATH", str(p))

    cfg = run.load_config()
    run.sync_last_version(cfg)

    saved = json.loads(p.read_text(encoding="utf-8"))
    assert saved["last_version"] == run.__version__
    assert saved["target_lang"] == "en"


def test_版本未变不重复写盘(tmp_path, monkeypatch):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"last_version": run.__version__}), encoding="utf-8")
    monkeypatch.setattr(run, "CONFIG_PATH", str(p))

    mtime = p.stat().st_mtime_ns
    run.sync_last_version(run.load_config())
    assert p.stat().st_mtime_ns == mtime


def test_屏幕边缘坐标直接跳过():
    class _Fake:
        cfg = {"capture": {"ignore_processes": []}}

    # 拖选冲到屏幕外时的坐标，不该起任务
    assert run.App._skip_point(_Fake(), -50000, -50000) is True


def test_忽略名单为空时中间点不跳过():
    class _Fake:
        cfg = {"capture": {"ignore_processes": []}}

    # 名单为空时，任何窗口都不该被判成"该跳过"
    assert run.App._skip_point(_Fake(), 500, 500) is False


def test_缺少配置段也不抛异常():
    class _Fake:
        cfg = {}

    assert run.App._skip_point(_Fake(), 500, 500) is False