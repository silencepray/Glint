# -*- coding: utf-8 -*-
"""检查有没有新版本。

只有一个原则：**任何失败都不许打扰用户**。国内直连 github.com 大概率被重置，
没开代理时请求必然失败——那不是错误，只是"这次没查到"，静默返回 None 就行。
所以这里不抛异常、不弹窗、不打 warning，最坏的结果是托盘菜单仍显示「检查更新…」。

这也是为什么不用 webhook / 常驻轮询：只在启动后查一次，用户手动点也查一次。
"""

from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Optional

API = "https://api.github.com/repos/silencepray/Glint/releases/latest"
RELEASES_PAGE = "https://github.com/silencepray/Glint/releases/latest"
UA = "Glint-UpdateCheck"

# 关掉检查的开关：调试、CI、离线演示时用
DISABLE_ENV = "GLINT_NO_UPDATE_CHECK"


@dataclass
class UpdateInfo:
    """查到的新版本。"""

    version: str          # 不带 v 的版本号，例如 1.5.0
    url: str              # 发布页（点一下就去下载）
    notes: str = ""        # 发布说明首段，给托盘气泡用
    published: str = ""    # 发布时间原样字符串


def parse_version(text: str) -> tuple[int, ...]:
    """把 "v1.5.0" / "1.5.0-rc1" / "1.5" 拆成可比较的数字元组。

    只取开头连续的数字段，遇到非数字段（-rc1、-beta）就停：预发布标记
    不该参与比较，否则 1.5.0-rc1 会被判成比 1.5.0 新。
    """
    body = (text or "").strip().lstrip("vV").split("-")[0].split("+")[0]
    nums: list[int] = []
    for part in body.split("."):
        digits = re.match(r"\d+", part)
        if not digits:
            break
        nums.append(int(digits.group()))
        if len(nums) == 4:
            break
    return tuple(nums) or (0,)


def is_newer(latest: str, current: str) -> bool:
    """latest 是否比 current 新。位数不同时右侧补 0 再比。"""
    a, b = parse_version(latest), parse_version(current)
    width = max(len(a), len(b))
    a += (0,) * (width - len(a))
    b += (0,) * (width - len(b))
    return a > b


def _first_paragraph(markdown: str, limit: int = 120) -> str:
    """从发布说明里挑一句能塞进托盘气泡的话。

    跳过标题、空行、列表符号和代码块，取第一段正常的正文。
    """
    in_code = False
    for raw in (markdown or "").splitlines():
        line = raw.strip()
        if line.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not line:
            continue
        if line.startswith(("#", ">", "|", "---")):
            continue
        line = re.sub(r"^[-*+]\s+", "", line)
        line = re.sub(r"[`*_]", "", line)
        if not line:
            continue
        return line if len(line) <= limit else line[: limit - 1] + "…"
    return ""


def check(current: str, timeout: float = 6.0) -> Optional[UpdateInfo]:
    """查最新版本；有更新的就返回 UpdateInfo，否则（含一切失败）返回 None。"""
    if os.environ.get(DISABLE_ENV):
        logging.debug("更新检查已通过 %s 关闭", DISABLE_ENV)
        return None

    req = urllib.request.Request(
        API,
        headers={
            "User-Agent": UA,
            "Accept": "application/vnd.github+json",
            # 6 小时缓存：就算启动十次也只真正打一次接口
            "Cache-Control": "max-age=21600",
        },
    )
    try:
        # 不显式传 proxy：urllib 默认读系统代理设置，用户开了代理就能通
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        logging.info("检查更新失败（不影响使用）：%s", e)
        return None
    except (json.JSONDecodeError, ValueError) as e:
        logging.info("检查更新返回无法解析：%s", e)
        return None

    tag = str(data.get("tag_name") or "").strip()
    if not tag:
        return None
    version = ".".join(str(n) for n in parse_version(tag))
    if not is_newer(version, current):
        logging.info("已是最新（线上 %s，本地 %s）", version, current)
        return None

    info = UpdateInfo(
        version=version,
        url=str(data.get("html_url") or RELEASES_PAGE),
        notes=_first_paragraph(str(data.get("body") or "")),
        published=str(data.get("published_at") or ""),
    )
    logging.info("发现新版本 %s（本地 %s）", info.version, current)
    return info


if __name__ == "__main__":  # pragma: no cover - 手动排查用
    from version import __version__

    got = check(__version__)
    print(f"本地 {__version__} → {'发现 ' + got.version if got else '没有更新 / 查不到'}")