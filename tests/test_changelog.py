# -*- coding: utf-8 -*-
"""CHANGELOG 与升级气泡的同步守卫。

气泡内容写死在 changelog.HIGHLIGHTS 里，CHANGELOG.md 是给人看的长文——
两边最容易走散的地方是"发了新版本，只在 CHANGELOG 里写了一节"。
所以这里用测试盯住：每个登记了亮点的版本，CHANGELOG 里必须有对应标题。
"""

from __future__ import annotations

import re
from pathlib import Path

import changelog
from version import __version__

ROOT = Path(__file__).resolve().parent.parent
CHANGELOG_MD = ROOT / "CHANGELOG.md"


def _headings() -> list[str]:
    text = CHANGELOG_MD.read_text(encoding="utf-8")
    return re.findall(r"^##\s*\[?(\d+\.\d+\.\d+)\]?", text, re.M)


def test_changelog_文件存在且能读出标题():
    assert CHANGELOG_MD.exists(), "根目录得有 CHANGELOG.md"
    assert len(_headings()) >= 3


def test_每个登记的版本在_changelog_里都有标题():
    missing = [v for v in changelog.HIGHLIGHTS if v not in _headings()]
    assert not missing, f"这些版本有气泡文案但 CHANGELOG 没写：{missing}"


def test_当前版本已经在_changelog_里排上():
    # 发版前必须补齐：不然用户升上来只看到"暂无版本说明"
    assert __version__ in _headings()


def test_亮点文案够短():
    for ver, text in changelog.HIGHLIGHTS.items():
        assert text.strip(), f"{ver} 的亮点是空的"
        assert len(text) <= 60, f"{ver} 的亮点 {len(text)} 字，气泡会截断"


def test_highlights_未知版本返回空串():
    assert changelog.highlights("0.0.1") == ""
    assert changelog.highlights("") == ""
    assert changelog.highlights(" 1.4.0 ") == changelog.HIGHLIGHTS["1.4.0"]


def test_bullets_按逗号拆且可限条数():
    items = changelog.bullets("1.4.0", limit=5)
    assert len(items) >= 3
    assert all(i and i == i.strip() for i in items)
    assert len(changelog.bullets("1.4.0", limit=2)) == 2
    assert changelog.bullets("0.0.1") == []