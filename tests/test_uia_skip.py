# -*- coding: utf-8 -*-
"""UIA 跳过名单：某进程连续失败 N 次后不再问 UIA。"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import capturer as cap  # noqa: E402


@pytest.fixture(autouse=True)
def _clean():
    cap.reset_uia_skip()
    yield
    cap.reset_uia_skip()


def test_skip_after_limit():
    assert cap.uia_skipped("doubao.exe") is False
    assert cap.note_uia_result("doubao.exe", False, limit=3) is False
    assert cap.note_uia_result("doubao.exe", False, limit=3) is False
    assert cap.uia_skipped("doubao.exe") is False
    # 第三次才拉黑，并返回 True 让调用方写一条日志
    assert cap.note_uia_result("doubao.exe", False, limit=3) is True
    assert cap.uia_skipped("doubao.exe") is True


def test_skip_is_per_process():
    for _ in range(3):
        cap.note_uia_result("doubao.exe", False)
    assert cap.uia_skipped("doubao.exe") is True
    assert cap.uia_skipped("notepad.exe") is False


def test_success_resets_counter():
    cap.note_uia_result("code.exe", False)
    cap.note_uia_result("code.exe", False)
    assert cap.uia_skipped("code.exe") is False
    cap.note_uia_result("code.exe", True)     # 成功一次就把账清了
    cap.note_uia_result("code.exe", False)
    cap.note_uia_result("code.exe", False)
    assert cap.uia_skipped("code.exe") is False
    cap.note_uia_result("code.exe", False)
    assert cap.uia_skipped("code.exe") is True


def test_success_clears_existing_skip():
    for _ in range(3):
        cap.note_uia_result("a.exe", False)
    assert cap.uia_skipped("a.exe") is True
    cap.note_uia_result("a.exe", True)
    assert cap.uia_skipped("a.exe") is False


def test_name_is_case_insensitive():
    for _ in range(3):
        cap.note_uia_result("Doubao.EXE", False)
    assert cap.uia_skipped("doubao.exe") is True
    assert cap.uia_skipped("DOUBAO.EXE") is True


def test_empty_proc_is_ignored():
    assert cap.note_uia_result("", False) is False
    assert cap.uia_skipped("") is False


def test_reset_one_process():
    for _ in range(3):
        cap.note_uia_result("a.exe", False)
    for _ in range(3):
        cap.note_uia_result("b.exe", False)
    cap.reset_uia_skip("a.exe")
    assert cap.uia_skipped("a.exe") is False
    assert cap.uia_skipped("b.exe") is True


def test_limit_from_config_floor():
    # 配成 0 或负数时按 1 处理：一次失败就跳过，不能变成"永远不跳过"
    assert cap.note_uia_result("x.exe", False, limit=0) is True
    assert cap.uia_skipped("x.exe") is True