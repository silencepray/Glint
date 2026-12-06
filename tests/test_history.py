# -*- coding: utf-8 -*-
"""history 模块：落盘、裁剪、收藏、搜索、时间格式。"""

from __future__ import annotations

import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import history as hist  # noqa: E402


def _entry(src="hello", dst="你好", tgt="zh-CN", **kw):
    return hist.make_entry(src, translated=dst, target_lang=tgt, **kw)


# ------------------------------------------------------------------ 写入/读取


def test_append_and_load_newest_first(tmp_path):
    p = str(tmp_path / "h.jsonl")
    hist.append(_entry("one", "一"), p)
    hist.append(_entry("two", "二"), p)
    items = hist.load(p)
    assert [e["src"] for e in items] == ["two", "one"]
    assert items[0]["dst"] == "二"


def test_load_missing_file_is_empty(tmp_path):
    assert hist.load(str(tmp_path / "nope.jsonl")) == []


def test_load_skips_broken_line(tmp_path):
    p = tmp_path / "h.jsonl"
    p.write_text('{"src":"ok","dst":"好","ts":1}\nnot json\n', encoding="utf-8")
    items = hist.load(str(p))
    assert len(items) == 1 and items[0]["src"] == "ok"


def test_append_survives_unwritable_path(tmp_path):
    # 目录当文件用：写不进去也不能抛异常（否则会炸到翻译主流程）
    bad = str(tmp_path / "dir_as_file")
    os.makedirs(bad, exist_ok=True)
    hist.append(_entry(), bad)   # 不抛就算过


def test_load_limit_keeps_last():
    # 直接构造文件，验证 limit 取的是"最后 N 条"而不是"前 N 条"
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "h.jsonl")
        for i in range(10):
            hist.append(_entry(f"t{i}", f"r{i}"), p)
        items = hist.load(p, limit=3)
        assert [e["src"] for e in items] == ["t9", "t8", "t7"]


# ------------------------------------------------------------------ 裁剪


def test_trim_keeps_last_n(tmp_path):
    p = str(tmp_path / "h.jsonl")
    for i in range(20):
        hist.append(_entry(f"t{i}", f"r{i}"), p)
    hist.trim(p, max_entries=5)
    items = hist.load(p)
    assert [e["src"] for e in items] == ["t19", "t18", "t17", "t16", "t15"]
    assert hist.count(p) == 5


def test_trim_noop_when_under_limit(tmp_path):
    p = str(tmp_path / "h.jsonl")
    hist.append(_entry("a", "A"), p)
    hist.trim(p, max_entries=500)
    assert hist.count(p) == 1


def test_append_auto_trim_when_file_grows(tmp_path, monkeypatch):
    p = str(tmp_path / "h.jsonl")
    # 把软上限压到很小，让 append 触发一次自动裁剪
    monkeypatch.setattr(hist, "SOFT_LIMIT_BYTES", 200)
    monkeypatch.setattr(hist, "MAX_ENTRIES", 3)
    for i in range(12):
        hist.append(_entry(f"text-{i}" * 5, f"译文{i}"), p)
    assert hist.count(p) <= 3
    assert hist.load(p)[0]["src"].startswith("text-11")


def test_append_trims_only_after_trigger(tmp_path, monkeypatch):
    """滞后裁剪：没到 TRIM_TRIGGER 不重写文件，到了才裁回 MAX_ENTRIES。"""
    p = str(tmp_path / "h.jsonl")
    monkeypatch.setattr(hist, "MAX_ENTRIES", 3)
    monkeypatch.setattr(hist, "TRIM_TRIGGER", 6)
    monkeypatch.setattr(hist, "SOFT_LIMIT_BYTES", 10**9)   # 只测条数这一路

    for i in range(6):
        hist.append(_entry(f"t{i}", f"r{i}"), p)
    # 6 条正好等于触发线：不裁
    assert hist.count(p) == 6

    hist.append(_entry("t6", "r6"), p)
    # 第 7 条越过触发线，裁回 3 条
    assert hist.count(p) == 3
    assert hist.load(p)[0]["src"] == "t6"


def test_search_result_text_is_shortened():
    """搜索结果存 800 字，普通翻译还是 4000 字。"""
    long_text = "字" * 5000
    search = hist.make_entry("q", translated=long_text, target_lang="zh-CN", kind="search")
    normal = hist.make_entry("q", translated=long_text, target_lang="zh-CN", kind="translate")
    assert len(search["dst"]) == hist.MAX_DST_TEXT
    assert len(normal["dst"]) == hist.MAX_TEXT
    assert search["dst"].endswith("…")


def test_clear(tmp_path):
    p = str(tmp_path / "h.jsonl")
    hist.append(_entry(), p)
    hist.clear(p)
    assert hist.load(p) == []
    hist.clear(p)   # 文件不存在也不报错


# ------------------------------------------------------------------ 导出


def test_export_tsv_is_tab_separated():
    e = _entry("hello\tworld", "你 好\n世界",
               source_lang="en", engine="baidu", ts=1767225600.0)
    text = hist.export_tsv([e])
    lines = text.strip().split("\n")
    assert lines[0].split("\t") == ["原文", "译文", "语言对", "引擎", "时间"]
    cells = lines[1].split("\t")
    assert len(cells) == 5
    # 制表符/换行被压成空格，否则一行会被拆成多列
    assert cells[0] == "hello world"
    assert cells[1] == "你 好 世界"
    assert cells[2] == "en→zh-CN"
    assert cells[3] == "baidu"


def test_export_txt_has_header_and_blocks():
    entries = [
        _entry("apple", "苹果", source_lang="en", engine="baidu"),
        _entry("banana", "香蕉", source_lang="en", engine="mymemory"),
    ]
    text = hist.export_txt(entries, title="Glint 生词本")
    assert text.startswith("Glint 生词本")
    assert "共 2 条" in text
    assert "apple" in text and "苹果" in text
    assert "banana" in text and "香蕉" in text
    # 每个词块三行：原文、译文、来源
    assert text.count("en→zh-CN") == 2


def test_export_empty_is_still_valid():
    assert "共 0 条" in hist.export_txt([])
    assert hist.export_tsv([]).strip().split("\n") == ["原文\t译文\t语言对\t引擎\t时间"]


def test_format_ts_handles_bad_value():
    assert hist.format_ts(0) == ""
    assert hist.format_ts(None) == ""


# ------------------------------------------------------------------ 条目内容


def test_make_entry_fields():
    e = hist.make_entry(
        "hello", translated="你好", target_lang="zh-CN",
        source_lang="en", engine="baidu", kind="translate",
    )
    assert e["src"] == "hello"
    assert e["dst"] == "你好"
    assert e["tgt_lang"] == "zh-CN"
    assert e["src_lang"] == "en"
    assert e["engine"] == "baidu"
    assert e["kind"] == "translate"
    assert abs(e["ts"] - time.time()) < 5


def test_make_entry_defaults():
    e = hist.make_entry("x", translated="y", target_lang="")
    assert e["src_lang"] == "auto"
    assert e["kind"] == "translate"
    assert e["ms"] == 0


def test_make_entry_keeps_elapsed():
    e = hist.make_entry("x", translated="y", target_lang="zh-CN", elapsed_ms=118)
    assert e["ms"] == 118


def test_clean_text_strips_and_truncates():
    assert hist.clean_text("  a\r\nb  ") == "a\nb"
    long = "x" * (hist.MAX_TEXT + 50)
    out = hist.clean_text(long)
    assert len(out) == hist.MAX_TEXT
    assert out.endswith("…")


def test_entry_key_stable_and_distinct():
    a = _entry("hello", "你好")
    b = _entry("hello", "你好")
    c = _entry("hello", "您好")
    assert hist.entry_key(a) == hist.entry_key(b)
    assert hist.entry_key(a) != hist.entry_key(c)
    # 目标语言不同也算不同条目
    assert hist.entry_key(a) != hist.entry_key(_entry("hello", "你好", tgt="ja"))


# ------------------------------------------------------------------ 收藏


def test_toggle_favorite_add_then_remove(tmp_path):
    p = str(tmp_path / "f.jsonl")
    e = _entry("hello", "你好")
    assert hist.is_favorite(e, p) is False
    assert hist.toggle_favorite(e, p) is True
    assert hist.is_favorite(e, p) is True
    assert len(hist.favorites(p)) == 1
    assert hist.toggle_favorite(e, p) is False
    assert hist.is_favorite(e, p) is False
    assert hist.favorites(p) == []


def test_favorite_is_idempotent_by_entry(tmp_path):
    p = str(tmp_path / "f.jsonl")
    hist.toggle_favorite(_entry("a", "A"), p)
    hist.toggle_favorite(_entry("b", "B"), p)
    # 同一条再点一次是取消，不会变成两条
    hist.toggle_favorite(_entry("a", "A"), p)
    assert [e["src"] for e in hist.favorites(p)] == ["b"]


def test_favorites_newest_first(tmp_path):
    p = str(tmp_path / "f.jsonl")
    for k in "abc":
        hist.toggle_favorite(_entry(k, k.upper()), p)
    assert [e["src"] for e in hist.favorites(p)] == ["c", "b", "a"]


def test_favorite_keys_matches_entries(tmp_path):
    p = str(tmp_path / "f.jsonl")
    hist.toggle_favorite(_entry("a", "A"), p)
    assert hist.favorite_keys(p) == {hist.entry_key(_entry("a", "A"))}


def test_favorites_file_isolated_from_history(tmp_path):
    h = str(tmp_path / "h.jsonl")
    f = str(tmp_path / "f.jsonl")
    hist.append(_entry("a", "A"), h)
    hist.toggle_favorite(_entry("a", "A"), f)
    assert hist.count(h) == 1
    assert len(hist.favorites(f)) == 1


# ------------------------------------------------------------------ 搜索


def test_match_by_src_dst_engine():
    e = _entry("Python decorator", "装饰器", engine="baidu")
    assert hist.match(e, "")            # 空关键词全通过
    assert hist.match(e, "python")      # 不区分大小写
    assert hist.match(e, "装饰")
    assert hist.match(e, "baidu")
    assert not hist.match(e, "ruby")


def test_match_searches_lang_codes():
    e = _entry("x", "y", tgt="ja")
    assert hist.match(e, "ja")


# ------------------------------------------------------------------ 时间


def test_format_time_today(tmp_path):
    now = time.mktime((2026, 12, 6, 15, 30, 0, 0, 0, -1))
    ts = time.mktime((2026, 12, 6, 9, 5, 0, 0, 0, -1))
    assert hist.format_time(ts, now) == "09:05"


def test_format_time_yesterday_and_older():
    now = time.mktime((2026, 12, 6, 15, 30, 0, 0, 0, -1))
    y = time.mktime((2026, 12, 5, 8, 0, 0, 0, 0, -1))
    assert hist.format_time(y, now).startswith("昨天")
    old = time.mktime((2026, 3, 1, 8, 0, 0, 0, 0, -1))
    assert hist.format_time(old, now).startswith("03-01")
    last_year = time.mktime((2025, 12, 30, 8, 0, 0, 0, 0, -1))
    assert hist.format_time(last_year, now).startswith("2025-12-30")


def test_format_time_bad_input():
    assert hist.format_time(float("nan"), time.time()) == ""