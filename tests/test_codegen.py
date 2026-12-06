# -*- coding: utf-8 -*-
"""搜索词构造：query_of / search_url。

这一层最容易回归——「装饰器 python」会被搜成装修，所以补词的规则要钉住。
"""

from __future__ import annotations

import pytest

from codegen import query_of, search_url

PY = {"search": {"engine": "baidu", "lang": "python", "lang_pos": "prefix"}}


def _cfg(**search):
    return {"search": search}


def test_中文默认补语言前缀():
    assert query_of("装饰器", PY) == "python 装饰器"


def test_后缀模式():
    cfg = _cfg(lang="java", lang_pos="suffix")
    assert query_of("线程池", cfg) == "线程池 java"


def test_纯英文术语不补():
    # decorator / RAII 本身就是编程词，加了语言反而把结果带偏
    assert query_of("decorator", PY) == "decorator"
    assert query_of("list comprehension", PY) == "list comprehension"


def test_已含语言名不重复补():
    assert query_of("python 装饰器", PY) == "python 装饰器"
    assert query_of("Java 线程池", PY) == "Java 线程池"


def test_普通搜索不补语言():
    # 设置里选「普通搜索」时 lang 是空字符串
    cfg = _cfg(lang="", lang_pos="prefix")
    assert query_of("今天天气", cfg) == "今天天气"


@pytest.mark.parametrize("term", ["", "   ", "\n\t "])
def test_空白词返回None(term):
    assert query_of(term, PY) is None


def test_多空格归一():
    assert query_of("  python   装饰器  ", PY) == "python 装饰器"


def test_百度地址():
    url = search_url("装饰器", PY)
    assert url.startswith("https://www.baidu.com/s?wd=")
    assert "python+%E8%A3%85%E9%A5%B0%E5%99%A8" in url


def test_必应地址():
    url = search_url("decorator", _cfg(engine="bing", lang="", lang_pos="prefix"))
    assert url.startswith("https://www.bing.com/search?q=")


def test_未知引擎退回百度():
    url = search_url("x", _cfg(engine="不存在的引擎"))
    assert "baidu.com" in url


def test_自定义url模板():
    url = search_url("x", _cfg(url_template="https://example.com/s?q={q}"))
    assert url == "https://example.com/s?q=x"