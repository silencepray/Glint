# -*- coding: utf-8 -*-
"""三个新引擎的请求构造与密钥轮换。

全程不打真网络：把 translator 里发请求的两个函数替换掉，只看"发出去的是什么"。
"""

from __future__ import annotations

import hashlib

import pytest

import translator as tr
from translator import (
    BaiduEngine,
    CaiyunEngine,
    DeepLEngine,
    TranslationError,
    YoudaoEngine,
    _Rotator,
    _with_rotation,
    youdao_sign,
)


@pytest.fixture
def captured(monkeypatch):
    """记录调用，并返回可编程的响应队列。"""
    calls: list[dict] = []
    replies: list = []

    def fake_json(url, *, params=None, payload=None, headers=None, timeout=12.0, proxy=None):
        calls.append({"kind": "json", "url": url, "params": params, "payload": payload,
                      "headers": headers or {}})
        return replies.pop(0)

    def fake_form(url, *, fields, headers=None, timeout=12.0, proxy=None):
        calls.append({"kind": "form", "url": url, "fields": fields, "headers": headers or {}})
        return replies.pop(0)

    monkeypatch.setattr(tr, "_http_json", fake_json)
    monkeypatch.setattr(tr, "_http_form", fake_form)
    return calls, replies


# ------------------------------------------------------------------ DeepL


def test_deepl_uses_free_endpoint_for_fx_keys(captured):
    calls, replies = captured
    replies.append({"translations": [{"text": "你好"}]})
    r = DeepLEngine(["abc:fx"]).translate("hello", "zh-CN")
    assert r.text == "你好"
    assert calls[0]["url"] == DeepLEngine.FREE_ENDPOINT
    assert calls[0]["headers"]["Authorization"] == "DeepL-Auth-Key abc:fx"
    # 目标语言必须换成 DeepL 的大写码，否则它会 400
    assert calls[0]["fields"]["target_lang"] == "ZH-HANS"


def test_deepl_paid_key_hits_paid_endpoint(captured):
    calls, replies = captured
    replies.append({"translations": [{"text": "Hallo"}]})
    DeepLEngine(["realkey"]).translate("hello", "de", "en")
    assert calls[0]["url"] == DeepLEngine.PAID_ENDPOINT
    assert calls[0]["fields"]["source_lang"] == "EN-US"


def test_deepl_rotates_key_on_quota(captured):
    calls, replies = captured
    replies.append({"message": "Quota exceeded"})  # 没有 translations → 抛错
    replies.append({"translations": [{"text": "你好"}]})
    r = DeepLEngine(["k1:fx", "k2:fx"]).translate("hello", "zh-CN")
    assert r.text == "你好"
    assert calls[1]["headers"]["Authorization"] == "DeepL-Auth-Key k2:fx"


def test_deepl_requires_key():
    with pytest.raises(TranslationError):
        DeepLEngine(["", "  "])


# ------------------------------------------------------------------ 有道


def test_youdao_sign_matches_documented_rule():
    # truncate：≤20 用原文
    got = youdao_sign("app", "hello", "salt", "123", "secret")
    want = hashlib.sha256(b"apphellosalt123secret").hexdigest()
    assert got == want

    # >20：前 10 + 长度 + 后 10
    q = "a" * 30
    got = youdao_sign("k", q, "s", "t", "sec")
    want = hashlib.sha256(("k" + "a" * 10 + "30" + "a" * 10 + "s" + "t" + "sec").encode()).hexdigest()
    assert got == want


def test_youdao_request_fields_and_result(captured):
    calls, replies = captured
    replies.append({"errorCode": "0", "translation": ["你好"]})
    r = YoudaoEngine("ak", "as").translate("hello", "zh-CN")
    assert r.text == "你好"
    f = calls[0]["fields"]
    assert f["appKey"] == "ak" and f["signType"] == "v3"
    assert f["to"] == "zh-CHS"
    assert len(f["sign"]) == 64


def test_youdao_error_code_is_translated(captured):
    calls, replies = captured
    replies.append({"errorCode": "401"})
    with pytest.raises(TranslationError) as e:
        YoudaoEngine("ak", "as").translate("hello", "zh-CN")
    assert "余额不足" in str(e.value)


def test_youdao_rotates_credentials_on_411(captured):
    calls, replies = captured
    replies.append({"errorCode": "411"})
    replies.append({"errorCode": "0", "translation": ["你好"]})
    r = YoudaoEngine(credentials=[
        {"app_key": "k1", "app_secret": "s1"},
        {"app_key": "k2", "app_secret": "s2"},
    ]).translate("hello", "zh-CN")
    assert r.text == "你好"
    assert calls[1]["fields"]["appKey"] == "k2"


# ------------------------------------------------------------------ 彩云


def test_caiyun_builds_trans_type(captured):
    calls, replies = captured
    replies.append({"target": ["你好"]})
    CaiyunEngine("tok").translate("hello", "zh-CN")
    assert calls[0]["payload"]["trans_type"] == "en2zh"
    assert calls[0]["headers"]["x-authorization"] == "token tok"


def test_caiyun_refuses_unsupported_pair(captured):
    calls, replies = captured
    with pytest.raises(TranslationError) as e:
        CaiyunEngine("tok").translate("hello", "de")
    assert "中/英/日" in str(e.value)
    assert not calls


# ------------------------------------------------------------------ 百度多密钥


def test_baidu_rotates_on_quota(captured):
    calls, replies = captured
    replies.append({"error_code": "54003", "error_msg": "Invalid Access Limit"})
    replies.append({"trans_result": [{"dst": "你好"}]})
    r = BaiduEngine("a1", "s1", credentials=[{"appid": "a2", "secret": "s2"}]).translate(
        "hello", "zh-CN")
    assert r.text == "你好"
    assert calls[1]["params"]["appid"] == "a2"


def test_baidu_single_key_does_not_retry(captured):
    calls, replies = captured
    q = {"error_code": "54003", "error_msg": "Invalid Access Limit"}
    replies.extend([q, q])
    with pytest.raises(TranslationError):
        BaiduEngine("a1", "s1").translate("hello", "zh-CN")
    assert len(calls) == 1


def test_rotator_wraps_around():
    rot = _Rotator([{"k": 1}, {"k": 2}])
    assert rot.current() == {"k": 1}
    assert rot.rotate() and rot.current() == {"k": 2}
    assert rot.rotate() and rot.current() == {"k": 1}
    assert _Rotator([{"k": 1}]).rotate() is False
    assert _Rotator([]).current() == {}


def test_with_rotation_gives_up_after_all_keys(monkeypatch):
    rot = _Rotator([{"n": 1}, {"n": 2}])
    seen = []

    def boom(cred):
        seen.append(cred["n"])
        raise TranslationError("quota exceeded")

    with pytest.raises(TranslationError):
        _with_rotation(rot, boom)
    assert seen == [1, 2]


def test_non_quota_error_is_not_retried(captured):
    calls, replies = captured
    replies.append({"errorCode": "202"})
    with pytest.raises(TranslationError):
        YoudaoEngine(credentials=[
            {"app_key": "k1", "app_secret": "s1"},
            {"app_key": "k2", "app_secret": "s2"},
        ]).translate("hello", "zh-CN")
    assert len(calls) == 1


# ------------------------------------------------------------------ 工厂


def test_factory_builds_new_engines():
    cfg = {
        "engine": {
            "name": "deepl",
            "deepl": {"keys": ["k:fx"]},
            "youdao": {"app_key": "a", "app_secret": "b"},
            "caiyun": {"token": "t"},
        }
    }
    assert tr.build_engine(cfg).name == "deepl"
    assert tr.build_engine(cfg, name="youdao").name == "youdao"
    assert tr.build_engine(cfg, name="caiyun").name == "caiyun"


def test_factory_reports_missing_credentials():
    with pytest.raises(TranslationError):
        tr.build_engine({"engine": {"name": "deepl", "deepl": {}}})
    with pytest.raises(TranslationError):
        tr.build_engine({"engine": {"name": "caiyun", "caiyun": {}}})

def test_parse_credentials_multi_lines():
    from translator import parse_credentials

    text = "id1,secret1\nid2 secret2\n\n# 注释\n bad-line \nid3，secret3\nid1,secret1"
    got = parse_credentials(text, ("appid", "secret"))
    assert got == [
        {"appid": "id1", "secret": "secret1"},
        {"appid": "id2", "secret": "secret2"},
        {"appid": "id3", "secret": "secret3"},
    ]


def test_parse_credentials_single_field():
    from translator import parse_credentials

    got = parse_credentials("key-a\nkey-b", ("key",))
    assert got == [{"key": "key-a"}, {"key": "key-b"}]


def test_format_credentials_round_trip():
    from translator import format_credentials, parse_credentials

    creds = [{"key": "a"}, {"key": "b"}]
    assert format_credentials(creds, ("key",)) == "a\nb"
    assert parse_credentials(format_credentials(creds, ("key",)), ("key",)) == creds
