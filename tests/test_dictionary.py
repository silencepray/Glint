# -*- coding: utf-8 -*-
"""词典卡片：只测纯逻辑，不打真网络。"""

from __future__ import annotations

import pytest

import dictionary as dic
from translator import Result, TranslationError

SAMPLE = [{
    "word": "hello",
    "phonetic": "/həˈləʊ/",
    "meanings": [
        {
            "partOfSpeech": "interjection",
            "definitions": [
                {"definition": "Used as a greeting.", "example": "Hello, is anyone there?"},
                {"definition": "Used to attract attention."},
                {"definition": "Used to express surprise."},
                {"definition": "第四条应该被截掉。"},
            ],
        },
        {
            "partOfSpeech": "noun",
            "definitions": [{"definition": "An utterance of hello."}],
        },
    ],
}]


@pytest.mark.parametrize("text", ["hello", "don't", "state-of-the-art", "Hello", "x"])
def test_is_word_accepts_single_words(text):
    assert dic.is_word(text)


@pytest.mark.parametrize("text", ["", "hello world", "你好", "123", "hello,", "hello-", "a b"])
def test_is_word_rejects_phrases(text):
    assert not dic.is_word(text)


def test_parse_entry_keeps_at_most_three_defs_and_two_examples():
    got = dic.parse_entry(SAMPLE)
    assert got["word"] == "hello"
    assert got["phonetic"] == "/həˈləʊ/"
    pos, defs, examples = got["meanings"][0]
    assert pos == "interjection"
    assert len(defs) == 3
    assert examples == ["Hello, is anyone there?"]
    assert got["meanings"][1][0] == "noun"


def test_parse_entry_tolerates_garbage():
    assert dic.parse_entry(None) is None
    assert dic.parse_entry({}) is None
    assert dic.parse_entry([]) is None
    # 有 word 但没有释义，也算查不到
    assert dic.parse_entry([{"word": "x", "meanings": []}]) is None


def test_phonetic_falls_back_to_phonetics_list():
    entry = {"word": "go", "phonetics": [{}, {"text": "/ɡəʊ/"}],
             "meanings": [{"partOfSpeech": "verb", "definitions": [{"definition": "move"}]}]}
    assert dic.parse_entry([entry])["phonetic"] == "/ɡəʊ/"


def test_render_layout():
    entry = dic.parse_entry(SAMPLE)
    text = dic.render(entry["word"], entry["phonetic"], entry["meanings"])
    lines = text.split("\n")
    assert lines[0] == "hello  /həˈləʊ/"
    assert lines[1] == "interjection. Used as a greeting；Used to attract attention；Used to express surprise"
    assert lines[2] == "例：Hello, is anyone there?"
    assert any(line.startswith("noun. ") for line in lines)


def test_render_without_phonetic_or_pos():
    assert dic.render("go", "", [("", ["move"], [])]) == "go\n· move"


class _Engine:
    def __init__(self, out=None, boom=False):
        self.out = out
        self.boom = boom
        self.got = []

    def translate(self, text, target, source_lang="auto"):
        self.got.append((text, target))
        if self.boom:
            raise TranslationError("down")
        return Result(text=self.out, target_lang=target)


def test_translate_lines_maps_each_line():
    eng = _Engine(out="打招呼\n引起注意\n表达惊讶\n名次")
    lines = ["a", "b", "c", "d"]
    assert dic.translate_lines(eng, lines, "zh-CN") == ["打招呼", "引起注意", "表达惊讶", "名次"]
    assert eng.got[0] == ("a\nb\nc\nd", "zh-CN")


def test_translate_lines_keeps_original_when_count_mismatch():
    eng = _Engine(out="只有一行")
    assert dic.translate_lines(eng, ["a", "b"], "zh-CN") == ["a", "b"]


def test_translate_lines_keeps_original_on_error():
    eng = _Engine(boom=True)
    assert dic.translate_lines(eng, ["a"], "zh-CN") == ["a"]


def test_translate_lines_skips_english_target():
    eng = _Engine(out="x")
    assert dic.translate_lines(eng, ["a"], "en") == ["a"]
    assert not eng.got


def test_card_builds_result(monkeypatch):
    monkeypatch.setattr(dic, "fetch", lambda word, timeout=6.0: dic.parse_entry(SAMPLE))
    r = dic.card("hello", _Engine(out="问候\n引起注意\n表达惊讶\n一声问候"), "zh-CN")
    assert r.engine == "dict"
    assert r.source_lang == "en"
    assert r.text.startswith("hello  /həˈləʊ/")
    assert "问候" in r.text


def test_card_returns_none_when_not_found(monkeypatch):
    monkeypatch.setattr(dic, "fetch", lambda word, timeout=6.0: None)
    assert dic.card("asdfghjkl", None, "zh-CN") is None


def test_card_english_target_keeps_definitions(monkeypatch):
    monkeypatch.setattr(dic, "fetch", lambda word, timeout=6.0: dic.parse_entry(SAMPLE))
    eng = _Engine(out="不该被调用")
    r = dic.card("hello", eng, "en")
    assert "Used as a greeting" in r.text
    assert not eng.got