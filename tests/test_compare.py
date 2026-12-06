# -*- coding: utf-8 -*-
"""对照引擎的选路规则（translator.compare_engine_name / build_compare_engine）。"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import translator as tr  # noqa: E402


def cfg(primary="mymemory", compare=""):
    return {
        "engine": {
            "name": primary,
            "compare": compare,
            "mymemory": {"email": ""},
            "baidu": {"appid": "", "secret": ""},
            "openai": {"base_url": "", "api_key": "", "model": ""},
        }
    }


def test_compare_off_when_empty():
    assert tr.compare_engine_name(cfg(compare="")) == ""
    assert tr.build_compare_engine(cfg(compare="")) is None


def test_compare_off_when_same_as_primary():
    # 两边调同一个接口只会得到两段一样的译文，还多占一次限流额度
    assert tr.compare_engine_name(cfg("baidu", "baidu")) == ""
    assert tr.build_compare_engine(cfg("baidu", "baidu")) is None


def test_compare_on_when_different():
    assert tr.compare_engine_name(cfg("mymemory", "baidu")) == "baidu"


def test_compare_ignores_case_and_spaces():
    assert tr.compare_engine_name(cfg("mymemory", "  BAIDU ")) == "baidu"


def test_primary_defaults_to_mymemory():
    assert tr.primary_engine_name({}) == "mymemory"
    assert tr.compare_engine_name({"engine": {"compare": "mymemory"}}) == ""


def test_build_compare_engine_returns_engine():
    engine = tr.build_compare_engine(cfg("baidu", "mymemory"))
    assert engine is not None
    # 包了一层缓存，名字透传到内层
    assert getattr(engine, "name", "") in ("mymemory", "cached")


def test_build_compare_engine_unknown_name_is_none():
    # 配了个不认识的引擎名：对照是锦上添花，不能让它把整个翻译拖挂
    assert tr.build_compare_engine(cfg("mymemory", "不存在的引擎")) is None


def test_build_engine_name_override():
    # 主引擎是百度（还没填密钥），临时指定 mymemory 也能建出来
    engine = tr.build_engine(cfg("baidu"), name="mymemory")
    assert engine is not None


def test_build_engine_unknown_raises():
    with pytest.raises(tr.TranslationError):
        tr.build_engine(cfg("mymemory"), name="no-such-engine")