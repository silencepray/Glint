# -*- coding: utf-8 -*-
"""检查更新的纯逻辑：版本比较、说明截取、失败静默。"""

from __future__ import annotations

import json
import urllib.error

import pytest

import updates


def test_parse_version_handles_prefix_and_prerelease():
    assert updates.parse_version("v1.5.0") == (1, 5, 0)
    assert updates.parse_version("1.5") == (1, 5)
    # 预发布后缀不该让它比正式版大
    assert not updates.is_newer("1.5.0-rc1", "1.5.0")
    # 预发布后缀整体不参与比较，v2.0.0-beta.3 就是 2.0.0
    assert updates.parse_version("v2.0.0-beta.3") == (2, 0, 0)
    assert not updates.is_newer("2.0.0-beta.3", "2.0.0")


def test_is_newer_compares_numerically_not_lexically():
    # 字符串比较会把 "1.10.0" 判成小于 "1.9.0"
    assert updates.is_newer("1.10.0", "1.9.0")
    assert updates.is_newer("1.5", "1.4.1")
    assert not updates.is_newer("1.4.1", "1.4.1")
    assert not updates.is_newer("1.4.0", "1.4.1")


def test_first_paragraph_skips_noise():
    body = "# 1.5.0\n\n- **新增**：词典卡片\n- 另一条\n"
    assert updates._first_paragraph(body) == "新增：词典卡片"
    assert updates._first_paragraph("```\ncode\n```\n") == ""
    long = "a" * 200
    got = updates._first_paragraph(long)
    assert len(got) == 120 and got.endswith("…")


class _FakeResp:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _serve(monkeypatch, payload=None, exc=None):
    def fake_urlopen(req, timeout=0):
        if exc is not None:
            raise exc
        return _FakeResp(json.dumps(payload).encode("utf-8"))

    monkeypatch.setattr(updates.urllib.request, "urlopen", fake_urlopen)


def test_check_returns_info_when_remote_is_newer(monkeypatch):
    _serve(monkeypatch, {
        "tag_name": "v1.5.0",
        "html_url": "https://example.invalid/r",
        "body": "**新功能**\n更多内容",
        "published_at": "2026-12-06T00:00:00Z",
    })
    info = updates.check("1.4.1")
    assert info is not None
    assert info.version == "1.5.0"
    assert info.url == "https://example.invalid/r"
    assert info.notes == "新功能"


def test_check_returns_none_when_same_version(monkeypatch):
    _serve(monkeypatch, {"tag_name": "v1.4.1", "html_url": "x", "body": ""})
    assert updates.check("1.4.1") is None


def test_check_is_silent_on_network_error(monkeypatch):
    # 国内直连被重置就是这条路：不许抛、不许打 warning
    _serve(monkeypatch, exc=urllib.error.URLError("Connection reset"))
    assert updates.check("1.4.1") is None


def test_check_is_silent_on_bad_json(monkeypatch):
    def fake_urlopen(req, timeout=0):
        return _FakeResp(b"<html>blocked</html>")

    monkeypatch.setattr(updates.urllib.request, "urlopen", fake_urlopen)
    assert updates.check("1.4.1") is None


def test_check_can_be_disabled_by_env(monkeypatch):
    monkeypatch.setenv(updates.DISABLE_ENV, "1")
    _serve(monkeypatch, {"tag_name": "v9.9.9"})
    assert updates.check("1.4.1") is None


def test_check_without_tag_is_ignored(monkeypatch):
    _serve(monkeypatch, {"html_url": "x"})
    assert updates.check("1.4.1") is None


@pytest.mark.parametrize("current", ["1.4.1", "1.4.0", "1.4"])
def test_check_reports_against_any_local_form(monkeypatch, current):
    _serve(monkeypatch, {"tag_name": "v1.5.0", "html_url": "u", "body": ""})
    assert updates.check(current).version == "1.5.0"