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


# ---------------------------------------------------------------- 主引擎失败兜底


class _Ok(tr.BaseEngine):
    name = "ok"

    def __init__(self, text="译文"):
        self.text = text

    def translate(self, text, target_lang, source_lang="auto"):
        return tr.Result(text=self.text, target_lang=target_lang, engine=self.name)


class _Boom(tr.BaseEngine):
    name = "boom"

    def translate(self, text, target_lang, source_lang="auto"):
        raise tr.TranslationError("接口限流")


def test_fallback_not_used_when_primary_works():
    result, used = tr.translate_with_fallback(_Ok("主"), _Ok("备"), "hi", "zh-CN")
    assert result.text == "主"
    assert used is False


def test_fallback_used_when_primary_fails():
    result, used = tr.translate_with_fallback(_Boom(), _Ok("备"), "hi", "zh-CN")
    assert result.text == "备"
    assert used is True


def test_no_fallback_configured_reraises():
    with pytest.raises(tr.TranslationError):
        tr.translate_with_fallback(_Boom(), None, "hi", "zh-CN")


def test_fallback_failure_reports_its_own_error():
    with pytest.raises(tr.TranslationError, match="接口限流"):
        tr.translate_with_fallback(_Boom(), _Boom(), "hi", "zh-CN")


def test_unexpected_exception_is_not_hidden():
    class Weird(tr.BaseEngine):
        name = "weird"

        def translate(self, text, target_lang, source_lang="auto"):
            raise ValueError("代码 bug")

    # 只兜 TranslationError：别的异常说明是真 bug，不能拿备用引擎遮住
    with pytest.raises(ValueError):
        tr.translate_with_fallback(Weird(), _Ok(), "hi", "zh-CN")