# -*- coding: utf-8 -*-
"""整窗取字：把当前前台窗口里的可见文字尽量按阅读顺序扒出来。

走 Windows UI Automation（和划词取词用的是同一套，只是从上往下遍历）：
- 文本框/编辑框读 ValuePattern，文档类读 TextPattern，剩下的文本类控件读 Name；
- 同一个字符串在祖先容器里重复出现时只留第一次（否则整段会被复制好几遍）；
- 时间到了就停手，返回已拼好的部分——长文档慢一点没关系，卡死不行。

这条路只能拿到"UIA 树里有的"文字：网页（Chrome/Edge）、Electron 应用、
记事本、Office、WPS 都还行；某些自绘界面（游戏、部分 Java 程序）树里是空的，
这种情况下 collect() 返回空串，由上层告诉用户"这个窗口读不到文字"。
"""

from __future__ import annotations

import ctypes
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Optional

# 单个控件最多收这么多字：某些文档控件的 GetText 会把整本说明书吐出来
MAX_NODE_CHARS = 20000
# 树最多往下钻几层，防止某些虚拟机控件无限嵌套
MAX_DEPTH = 24
# 一次整窗取字最多走多少个控件（浏览器页面动辄上万个节点）
MAX_NODES = 6000
# 判重只看开头这么长：长文里两段完全相同的概率很低，短标签重复概率很高
DEDUP_KEY = 60
# 这些控件整棵子树都是界面零件（工具栏/菜单/状态栏），文字收进来只是噪音
_SKIP_SUBTREE = {
    "ToolBarControl",
    "MenuBarControl",
    "MenuControl",
    "StatusBarControl",
    "TitleBarControl",
    "ScrollBarControl",
    "RibbonControl",
}
# 这些控件本身就是零件：按钮文案、"关闭标签页"之类，收进来会混在正文里
_SKIP_LEAF = {"ButtonControl", "MenuItemControl", "ThumbControl"}
# 主内容控件（文档/编辑框）有这么多字时，就只信它，不再拼界面零件
MAIN_MIN_CHARS = 60
# 图标字体的字符都落在私用区（Segoe Fluent Icons 之类），单独一行时纯属噪音
_ICON_CHARS = re.compile(r"[\ue000-\uf8ff\uf000-\uf0ff]")
# 形如 file:///… / https://… 的整串地址
_URL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*://\S*$")


@dataclass
class WindowText:
    title: str = ""
    text: str = ""
    blocks: list[str] = field(default_factory=list)
    truncated: bool = False
    hwnd: int = 0

    @property
    def ok(self) -> bool:
        return bool(self.text.strip())


def _user32():
    return ctypes.windll.user32


GA_ROOT = 2


def root_hwnd(hwnd: int) -> int:
    """取窗口的最外层句柄。

    Tk 的 Toplevel 在 Windows 上是"套娃"：winfo_id() 给的是里面那层，
    真正的顶层窗口（带标题栏、会被 GetForegroundWindow 返回的那个）是外面一层。
    比较"这是不是我们自己的窗口"之前，两边都得先换算到最外层。
    """
    if not hwnd:
        return 0
    try:
        root = int(_user32().GetAncestor(hwnd, GA_ROOT))
        return root or int(hwnd)
    except Exception:
        return int(hwnd)


def foreground_hwnd() -> int:
    try:
        return int(_user32().GetForegroundWindow())
    except Exception:
        return 0


def window_title(hwnd: int) -> str:
    """窗口标题（给侧栏当抬头用）。"""
    if not hwnd:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        _user32().GetWindowTextW(hwnd, buf, 512)
        return buf.value.strip()
    except Exception:
        return ""


def should_skip(hwnd: int, own: Optional[set[int]] = None) -> bool:
    """这个窗口该不该跳过：自己（Glint 的浮窗/设置窗/侧栏）和桌面/任务栏都不算。"""
    if not hwnd:
        return True
    if own:
        root = root_hwnd(hwnd)
        if hwnd in own or root in own:
            return True
    try:
        u = _user32()
        if u.IsWindowVisible(hwnd) == 0 or u.IsIconic(hwnd):
            return True
    except Exception:
        pass
    try:
        cls = ctypes.create_unicode_buffer(128)
        _user32().GetClassNameW(hwnd, cls, 128)
        # Progman/WorkerW 是桌面，Shell_TrayWnd 是任务栏
        if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd", "SysShadow"):
            return True
    except Exception:
        pass
    title = window_title(hwnd)
    if not title and not _has_children(hwnd):
        return True
    return False


def _has_children(hwnd: int) -> bool:
    try:
        return bool(_user32().GetWindow(hwnd, 5))  # GW_CHILD
    except Exception:
        return False


def _looks_like_url(text: str) -> bool:
    """整串就是一个 URL。浏览器文档节点的 ValuePattern 给的就是这个，不是正文。"""
    s = str(text or "").strip()
    return bool(s) and " " not in s and bool(_URL_RE.match(s))


def _value_of(ctrl) -> str:
    """取控件里的文本：ValuePattern 和 TextPattern 都试，谁给的字多用谁。

    注意 uiautomation 封装的是 UIA 的 COM 接口，取值是属性不是方法：
    ValuePattern.Value 取字符串，TextPattern 要经 DocumentRange.GetText() 才拿到正文
    （TextPattern 本身没有 GetText，直接调只会 AttributeError）。

    两个都要试，是因为它们各有各的坑：Chrome 的文档节点 ValuePattern 给的是
    **页面 URL**，正文只在 TextPattern 里；而记事本的编辑框反过来。
    """
    value = ""
    getter = getattr(ctrl, "GetValuePattern", None)
    if getter is not None:
        try:
            pattern = getter()
            if pattern is not None:
                value = pattern.Value or ""
        except Exception:
            value = ""
    if value.strip():
        # 单行编辑框（搜索框、地址栏）没有 TextPattern，拿到就能走
        text = ""
        getter = getattr(ctrl, "GetTextPattern", None)
        if getter is not None:
            try:
                pattern = getter()
                if pattern is not None:
                    text = pattern.DocumentRange.GetText(MAX_NODE_CHARS) or ""
            except Exception:
                text = ""
        # 文档节点的 ValuePattern 是页面 URL，不是正文：正文优先
        if ctrl.ControlTypeName == "DocumentControl" and text.strip():
            return text
        if _looks_like_url(value) and text.strip():
            return text
        return text if len(text) > len(value) else value

    getter = getattr(ctrl, "GetTextPattern", None)
    if getter is not None:
        try:
            pattern = getter()
            if pattern is not None:
                value = pattern.DocumentRange.GetText(MAX_NODE_CHARS) or ""
        except Exception:
            value = ""
    if value.strip():
        return value

    try:
        name = ctrl.Name or ""
    except Exception:
        name = ""
    # Name 对按钮/链接有意义，对容器没意义：容器名基本等于窗口标题，收了会重复
    if name.strip() and ctrl.ControlTypeName not in _CONTAINER_TYPES:
        return name
    return ""


_CONTAINER_TYPES = {
    "PaneControl",
    "WindowControl",
    "GroupControl",
    "CustomControl",
    "DocumentControl",
    "TitleBarControl",
    "ToolBarControl",
    "MenuBarControl",
    "ScrollBarControl",
}


def _is_noise(piece: str) -> bool:
    """只有图标字形/标点的行不算文字。"""
    stripped = _ICON_CHARS.sub("", piece).strip()
    return not any(ch.isalnum() for ch in stripped)


def _children(ctrl) -> list:
    try:
        return list(ctrl.GetChildren())
    except Exception:
        return []


def collect(hwnd: int = 0, *, max_chars: int = 12000, timeout: float = 4.0) -> WindowText:
    """把窗口里的文字按 UIA 树顺序拼起来。

    hwnd 传 0 表示当前前台窗口。超时/max_chars 到顶就停，并标记 truncated。
    """
    hwnd = hwnd or foreground_hwnd()
    out = WindowText(hwnd=hwnd, title=window_title(hwnd))
    if not hwnd:
        return out

    try:
        import uiautomation as auto
    except Exception:
        logging.info("整窗翻译不可用：uiautomation 未安装")
        return out

    deadline = time.monotonic() + max(0.5, timeout)
    try:
        auto.SetGlobalSearchTimeout(1.0)
    except Exception:
        pass

    blocks: list[str] = []
    seen: set[str] = {""}
    total = 0
    visited = 0
    main_text = ""
    main_from_doc = False

    def walk(ctrl, depth: int) -> bool:
        """返回 False 表示"别再走这个分支了"（超时或收够了）。"""
        nonlocal total, visited, main_text, main_from_doc
        if time.monotonic() > deadline:
            out.truncated = True
            return False
        visited += 1
        if visited > MAX_NODES:
            out.truncated = True
            return False

        ctype = ctrl.ControlTypeName
        if ctype in _SKIP_SUBTREE:
            return True

        text = "" if ctype in _SKIP_LEAF else _value_of(ctrl)
        if text:
            # 正文控件（记事本的编辑框、浏览器的文档节点）单独记一份：
            # 它一个字就够了，不必再去拼菜单和按钮上的零件文字
            if ctype in ("DocumentControl", "EditControl") and len(text.strip()) > len(main_text.strip()):
                main_text = text
                # 文档节点就是正文本身（浏览器的页面、Word 的正文），
                # 它哪怕只有几个字，也比窗口里的"垂直标签栏大小调整手柄"更值得翻
                main_from_doc = ctype == "DocumentControl"
            for piece in str(text).splitlines():
                piece = piece.strip()
                if not piece or _is_noise(piece):
                    continue
                key = piece[:DEDUP_KEY]
                if key in seen:
                    continue
                seen.add(key)
                blocks.append(piece)
                total += len(piece)
                if total >= max_chars:
                    out.truncated = True
                    return False

        if depth >= MAX_DEPTH:
            return True
        for child in _children(ctrl):
            if not walk(child, depth + 1):
                return False
        return True

    try:
        root = auto.ControlFromHandle(hwnd)
    except Exception as e:
        logging.info("整窗翻译：拿不到窗口的 UIA 根节点（%s）", e)
        return out

    if root is None:
        return out

    try:
        with auto.UIAutomationInitializerInThread():
            walk(root, 0)
    except Exception as e:
        # 遍历过程中窗口被关掉/切走很常见，已收到的部分仍然可用
        logging.info("整窗翻译遍历中断：%s", e)

    # 正文够长（或者本来就是文档节点的正文）就只交正文：
    # 混进"文件 编辑 查看""最小化 关闭"只会干扰阅读和翻译
    if main_text.strip() and (main_from_doc or len(main_text.strip()) >= MAIN_MIN_CHARS):
        picked: list[str] = []
        for piece in main_text.splitlines():
            piece = piece.strip()
            if piece and not _is_noise(piece):
                picked.append(piece)
        blocks = picked

    out.blocks = blocks
    out.text = "\n".join(blocks)[:max_chars]
    logging.info("整窗翻译取字：%s 个控件 → %s 段 / %s 字（%s）",
                 visited, len(blocks), len(out.text), out.title or "(无标题)")
    return out


if __name__ == "__main__":  # 手动验证：python window_text.py [秒数]
    import sys

    delay = float(sys.argv[1]) if len(sys.argv) > 1 else 3.0
    print(f"{delay:.0f} 秒后读取当前前台窗口的文字，请切到目标窗口…")
    time.sleep(delay)
    got = collect()
    print(f"窗口：{got.title or '(无标题)'}  {len(got.text)} 字")
    print("-" * 60)
    print(got.text)