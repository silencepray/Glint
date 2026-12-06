# -*- coding: utf-8 -*-
"""文本清洗、分段、缓存：都是纯函数或纯内存对象，不碰网络。"""

from __future__ import annotations

from translator import BaseEngine, CachedEngine, Result, chunk_text, clean_output


# ------------------------------------------------------------------ clean_output

def test_反转义html实体():
    assert clean_output("a &amp; b &lt;c&gt;") == "a & b <c>"


def test_去掉控制字符():
    assert clean_output("a\x00b\x07c") == "abc"


def test_保留换行和制表符():
    assert clean_output("第一行\n第二行\t结尾") == "第一行\n第二行\t结尾"


def test_去首尾空白():
    assert clean_output("  hello world  \n") == "hello world"


def test_空输入不报错():
    assert clean_output("") == ""
    assert clean_output(None) == ""


# ------------------------------------------------------------------ chunk_text

def test_短文本原样一块():
    text = "一句话。"
    assert chunk_text(text, limit=420) == [text]


def test_按句末标点切分且不超长():
    text = "第一句。第二句！第三句？" * 20
    chunks = chunk_text(text, limit=60)
    assert len(chunks) > 1
    assert all(len(c) <= 60 for c in chunks)
    # 切分不能丢字
    assert "".join(chunks) == text


def test_超长单句硬切():
    text = "啊" * 250            # 没有任何句末标点
    chunks = chunk_text(text, limit=100)
    assert len(chunks) == 3
    assert all(len(c) <= 100 for c in chunks)
    assert "".join(chunks) == text


def test_中英标点都能当边界():
    text = "hello world. this is fine! next one? " * 12
    chunks = chunk_text(text, limit=50)
    assert all(len(c) <= 50 for c in chunks)
    assert "".join(chunks) == text


def test_恰好等于上限不切():
    text = "a" * 50
    assert chunk_text(text, limit=50) == [text]


# ------------------------------------------------------------------ CachedEngine

class _FakeEngine(BaseEngine):
    """记账用的假引擎：数一下真正被调用了多少次。"""

    name = "fake"

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def translate(self, text: str, target_lang: str, source_lang: str = "auto") -> Result:
        self.calls.append((text, target_lang))
        if text == "boom":
            return Result(text="", target_lang=target_lang, error="假装失败")
        return Result(
            text=f"[{target_lang}]{text}", target_lang=target_lang,
            engine=self.name, elapsed_ms=12,
        )


def test_缓存命中只调一次引擎():
    inner = _FakeEngine()
    cached = CachedEngine(inner, maxsize=8)
    first = cached.translate("你好", "en")
    second = cached.translate("你好", "en")

    assert len(inner.calls) == 1
    assert first.text == second.text == "[en]你好"
    # 命中缓存的耗时记 0，方便在浮窗上看出没走网络
    assert second.elapsed_ms == 0


def test_不同目标语言分开缓存():
    inner = _FakeEngine()
    cached = CachedEngine(inner, maxsize=8)
    cached.translate("你好", "en")
    cached.translate("你好", "ja")
    assert len(inner.calls) == 2


def test_超出容量淘汰最旧的():
    inner = _FakeEngine()
    cached = CachedEngine(inner, maxsize=2)
    cached.translate("a", "en")
    cached.translate("b", "en")
    cached.translate("c", "en")          # 挤掉 a
    assert len(inner.calls) == 3

    cached.translate("b", "en")          # 还在缓存里
    assert len(inner.calls) == 3

    cached.translate("a", "en")          # 已被淘汰，重新查
    assert len(inner.calls) == 4


def test_失败结果不写缓存():
    inner = _FakeEngine()
    cached = CachedEngine(inner, maxsize=8)
    r1 = cached.translate("boom", "en")
    r2 = cached.translate("boom", "en")

    assert r1.error and r2.error
    # 失败要是被缓存，用户点重试就永远好不了
    assert len(inner.calls) == 2