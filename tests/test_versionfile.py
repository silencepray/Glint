# -*- coding: utf-8 -*-
"""版本资源生成器：四段补齐、字符串字段、语法可编译。"""

import make_versionfile as mv


def test_four_pads_to_four_parts():
    assert mv._four((1, 3)) == (1, 3, 0, 0)
    assert mv._four((2,)) == (2, 0, 0, 0)
    assert mv._four((1, 3, 0, 1)) == (1, 3, 0, 1)


def test_four_truncates_extra_parts():
    # Windows 只认四位，多出来的（比如 1.3.0.1.2）要砍掉而不是报错
    assert mv._four((1, 3, 0, 1, 2)) == (1, 3, 0, 1)


def test_render_uses_given_version():
    text = mv.render("2.4.1")
    assert "filevers=(2, 4, 1, 0)" in text
    assert "prodvers=(2, 4, 1, 0)" in text
    assert "StringStruct('FileVersion', '2.4.1')" in text


def test_render_carries_all_fields():
    text = mv.render("1.0.0")
    for key in (
        "CompanyName", "FileDescription", "FileVersion", "InternalName",
        "LegalCopyright", "OriginalFilename", "ProductName", "ProductVersion",
    ):
        assert f"StringStruct('{key}'" in text


def test_render_is_valid_python():
    # PyInstaller 是拿 eval 吃这个文件的，语法必须干净
    compile(mv.render("1.3.0"), "<version_info>", "exec")


def test_render_uses_chinese_lang_table():
    assert "080404b0" in mv.render("1.3.0")
    assert "[2052, 1200]" in mv.render("1.3.0")