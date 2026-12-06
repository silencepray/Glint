# -*- coding: utf-8 -*-
"""detect_lang / 语言码映射：只测纯函数，不碰网络。"""

from __future__ import annotations

import pytest

from langs import detect_lang, lang_name, mymemory_code


def test_纯中文判中文():
    assert detect_lang("这是一段中文句子，用来测试语言检测") == "zh-CN"


def test_日文汉字夹假名判日语():
    # 汉字占多数，但只要假名够比例就必须判 ja，不能判成中文
    assert detect_lang("日本語のテキストを検出するテストです") == "ja"


def test_日文短句假名达标也判日语():
    assert detect_lang("これはテスト") == "ja"


def test_韩文判韩语():
    assert detect_lang("이것은 한국어 문장입니다") == "ko"


def test_俄文判俄语():
    assert detect_lang("Это предложение на русском языке") == "ru"


def test_阿拉伯文判阿拉伯语():
    assert detect_lang("هذه جملة باللغة العربية") == "ar"


def test_泰文判泰语():
    assert detect_lang("นี่คือประโยคภาษาไทย") == "th"


def test_希腊文判希腊语():
    assert detect_lang("Αυτή είναι μια ελληνική πρόταση") == "el"


def test_希伯来文判希伯来语():
    assert detect_lang("זה משפט בעברית") == "he"


def test_天城文判印地语():
    assert detect_lang("यह हिंदी में एक वाक्य है") == "hi"


def test_英文判英语():
    assert detect_lang("This is an English sentence for testing") == "en"


def test_空字符串返回auto():
    assert detect_lang("") == "auto"


@pytest.mark.parametrize("text", ["12345", "**\\*\\*", "！？。，", "😀😀"])
def test_纯符号数字不参与判定(text):
    # 符号不该把文本稀释成 auto，也不该被当成某种文字
    assert detect_lang(text) == "auto"


def test_语言码映射():
    assert mymemory_code("zh-CN") == "zh-CN"
    assert mymemory_code("ja") == "ja-JP"
    # 未知语言码原样返回，别抛异常
    assert mymemory_code("xx-YY") == "xx-YY"
    assert lang_name("ja") == "日语"
    assert lang_name("xx-YY") == "xx-YY"