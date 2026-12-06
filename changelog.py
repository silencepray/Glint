# -*- coding: utf-8 -*-
"""版本亮点：升级后托盘气泡里那句话。

为什么单独一个文件，而不是写进 CHANGELOG.md 里现读：
* CHANGELOG 是给人看的长文，气泡只要一句话；
* 从 markdown 里抠句子太脆，改个标点就抽不出来；
* 这里一句一句写死，再配一条测试盯着"每个版本号在 CHANGELOG 里都得有标题"，
  两边就不会走散。

发新版本时：在 CHANGELOG.md 加一节，再在这里加一行。
"""

from __future__ import annotations

import re

# 版本 -> 气泡里那句"这版多了什么"。超过一行 Reader 会截断，控制在 40 字左右
HIGHLIGHTS: dict[str, str] = {
    "1.5.0": "启动静默查新版、整窗翻译、单词词典卡、DeepL/有道/彩云引擎、OCR 语言包一键跳转",
    "1.4.1": "正式更名为 Glint · 划词翻译",
    "1.4.0": "截图翻译、朗读译文、主引擎失败自动兜底、生词本导出、目录版更快",
    "1.3.0": "新增翻译历史、浮窗可钉住、快捷键可录制",
    "1.2.0": "支持大模型引擎、长文分段、翻译缓存",
}


def highlights(version: str) -> str:
    """取某个版本的亮点；没有登记就返回空串（那就只弹版本号）。"""
    return HIGHLIGHTS.get((version or "").strip(), "")


def bullets(version: str, limit: int = 3) -> list[str]:
    """把亮点拆成几条，给"关于"对话框或日志用。"""
    text = highlights(version)
    if not text:
        return []
    # 顿号和逗号都当分隔符：气泡里一行读着顺，拆成条目就得断开
    parts = [p.strip() for p in re.split(r"[、，,；;]", text)]
    return [p for p in parts if p][:limit]