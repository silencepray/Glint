# -*- coding: utf-8 -*-
"""截图 OCR 的纯逻辑测试。

引擎本身是 Windows 自带的，测不了它的识别率；这里盯的是
"我们自己写的那部分"：识别结果怎么清理、引擎语言怎么挑、缺依赖时不炸。
"""

from __future__ import annotations

import ocr


def test_clean_去掉汉字之间的空格():
    # Windows OCR 的中文输出是 "翻 译 历 史"，不收拾就没法直接拿去翻译
    assert ocr.clean("翻 译 历 史") == "翻译历史"


def test_clean_保留英文单词间空格():
    assert ocr.clean("the  early   bird") == "the early bird"


def test_clean_中英混排():
    assert ocr.clean("早 起 的 鸟 有 虫 吃 but the second mouse") == (
        "早起的鸟有虫吃 but the second mouse"
    )


def test_clean_去掉中文标点前后的空格():
    assert ocr.clean("好 的 ， 就 这 么 办 。") == "好的，就这么办。"


def test_clean_标点两边是数字也收拾(monkeypatch):
    # "1 ． 4 ． 0" 这种是 OCR 把版本号拆开了，粘进翻译框很难看
    assert ocr.clean("Glint OCR 1 ． 4 ． 0") == "Glint OCR 1．4．0"


def test_clean_保留换行并丢掉空行():
    assert ocr.clean("第 一 行\n\n\n第 二 行\n") == "第一行\n第二行"


def test_clean_清空行尾空白():
    assert ocr.clean("abc   \ndef\t\n") == "abc\ndef"


def test_clean_空输入():
    assert ocr.clean("") == ""
    assert ocr.clean("   \n\t ") == ""


def test_preferred_language_优先中文(monkeypatch):
    monkeypatch.setattr(ocr, "languages", lambda: ["en-US", "zh-Hans-CN"])
    assert ocr.preferred_language() == "zh-Hans-CN"


def test_preferred_language_没有中文就用第一个(monkeypatch):
    monkeypatch.setattr(ocr, "languages", lambda: ["en-US", "ja-JP"])
    assert ocr.preferred_language() == "en-US"


def test_preferred_language_没有语言包返回空串(monkeypatch):
    monkeypatch.setattr(ocr, "languages", lambda: [])
    assert ocr.preferred_language() == ""


def test_available_跟着语言列表走(monkeypatch):
    monkeypatch.setattr(ocr, "languages", lambda: ["zh-Hans-CN"])
    assert ocr.available() is True
    monkeypatch.setattr(ocr, "languages", lambda: [])
    assert ocr.available() is False


def test_缺语言包时的提示写清了去哪儿装():
    # 用户看到 "unsupported" 只会来问，写清路径才有用
    assert "语" in ocr.MISSING_HINT and "OCR" in ocr.MISSING_HINT

def test_summary_lists_installed_packs(monkeypatch):
    monkeypatch.setattr(ocr, "languages", lambda: ["zh-Hans-CN", "en-US"])
    text = ocr.summary()
    assert "已装 2 种" in text
    assert "简体中文（zh-Hans-CN）" in text
    assert "英语（en-US）" in text


def test_summary_when_nothing_installed(monkeypatch):
    monkeypatch.setattr(ocr, "languages", lambda: [])
    assert "未安装" in ocr.summary()


def test_summary_keeps_unknown_tags(monkeypatch):
    monkeypatch.setattr(ocr, "languages", lambda: ["pt-BR"])
    assert "pt-BR" in ocr.summary()


def test_open_language_settings_returns_false_on_failure(monkeypatch):
    import os

    def boom(*a, **k):
        raise OSError("no handler")

    monkeypatch.setattr(os, "startfile", boom, raising=False)
    assert ocr.open_language_settings() is False


def test_missing_hint_mentions_one_click():
    # 提示里要写明"点这条提示能直达"，否则用户还是得自己翻设置
    assert "点这条提示" in ocr.MISSING_HINT
