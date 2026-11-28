# -*- coding: utf-8 -*-
"""
主题
====
浮窗和设置窗口共用一套颜色定义，避免"浮窗很精致、设置页很土"。

两个内置主题：
    light   浅色（默认）
    dark    深色

还支持 auto：读 Windows 的"应用模式"注册表，跟随系统深浅色。
用户也能在设置里单独指定强调色，其余颜色由强调色派生，保证整体协调。
"""

from __future__ import annotations

import ctypes
from typing import Optional

# 基准色板。强调色留空时用这里的默认值。
_BASE = {
    "light": {
        "bg": "#ffffff",
        "bg_soft": "#f3f5f8",
        "bg_hover": "#eceff3",
        "fg": "#171a1f",
        "fg_soft": "#454c56",
        "muted": "#7c848e",
        "border": "#e2e5ea",
        "shadow": "#d8dce2",
        "divider": "#e6e9ee",
        "error": "#cf3346",
        "ok": "#178a5e",
        "accent": "#2f6feb",
        "accent_fg": "#ffffff",
        "is_dark": False,
    },
    "dark": {
        "bg": "#1e2024",
        "bg_soft": "#2a2e35",
        "bg_hover": "#31353b",
        "fg": "#e8eaee",
        "fg_soft": "#c3c8d0",
        "muted": "#8b929c",
        "border": "#34383f",
        "shadow": "#141619",
        "divider": "#3a3f48",
        "error": "#ff7d8c",
        "ok": "#48cd97",
        "accent": "#7ba6ff",
        "accent_fg": "#10151f",
        "is_dark": True,
    },
}


# --------------------------------------------------------------------------
# 颜色小工具
# --------------------------------------------------------------------------


def _rgb(color: str) -> tuple[int, int, int]:
    color = color.lstrip("#")
    if len(color) == 3:
        color = "".join(c * 2 for c in color)
    return int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16)


def _hex(rgb: tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(v))) for v in rgb)


def blend(a: str, b: str, t: float) -> str:
    """把 b 以比例 t 混进 a（t=0 得 a，t=1 得 b）。"""
    ra, ga, ba = _rgb(a)
    rb, gb, bb = _rgb(b)
    return _hex((ra + (rb - ra) * t, ga + (gb - ga) * t, ba + (bb - ba) * t))


def tint(color: str, t: float) -> str:
    """往白色方向提亮 / 往黑色方向压暗，t 为 -1..1。"""
    target = "#ffffff" if t >= 0 else "#000000"
    return blend(color, target, abs(t))


# --------------------------------------------------------------------------
# 系统深浅色
# --------------------------------------------------------------------------


def system_is_dark() -> bool:
    """读注册表判断 Windows 当前是深色还是浅色（读不到就当浅色）。"""
    try:
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        )
        try:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return int(value) == 0
        finally:
            winreg.CloseKey(key)
    except Exception:
        return False


def resolve_theme(name: Optional[str]) -> str:
    name = (name or "light").lower()
    if name == "auto":
        return "dark" if system_is_dark() else "light"
    return "dark" if name == "dark" else "light"


# --------------------------------------------------------------------------
# 取色板
# --------------------------------------------------------------------------


def palette(name: str = "light", accent: Optional[str] = None) -> dict:
    """
    返回一个完整色板字典，额外派生出：
        accent_soft   强调色的淡底（做语言标签胶囊）
        accent_hover  强调色的按下/悬停态
        on_accent     压在强调色上的文字色
    """
    base = dict(_BASE.get(name, _BASE["light"]))

    if accent:
        accent = accent.strip()
        if accent.startswith("#") and len(accent) in (4, 7):
            base["accent"] = accent
            base["accent_fg"] = "#ffffff" if not base["is_dark"] else "#10151f"

    soft_t = 0.12 if not base["is_dark"] else 0.18
    base["accent_soft"] = blend(base["bg"], base["accent"], soft_t)
    base["accent_hover"] = tint(base["accent"], -0.18 if not base["is_dark"] else 0.18)
    base["on_accent"] = base["accent_fg"]
    base["accent_line"] = blend(base["bg"], base["accent"], 1.0)
    return base


def theme_signature(p: dict) -> tuple:
    """用于判断"主题是否变了，需要重建窗口"。"""
    return (p.get("bg"), p.get("fg"), p.get("accent"), p.get("is_dark"))
