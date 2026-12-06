# -*- coding: utf-8 -*-
"""
展示层
======
无边框、不抢焦点的置顶浮窗。视觉上是一张卡片：

    ┌──────────────────────────────┐
    │▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬▬│  顶部强调条（渐变，随状态变色）
    │ [EN → 简体中文]            ✕ │  语言胶囊 + 关闭
    │ ┌──────────────────────────┐ │
    │ │ Artificial intelligence… │ │  原文（淡底块，弱化）
    │ └──────────────────────────┘ │
    │ ──────────────────────────── │
    │ 人工智能正在改变我们的…       │  译文（大字重，主体）
    │                              │
    │ mymemory · 1.6s · 英语    复制│  元信息 + 复制
    └──────────────────────────────┘

四条硬约束（决定了下面所有实现细节，改代码前请先读）：

1) **绝对不能抢焦点。**
   浮窗一旦激活，用户原来的选区会失焦；更糟的是随后模拟的 Ctrl+C
   会复制到我们自己窗口里。所以 overrideredirect + WS_EX_NOACTIVATE
   + WS_EX_TOOLWINDOW 三件套缺一不可。

2) **窗口高度必须自己量。**
   tkinter 的 Text 高度由 height 属性决定，不会随内容自动变高。
   Tk 的 Text 又是惰性布局：只布局当前可视高度内的行，
   窗口还没定高时 count("displaylines") 数出来的行数取决于窗口大小，
   而不是取决于文字多少——循环依赖，没法直接用。

3) **先量后排。**
   先用 alpha=0 把窗口映射出来、撑到整屏高、update() 强制布局，
   数出真实行数，再一次性定稿尺寸和位置。用户看不到"先弹小窗再撑大"。

4) **不能挡住鼠标。**
   弹出位置在光标附近，如果鼠标正好落在窗内，"悬停暂停自动隐藏"
   会让它永远不消失。所以偏移量要够大，且上层会查询 is_point_inside
   来抑制"在浮窗上拖选也触发翻译"。
"""

from __future__ import annotations

import ctypes
import re
import tkinter as tk
from tkinter import font as tkfont
from typing import Callable, Optional

from langs import lang_name
from theme import blend, palette, resolve_theme, theme_signature, tint
from translator import Result

# CJK 字符在换行时逐字可断，拉丁字母要按词断
_CJK_CHAR = re.compile(
    r"[\u4e00-\u9fff\u3400-\u4dbf\u3040-\u30ff\u31f0-\u31ff\uac00-\ud7af\u3000-\u303f\uff00-\uffef]"
)

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
user32.GetAncestor.restype = ctypes.c_void_p
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.GetDC.argtypes = [ctypes.c_void_p]
user32.GetDC.restype = ctypes.c_void_p
user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
user32.ReleaseDC.restype = ctypes.c_int
user32.GetDpiForSystem.argtypes = []
user32.GetDpiForSystem.restype = ctypes.c_uint

gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
gdi32.GetDeviceCaps.argtypes = [ctypes.c_void_p, ctypes.c_int]
gdi32.GetDeviceCaps.restype = ctypes.c_int

dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
GA_ROOT = 2

SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79

DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2

# 结果区最多显示多少字。错误详情常常很长，截断后浮窗才不会被撑爆。
MAX_RESULT_CHARS = 1800


def dpi_scale() -> float:
    """当前系统 DPI 相对 96 的倍数，用于把配置里的逻辑像素换算成物理像素。"""
    try:
        dpi = user32.GetDpiForSystem()
        if dpi:
            return dpi / 96.0
    except Exception:
        pass
    try:
        dc = user32.GetDC(0)
        dpi = gdi32.GetDeviceCaps(dc, 88)  # LOGPIXELSX
        user32.ReleaseDC(0, dc)
        return (dpi or 96) / 96.0
    except Exception:
        return 1.0


def virtual_screen() -> tuple[int, int, int, int]:
    """多显示器下的虚拟桌面边界 (left, top, right, bottom)。"""
    x = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    y = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    w = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    h = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    if w <= 0 or h <= 0:
        return (0, 0, 1920, 1080)
    return (x, y, x + w, y + h)


class Popup:
    def __init__(self, root: tk.Tk, cfg: dict):
        self.root = root
        self.scale = dpi_scale()
        self.visible = False
        self.request_id = 0
        self._built = False
        self.win: Optional[tk.Toplevel] = None
        self._hide_job: Optional[str] = None
        self._fade_job: Optional[str] = None
        self._anim_job: Optional[str] = None
        self._result_text = ""
        self._loading = False
        self._state = "normal"
        self._anim_i = 0
        self._sig: tuple = ()
        # 钉住：一旦钉上就一直钉（本次运行内有效），不跟着每次翻译重置——
        # 用户点图钉的意图是"我接下来要反复对照，别关"
        self._pinned = False
        # 对照引擎那一栏；没开对照时这些一直不 pack
        self._cmp_active = False
        self._cmp_text = ""
        # 错误态的"重试"由主程序注入：它知道上一次的 (x, y, target, action)，
        # 浮窗只负责在错误态把这个按钮露出来
        self.retry_handler: Optional[Callable[[], None]] = None
        # 朗读同样由主程序接管：浮窗不碰 COM，只负责把"读这段、用这个语言"传出去
        self.speak_handler: Optional[Callable[[str, str], None]] = None
        self._origin_text = ""
        self._source_lang = "auto"
        self._target_lang = "zh-CN"
        self._speech_ok = True

        self.apply_config(cfg)

    # ---------------------------------------------------------------- 配置

    def apply_config(self, cfg: dict) -> None:
        p = cfg.get("popup", {}) or {}
        self.p = p

        self.width = self._px(p.get("width", 400))
        # 开对照时窗口会变宽，宽度用完要还原，所以留一份原始值
        self.base_width = self.width
        self.max_height = self._px(p.get("max_height", 340))
        self.offset_x = self._px(p.get("offset_x", 18))
        self.offset_y = self._px(p.get("offset_y", 22))
        self.auto_hide = float(p.get("auto_hide_sec", 9))
        self.fade = bool(p.get("fade", True))
        self.show_origin = bool(p.get("show_origin", True))

        self.font_family = p.get("font", "Microsoft YaHei UI")
        self.f_origin = self._px(p.get("origin_font_size", 9))
        self.f_result = self._px(p.get("result_font_size", 11))

        self.theme_name = resolve_theme(p.get("theme", "auto"))
        self.t = palette(self.theme_name, p.get("accent"))

        self.pad = self._px(14)
        self.wrap = self.width - self.pad * 2 - self._px(24)

        self._sig = theme_signature(self.t)

    def _px(self, v: float) -> int:
        return max(1, int(round(float(v) * self.scale)))

    def _font(self, size_px: int, bold: bool = False) -> tuple:
        # 负数字号表示"像素高度"，不受 tk scaling 影响，跨 DPI 表现稳定
        return (self.font_family, -size_px, "bold") if bold else (self.font_family, -size_px)

    # ---------------------------------------------------------------- 构建

    def _build(self) -> None:
        if self._built and self.win is not None:
            return
        self._built = True
        t = self.t

        self.win = tk.Toplevel(self.root)
        self.win.overrideredirect(True)
        self.win.withdraw()
        try:
            self.win.wm_attributes("-topmost", True)
            self.win.wm_attributes("-toolwindow", True)
            self.win.wm_attributes("-alpha", 0.0)
        except tk.TclError:
            pass
        self.win.configure(bg=t["shadow"])

        # 1px 外圈 + 1px 描边，模拟柔和边界（Tk 做不了真阴影，两层足够体面）
        outer = tk.Frame(self.win, bg=t["shadow"], padx=self._px(1), pady=self._px(1))
        outer.pack(fill="both", expand=True)
        border = tk.Frame(outer, bg=t["border"], padx=1, pady=1)
        border.pack(fill="both", expand=True)
        self.body = tk.Frame(border, bg=t["bg"])
        self.body.pack(fill="both", expand=True)

        # --- 顶部强调条 ---
        self.stripe = tk.Canvas(
            self.body, height=self._px(3), bg=t["bg"],
            highlightthickness=0, bd=0,
        )
        self.stripe.pack(fill="x")
        self._paint_stripe(t["accent"])

        # --- 头部：语言胶囊 + 关闭 ---
        self.head = tk.Frame(self.body, bg=t["bg"])
        self.head.pack(fill="x", padx=self.pad, pady=(self._px(9), 0))

        self.pill = tk.Frame(self.head, bg=t["accent_soft"])
        self.pill.pack(side="left")

        self.lang_lbl = tk.Label(
            self.pill, text="", bg=t["accent_soft"], fg=t["accent"],
            font=self._font(self._px(9), bold=True),
            padx=self._px(9), pady=self._px(2),
        )
        self.lang_lbl.pack()

        self.close_btn = tk.Label(
            self.head, text="✕", bg=t["bg"], fg=t["muted"],
            font=self._font(self._px(11)), cursor="hand2",
            padx=self._px(4), pady=self._px(1),
        )
        self.close_btn.pack(side="right")
        self.close_btn.bind("<Button-1>", lambda e: self._close())
        self.close_btn.bind("<Enter>", lambda e: self.close_btn.configure(fg=t["fg"]))
        self.close_btn.bind("<Leave>", lambda e: self.close_btn.configure(fg=t["muted"]))

        # --- 原文块 ---
        self.origin_box = tk.Frame(self.body, bg=t["bg_soft"])
        self.origin = tk.Label(
            self.origin_box, text="", bg=t["bg_soft"], fg=t["muted"],
            font=self._font(self._px(9)), anchor="w", justify="left",
            wraplength=self.wrap,
        )
        self.origin.pack(fill="x", padx=(self._px(10), self._px(26)), pady=self._px(7))

        # 原文的喇叭：要读原文时不用先划一遍再复制出去。
        # 用 place 浮在右上角，不参与 pack 顺序——否则"原文被隐藏又显示"时
        # 它会掉到原文下面去。
        self.origin_speak = tk.Label(
            self.origin_box, text="♪", bg=t["bg_soft"], fg=t["muted"],
            font=self._font(self._px(10)), cursor="hand2",
        )
        self.origin_speak.place(relx=1.0, x=-self._px(6), y=self._px(6), anchor="ne")
        self.origin_speak.bind("<Button-1>", lambda e: self._speak("origin"))
        self.origin_speak.bind("<Enter>", lambda e: self.origin_speak.configure(fg=t["accent"]))
        self.origin_speak.bind("<Leave>", lambda e: self.origin_speak.configure(fg=t["muted"]))

        # --- 分割线 ---
        self.sep = tk.Frame(self.body, bg=t["divider"], height=1)
        self.sep.pack(fill="x", padx=self.pad)

        # --- 译文 ---
        self.res_box = tk.Frame(self.body, bg=t["bg"])
        self.res_box.pack(fill="both", expand=True, padx=self.pad, pady=(self._px(9), 0))

        self.result = tk.Text(
            self.res_box, wrap="word", bd=0, highlightthickness=0,
            bg=t["bg"], fg=t["fg"], font=self._font(self.f_result),
            padx=0, pady=0, cursor="arrow", height=1, width=1,
            insertbackground=t["fg"],
        )
        self.result.pack(side="left", fill="both", expand=True)
        self.result.configure(state="disabled")

        # --- 对照栏（开"对照引擎"才 pack）---
        # 和主译文并排两栏，各自独立滚动。分隔线用一个 1px 的 Frame，
        # Tk 的 Text 没法画竖线，包一层最省事。
        self.cmp_div = tk.Frame(self.res_box, bg=t["divider"], width=self._px(1))
        self.cmp_box = tk.Frame(self.res_box, bg=t["bg"])
        self.cmp_head = tk.Label(
            self.cmp_box, text="", bg=t["bg"], fg=t["muted"],
            font=self._font(self._px(8)), anchor="w",
        )
        self.cmp_head.pack(fill="x")
        self.cmp_text = tk.Text(
            self.cmp_box, wrap="word", bd=0, highlightthickness=0,
            bg=t["bg"], fg=t["fg"], font=self._font(self.f_result),
            padx=0, pady=0, cursor="arrow", height=1, width=1,
            insertbackground=t["fg"],
        )
        self.cmp_text.pack(fill="both", expand=True)
        self.cmp_text.configure(state="disabled")

        self.scrollbar = tk.Scrollbar(
            self.res_box, command=self.result.yview,
            width=self._px(7), bd=0, highlightthickness=0,
            troughcolor=t["bg"], bg=t["bg_soft"],
            activebackground=t["muted"], relief="flat",
        )
        self.result.configure(yscrollcommand=self.scrollbar.set)

        # --- 底部 ---
        self.foot = tk.Frame(self.body, bg=t["bg"])
        self.foot.pack(fill="x", padx=self.pad, pady=(self._px(9), self._px(10)))

        self.meta = tk.Label(
            self.foot, text="", bg=t["bg"], fg=t["muted"],
            font=self._font(self._px(8)), anchor="w",
        )
        self.meta.pack(side="left")

        self.copy_btn = tk.Label(
            self.foot, text="复制", bg=t["bg"], fg=t["accent"],
            font=self._font(self._px(9), bold=True), cursor="hand2",
            padx=self._px(7), pady=self._px(2),
        )
        self.copy_btn.bind("<Button-1>", lambda e: self._copy())
        self.copy_btn.bind("<Enter>", lambda e: self.copy_btn.configure(bg=t["accent_soft"]))
        self.copy_btn.bind("<Leave>", lambda e: self.copy_btn.configure(bg=t["bg"]))

        # 图钉常驻脚注最右边（copy_btn 是动态 pack 的，后 pack 的会排在它左边）
        self.pin_btn = tk.Label(
            self.foot, text="钉住", bg=t["bg"], fg=t["muted"],
            font=self._font(self._px(9)), cursor="hand2",
            padx=self._px(7), pady=self._px(2),
        )
        self.pin_btn.pack(side="right")
        self.pin_btn.bind("<Button-1>", lambda e: self.toggle_pin())
        self.pin_btn.bind("<Enter>", lambda e: self.pin_btn.configure(bg=t["bg_hover"]))
        self.pin_btn.bind("<Leave>", lambda e: self.pin_btn.configure(bg=t["bg"]))

        # 朗读：读的是译文（原文那个喇叭在原文块里）。跟着 copy 一起动态出现
        self.speak_btn = tk.Label(
            self.foot, text="朗读", bg=t["bg"], fg=t["muted"],
            font=self._font(self._px(9)), cursor="hand2",
            padx=self._px(7), pady=self._px(2),
        )
        self.speak_btn.bind("<Button-1>", lambda e: self._speak("result"))
        self.speak_btn.bind("<Enter>", lambda e: self.speak_btn.configure(fg=t["accent"]))
        self.speak_btn.bind("<Leave>", lambda e: self.speak_btn.configure(fg=t["muted"]))

        # 重试只在错误态露出，且要主程序先注入 handler（它才知道上次在哪取的词）
        self.retry_btn = tk.Label(
            self.foot, text="重试", bg=t["bg"], fg=t["accent"],
            font=self._font(self._px(9), bold=True), cursor="hand2",
            padx=self._px(7), pady=self._px(2),
        )
        self.retry_btn.bind("<Button-1>", lambda e: self._retry())
        self.retry_btn.bind("<Enter>", lambda e: self.retry_btn.configure(bg=t["accent_soft"]))
        self.retry_btn.bind("<Leave>", lambda e: self.retry_btn.configure(bg=t["bg"]))

        self._sync_pin_button()

        # --- 拖动：只在头部区域生效 ---
        for w in (self.head, self.lang_lbl, self.pill):
            w.bind("<Button-1>", self._drag_start)
            w.bind("<B1-Motion>", self._drag_move)

        # 度量用的字体对象：算行数时要用
        self._measure_font = tkfont.Font(family=self.font_family, size=-self.f_result)
        self._linespace = self._measure_font.metrics("linespace")

        self._apply_no_activate()
        # 注：无边框窗口上 DWM 圆角会把内容区裁掉一块，实测会导致窗口下半部
        # 直接露出桌面，所以这里不做系统圆角，靠 1px 描边 + 淡入保证观感。

    def _paint_stripe(self, color: str) -> None:
        """画一条从强调色到浅色的渐变，作为卡片的视觉签名。"""
        if not self._built:
            return
        tip = tint(color, 0.55 if not self.t["is_dark"] else -0.35)
        try:
            self.stripe.delete("all")
            h = self._px(3)
            self.stripe.configure(height=h)
            for i in range(self.width + 8):
                c = blend(color, tip, i / max(1, self.width))
                self.stripe.create_line(i, 0, i, h, fill=c)
        except tk.TclError:
            pass

    def _set_state(self, state: str) -> None:
        """按状态换强调条颜色：正常=品牌色，失败=红，提示=灰。"""
        if state == self._state:
            return
        self._state = state
        self._paint_stripe(self._state_color())

    def _state_color(self) -> str:
        t = self.t
        return {
            "normal": t["accent"],
            "loading": t["accent"],
            "error": t["error"],
            "notice": t["muted"],
            "skipped": t["muted"],
        }.get(self._state, t["accent"])

    def _apply_no_activate(self) -> None:
        """给底层 HWND 加上 NOACTIVATE / TOOLWINDOW 扩展样式。"""
        try:
            self.win.update_idletasks()
            hwnd = int(self.win.winfo_id())
            root_hwnd = user32.GetAncestor(hwnd, GA_ROOT)
            if not root_hwnd:
                return
            style = user32.GetWindowLongPtrW(root_hwnd, GWL_EXSTYLE)
            user32.SetWindowLongPtrW(
                root_hwnd, GWL_EXSTYLE,
                ctypes.c_ssize_t(style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW),
            )
        except Exception:
            pass

    def _apply_rounded_corner(self) -> None:
        """Windows 11 上让系统给窗口加圆角；失败就算了，不影响功能。"""
        try:
            hwnd = int(self.win.winfo_id())
            root_hwnd = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
            pref = ctypes.c_int(DWMWCP_ROUND)
            dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(root_hwnd),
                ctypes.c_int(DWMWA_WINDOW_CORNER_PREFERENCE),
                ctypes.byref(pref),
                ctypes.sizeof(pref),
            )
        except Exception:
            pass

    # ---------------------------------------------------------------- 拖动

    def _drag_start(self, event) -> None:
        self._drag_ox = event.x_root - self.win.winfo_rootx()
        self._drag_oy = event.y_root - self.win.winfo_rooty()

    def _drag_move(self, event) -> None:
        self.win.geometry(f"+{event.x_root - self._drag_ox}+{event.y_root - self._drag_oy}")

    # ---------------------------------------------------------------- 内容

    def _set_result_text(self, text: str, color: Optional[str] = None) -> None:
        # 错误详情可能很长（HTTP 返回体一截就是两百字），
        # 不截断会把浮窗撑成一整屏，反而看不清
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + " …（已截断，完整内容见 translator.log）"

        self.result.configure(state="normal")
        self.result.delete("1.0", "end")
        if text:
            self.result.insert("1.0", text)
        self.result.configure(fg=color or self.t["fg"], state="disabled")
        self.result.yview_moveto(0)
        self._result_text = text

    def _truncate_origin(self, text: str, limit: int = 140) -> str:
        flat = " ".join(text.split())
        if len(flat) <= limit:
            return flat
        return flat[:limit] + f"  …（原文共 {len(text)} 字）"

    def _copy(self) -> None:
        text = self._result_text
        if not text or self._state in ("loading", "notice"):
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.root.update_idletasks()
        except tk.TclError:
            pass
        t = self.t
        self.copy_btn.configure(text="已复制 ✓", fg=t["ok"])
        self.root.after(1300, lambda: self.copy_btn.configure(text="复制", fg=t["accent"]))

    # ---------------------------------------------------------------- 钉住

    def toggle_pin(self) -> None:
        """锁住自动收起。

        钉住是"我接下来要照着它改代码/对照"的信号，所以不需要确认、
        也不要每次翻译都重新问一遍——一旦钉上就一直是钉住的。
        """
        self._pinned = not self._pinned
        self._sync_pin_button()
        if self._pinned:
            self._cancel_hide()
        else:
            self._schedule_hide()

    def _close(self) -> None:
        """点 ✕：钉住状态一起清掉，否则下次翻译会一直赖着不走。"""
        self._pinned = False
        self._sync_pin_button()
        self.hide()

    def _sync_pin_button(self) -> None:
        if not self._built or getattr(self, "pin_btn", None) is None:
            return
        t = self.t
        try:
            if self._pinned:
                self.pin_btn.configure(text="已钉住", fg=t["accent"])
            else:
                self.pin_btn.configure(text="钉住", fg=t["muted"])
        except tk.TclError:
            pass

    # ---------------------------------------------------------------- 重试

    def _retry(self) -> None:
        if self.retry_handler is None:
            return
        # 必须先把浮窗收起来：重试会在同一个坐标再取一次词，
        # 而 _start() 会跳过"触发点落在浮窗内"的请求
        self.hide()
        try:
            self.retry_handler()
        except Exception:
            pass

    # ---------------------------------------------------------------- 朗读

    def set_speech_available(self, ok: bool) -> None:
        """SAPI 初始化失败时把两个喇叭收起来，别给用户点不出声的按钮。"""
        self._speech_ok = bool(ok)
        self._sync_speak_buttons()

    def _sync_speak_buttons(self) -> None:
        if not self._built:
            return
        has_result = self._state == "normal" and bool(self._result_text.strip())
        if self._speech_ok and has_result:
            if not self._packed(self.speak_btn):
                self.speak_btn.pack(side="right", padx=(0, self._px(4)))
        else:
            self.speak_btn.pack_forget()

        show_origin = (
            self._speech_ok
            and bool(self._origin_text.strip())
            and self._packed(self.origin_box)
        )
        if show_origin:
            if not self.origin_speak.winfo_ismapped():
                self.origin_speak.place(
                    relx=1.0, x=-self._px(6), y=self._px(6), anchor="ne",
                )
        else:
            self.origin_speak.place_forget()

    def _speak(self, kind: str) -> None:
        """kind: "result" 读译文，其余读原文。"""
        if not self._speech_ok or self.speak_handler is None:
            return
        if kind == "result":
            text, lang = self._result_text, self._target_lang
        else:
            text, lang = self._origin_text, self._source_lang
        text = (text or "").strip()
        if not text:
            return
        try:
            self.speak_handler(text, lang)
        except Exception:
            pass

    # ---------------------------------------------------------------- 对照

    def _apply_width_dependent(self) -> None:
        """宽度变了要跟着重算的东西：原文换行宽度、顶部渐变条。"""
        self.wrap = self.width - self.pad * 2 - self._px(24)
        if not self._built:
            return
        try:
            self.origin.configure(wraplength=self.wrap)
        except tk.TclError:
            pass
        self._paint_stripe(self._state_color())

    def _clear_compare(self) -> None:
        """换一次新的翻译：收起对照栏、把宽度还原。"""
        if self._built and self._cmp_active:
            try:
                self.cmp_box.pack_forget()
                self.cmp_div.pack_forget()
                self.cmp_text.configure(state="normal")
                self.cmp_text.delete("1.0", "end")
                self.cmp_text.configure(state="disabled")
                self.cmp_head.configure(text="")
            except tk.TclError:
                pass
        self._cmp_active = False
        self._cmp_text = ""
        if self.width != self.base_width:
            self.width = self.base_width
            self._apply_width_dependent()

    def show_compare(self, rid: int, result: Result) -> None:
        """第二个引擎的结果到了：把浮窗切成两栏。

        主译文已经在左边了，这里只补右栏。宽度按 1.75 倍放宽并保持位置不动——
        用户可能正在读左边的字，跳位比"宽一点"更烦人。
        """
        if not self._built or not self.visible or rid != self.request_id:
            return
        text = (result.text or "").strip()
        if self._state != "normal" or not text:
            return

        t = self.t
        self._cmp_text = text
        try:
            self.cmp_head.configure(
                text=f"{result.engine} · {result.elapsed_ms}ms", fg=t["muted"],
            )
            self.cmp_text.configure(state="normal")
            self.cmp_text.delete("1.0", "end")
            self.cmp_text.insert("1.0", text)
            self.cmp_text.configure(fg=t["fg"], state="disabled")
            self.cmp_text.yview_moveto(0)
        except tk.TclError:
            return

        if not self._cmp_active:
            left, _top, right, _bottom = virtual_screen()
            cap = (right - left) - self._px(40)
            self.width = max(self.base_width, min(int(self.base_width * 1.75), cap))
            self._apply_width_dependent()
            self.cmp_div.pack(side="left", fill="y", padx=(self._px(10), self._px(10)))
            self.cmp_box.pack(side="left", fill="both", expand=True)
            self._cmp_active = True

        self._resize((0, 0), keep_position=True)
        self._schedule_hide()

    # ---------------------------------------------------------------- 尺寸

    @staticmethod
    def _packed(widget: tk.Misc) -> bool:
        """控件当前是否由 pack 管理。

        不能拿 winfo_ismapped() 判：浮窗刚被收起（withdraw）时窗口不可见，
        里面的控件即使 pack 着也会返回 False，于是 pack_forget 被跳过，
        下次显示就多出一个空块。
        """
        try:
            return bool(widget.winfo_manager())
        except tk.TclError:
            return False

    def _text_area_width(self) -> int:
        """Text 组件实际可用宽度（像素），与 pack 之后的真实值对齐。"""
        extra = 0
        try:
            if self._packed(self.scrollbar):
                extra = self.scrollbar.winfo_width()
        except Exception:
            extra = 0
        return self.width - self.pad * 2 - self._px(4) - extra

    def _tokens(self, s: str) -> list[str]:
        """切成最小不可分单元：CJK 逐个成词，西文按"连续字母"成词，空格单独。"""
        out: list[str] = []
        buf = ""
        for ch in s:
            if _CJK_CHAR.match(ch):
                if buf:
                    out.append(buf)
                    buf = ""
                out.append(ch)
            elif ch == " ":
                if buf:
                    out.append(buf)
                    buf = ""
                out.append(" ")
            else:
                buf += ch
        if buf:
            out.append(buf)
        return out

    def _estimate_lines(self, text: str, avail: Optional[int] = None) -> int:
        """
        用字体度量自己算换行行数（兜底）。

        为什么不直接问 Text：Tk 的 Text 是惰性布局，只布局当前可视高度
        内的行。窗口高度还没定的时候，一段长文本它永远只报 2 行。
        这是循环依赖，只能自己量字宽。
        """
        if not text:
            return 1

        font = self._measure_font
        # 留 5% 余量：字体度量与实际排版会差一两个字，
        # 差一个字的代价是最后一行被裁掉半行
        width = (avail if avail is not None else self._text_area_width()) * 0.95
        if width <= 10:
            return max(1, text.count("\n") + 1)

        lines = 0
        for para in text.split("\n"):
            lines += 1
            if not para:
                continue
            cur = 0
            for tok in self._tokens(para):
                if tok == " ":
                    cur += font.measure(" ")
                    continue
                w = font.measure(tok)
                if cur + w > width and cur > 0:
                    lines += 1
                    cur = w
                else:
                    cur += w
        return max(1, lines)

    def _measure_layout_lines(self, widget=None, text: str = "") -> int:
        """
        实测真实显示行数：把窗口临时撑到整屏高（alpha=0，用户看不见），
        调 update() 让窗口管理器真正应用尺寸，Text 才有空间把全文铺开。

        必须用 update() 而不是 update_idletasks()：
        后者不处理窗口尺寸变更消息，窗口还是原来那么大，
        Text 依然只布局可视的那几行——这正是之前反复数错的原因。

        开对照时两栏各占一半宽，所以这里不能写死 self.result：
        传哪个 Text 进去，就按它当前的实际宽度数（窗口撑高后列宽才定型）。
        """
        widget = self.result if widget is None else widget
        text = self._result_text if not text else text
        screen_h = virtual_screen()[3] - virtual_screen()[1]

        prev_alpha = None
        try:
            prev_alpha = self.win.wm_attributes("-alpha")
            self.win.wm_attributes("-alpha", 0.0)
        except tk.TclError:
            prev_alpha = None

        try:
            self.win.geometry(f"{self.width}x{max(300, screen_h)}")
            self.win.update()

            n = 0
            try:
                # 用 "end" 而不是 "end-1c"：后者会漏掉最后一行（实测差一行）
                got = widget.count("1.0", "end", "update", "displaylines")
                if isinstance(got, (tuple, list)):
                    n = int(got[0]) if got else 0
                elif got:
                    n = int(got)
            except Exception:
                n = 0

            if n <= 0:
                # 兜底估算要按这一列的实际宽度算，两栏时列宽只有窗口的一半
                col = self._text_area_width()
                if self._cmp_active:
                    col = int((col - self._px(21)) / 2)
                n = self._estimate_lines(text, col)

            # 拉丁文本按词断行，行尾会留下放不下一整个词的空隙，
            # Tk 数出来的行数会比实际渲染少一行，只在多行时补
            if text and n >= 2:
                cjk = len(_CJK_CHAR.findall(text))
                if cjk < len(text) * 0.6:
                    n += 1

            return max(1, n)
        finally:
            if prev_alpha is not None:
                try:
                    self.win.wm_attributes("-alpha", prev_alpha)
                except tk.TclError:
                    pass

    def _fit_text_height(self) -> None:
        self.result.configure(height=self._measure_layout_lines(self.result, self._result_text))
        if self._cmp_active:
            self.cmp_text.configure(height=self._measure_layout_lines(self.cmp_text, self._cmp_text))

    def _resize(self, anchor: tuple[int, int], keep_position: bool = False) -> None:
        """
        定稿尺寸与位置。

        高度直接用 Toplevel 的 winfo_reqheight()——这个值由 Tk 自己
        把边框、内边距、每一行文字全部算进去，比自己拿 body 高度加
        边框常数可靠（手工推算总是差半行）。
        """
        self._fit_text_height()
        self.win.update_idletasks()

        h = self.win.winfo_reqheight()
        clamped = h > self.max_height

        if clamped:
            if not self._packed(self.scrollbar):
                self.scrollbar.pack(side="right", fill="y")
                self.win.update_idletasks()
            h = self.max_height
        else:
            if self._packed(self.scrollbar):
                self.scrollbar.pack_forget()
                self.win.update_idletasks()
                h = self.win.winfo_reqheight()

        left, top, right, bottom = virtual_screen()
        if keep_position:
            x = self.win.winfo_x()
            y = self.win.winfo_y()
            if y + h > bottom - 4:
                y = max(top + 4, bottom - h - 4)
        else:
            x, y = self._place(anchor, h)

        self.win.geometry(f"{self.width}x{h}+{x}+{y}")
        self.win.update_idletasks()
        self.visible = True

    def _place(self, anchor: tuple[int, int], height: int) -> tuple[int, int]:
        ax, ay = anchor
        left, top, right, bottom = virtual_screen()

        x = ax + self.offset_x
        y = ay + self.offset_y

        if x + self.width > right - 4:
            x = ax - self.width - self.offset_x
        if y + height > bottom - 4:
            y = ay - height - self.offset_y

        x = max(left + 4, min(x, right - self.width - 4))
        y = max(top + 4, min(y, bottom - height - 4))
        return x, y

    # ---------------------------------------------------------------- 内容填充

    def _set_lang_pair(self, source_lang: str, target_lang: str) -> None:
        src = source_lang if source_lang and source_lang not in ("auto", "", None) else None
        left = lang_name(src) if src else "自动识别"
        # search 是网页搜索的占位目标语言，没有对应的语言表条目
        right = {"search": "搜索结果"}.get(target_lang)
        if right is None:
            right = lang_name(target_lang)
        self.lang_lbl.configure(text=f"{left}  →  {right}")

    def _show_origin(self, origin_text: str) -> None:
        self._origin_text = origin_text or ""
        if self.show_origin and origin_text:
            if not self._packed(self.origin_box):
                self.origin_box.pack(fill="x", padx=self.pad,
                                     pady=(self._px(8), self._px(9)), after=self.head)
            self.origin.configure(text=self._truncate_origin(origin_text))
        else:
            if self._packed(self.origin_box):
                self.origin_box.pack_forget()
            self.origin.configure(text="")
        self._sync_speak_buttons()

    def _apply_content(
        self, target_lang: str, origin_text: str,
        result: Optional[Result], loading: bool, error: str, source_lang: str,
        notice: str = "",
    ) -> None:
        t = self.t
        self._stop_loading_anim()

        self._target_lang = target_lang
        self._source_lang = source_lang

        # result 里带了源语言时以它为准，调用方忘了传也不会显示成"自动识别"
        if result is not None and result.source_lang not in ("auto", "", None):
            source_lang = result.source_lang
            self._source_lang = source_lang

        self._show_origin(origin_text)
        self._set_lang_pair(source_lang, target_lang)

        if error:
            self._set_state("error")
            self._set_result_text(error, t["error"])
            verb = "搜索" if target_lang == "search" else "翻译"
            self.meta.configure(text=f"{verb}失败")
            # 错误态也保留复制按钮：用户要把报错贴给别人时用得上
            self.copy_btn.pack(side="right")
            # 重试按钮固定出现，别让它跟 handler 注入时机绑在一起
            # （没注入 handler 时 _retry() 自己会当无事发生）
            self.retry_btn.pack(side="right", padx=(0, self._px(6)))
            self._sync_speak_buttons()
            return

        self.retry_btn.pack_forget()

        if notice and result is None:
            self._set_state("notice")
            self._set_result_text(notice, t["muted"])
            self.meta.configure(text="")
            self.copy_btn.pack_forget()
            self._sync_speak_buttons()
            return

        self.copy_btn.pack(side="right")

        if loading:
            self._set_state("loading")
            self._loading = True
            self.copy_btn.pack_forget()
            # 先直接落一次文字：动画的首帧可能还没轮到主循环，不能指望它
            verb = "搜索中" if target_lang == "search" else "翻译中"
            self._set_result_text(verb, t["muted"])
            self.meta.configure(text="")
            self._start_loading_anim()
            self._sync_speak_buttons()
            return

        self._loading = False

        if result is None:
            self._set_state("normal")
            self._set_result_text("", t["fg"])
            self.meta.configure(text="")
            self._sync_speak_buttons()
            return

        if result.skipped:
            self._set_state("skipped")
            self._set_result_text(f"原文已经是{lang_name(target_lang)}，无需翻译。", t["muted"])
        else:
            self._set_state("normal")
            self._set_result_text(result.text)

        ms = result.elapsed_ms
        took = f"{ms}ms" if ms < 1000 else f"{ms / 1000:.1f}s"
        info = f"{result.engine} · {took}"
        if result.source_lang not in ("auto", "", None):
            info += f" · {lang_name(result.source_lang)}"
        # notice 和真实译文同时存在时（比如"来自历史记录"），
        # 说明性文字不能盖掉译文，挂在脚注前面提示一句就够了
        if notice and not result.skipped:
            info = f"{notice} · {info}" if info else notice
        self.meta.configure(text=info)
        self._sync_speak_buttons()

    # ---------------------------------------------------------------- 动效

    def _start_loading_anim(self) -> None:
        self._stop_loading_anim()
        self._anim_i = 0

        def tick() -> None:
            # 只看 _loading：show() 期间 visible 还没置 True，首帧会误判
            if not self._loading or self.win is None:
                return
            self._set_result_text("翻译中" + "·" * (self._anim_i % 4), self.t["muted"])
            self._anim_i += 1
            self._anim_job = self.root.after(260, tick)

        tick()

    def _stop_loading_anim(self) -> None:
        if self._anim_job is not None:
            try:
                self.root.after_cancel(self._anim_job)
            except Exception:
                pass
            self._anim_job = None

    def _cancel_fade(self) -> None:
        if self._fade_job is not None:
            try:
                self.root.after_cancel(self._fade_job)
            except Exception:
                pass
            self._fade_job = None

    def _fade_in(self) -> None:
        self._cancel_fade()
        target = 0.97
        if not self.fade:
            try:
                self.win.wm_attributes("-alpha", target)
            except tk.TclError:
                pass
            return

        steps = 7

        def tick(i: int) -> None:
            self._fade_job = None
            if not self.visible:
                return
            alpha = target if i >= steps else max(0.02, target * (i / steps))
            try:
                self.win.wm_attributes("-alpha", alpha)
            except tk.TclError:
                return
            if i < steps:
                self._fade_job = self.root.after(20, lambda: tick(i + 1))

        tick(1)

    # ---------------------------------------------------------------- 显示

    def show(
        self,
        origin_text: str,
        target_lang: str,
        anchor: tuple[int, int],
        *,
        result: Optional[Result] = None,
        loading: bool = False,
        error: str = "",
        source_lang: str = "auto",
        rid: Optional[int] = None,
        notice: str = "",
    ) -> int:
        """
        显示浮窗，返回本次请求 id。

        传 rid 时沿用它（用于"先弹加载态、后补原文"不打断同一次请求）；
        不传则自增。回填结果时必须带同一个 rid，
        避免"慢的旧请求"盖掉"快的新结果"。
        """
        self._build()
        self._cancel_hide()
        self._cancel_fade()
        # 新的一次翻译：上一次留下的对照栏要收掉，宽度回到底
        self._clear_compare()

        self.request_id = rid if rid is not None else self.request_id + 1
        my_id = self.request_id

        self._apply_content(target_lang, origin_text, result, loading, error, source_lang, notice)

        # 先把窗口"透明地"映射到一个粗略位置。
        #
        # 这一步不能省：Tk 只在窗口被映射后才真正布局，
        # 未映射时 Text 的 winfo_width() 是 1，
        # count("displaylines") 会按"每行 1 个字符"去算，得出几十上百行。
        # 用 alpha=0 而不是把窗口丢到屏幕外，是因为屏幕外的窗口同样不会被布局。
        rough = self._place(anchor, self._px(160))
        try:
            self.win.wm_attributes("-alpha", 0.0)
        except tk.TclError:
            pass
        self.win.geometry(f"{self.width}x{self._px(160)}+{rough[0]}+{rough[1]}")
        self.win.deiconify()
        self.win.update_idletasks()

        self._resize(anchor)
        self._fade_in()
        self._schedule_hide()
        return my_id

    def update_origin(
        self, rid: int, origin_text: str, target_lang: str, source_lang: str = "auto",
    ) -> None:
        """
        只补原文与语言标签，保持当前加载态和窗口位置。

        热键触发时先弹"翻译中…"，取词完成后再把原文填进来——
        这条路径就是填这一下，不能走 show()，否则窗口会重新摆位。
        """
        if rid != self.request_id:
            return
        self._show_origin(origin_text)
        self._set_lang_pair(source_lang, target_lang)
        self._resize((self.win.winfo_x(), self.win.winfo_y()), keep_position=True)
        self._schedule_hide()

    def update_in_place(
        self,
        rid: int,
        target_lang: str,
        origin_text: str,
        result: Optional[Result] = None,
        error: str = "",
        notice: str = "",
    ) -> None:
        """结果回来时原地更新，窗口位置不动，只调整高度。"""
        if rid != self.request_id:
            return

        source = result.source_lang if result else "auto"
        self._apply_content(target_lang, origin_text, result, False, error, source, notice)
        self._resize((self.win.winfo_x(), self.win.winfo_y()), keep_position=True)
        self._schedule_hide()

    def refresh_theme(self, cfg: dict) -> None:
        """
        主题/尺寸变了就重建窗口。

        颜色是在构建时写死的，逐控件改色成本比销毁重建高得多，
        而浮窗本来就是个轻量对象，直接重建最干净。
        """
        self.apply_config(cfg)
        if self._sig == theme_signature(self.t) and self._built:
            return
        self.hide()
        if self.win is not None:
            try:
                self.win.destroy()
            except tk.TclError:
                pass
        self.win = None
        self._built = False
        self._state = "normal"
        # 窗口都重建了，对照栏自然没了；宽度也要回到底，否则下次弹出来是加宽版
        self._cmp_active = False
        self._cmp_text = ""
        self.width = self.base_width

    # ---------------------------------------------------------------- 隐藏

    def _schedule_hide(self) -> None:
        self._cancel_hide()
        # 错误信息要留给用户看清、复制，不能几秒后自己消失
        if self._state == "error":
            return
        # 钉住了就一直留着，直到用户取消钉住或手动关掉
        if self._pinned:
            return
        if self.auto_hide > 0:
            self._hide_job = self.root.after(int(self.auto_hide * 1000), self._hide_tick)

    def _hide_tick(self) -> None:
        self._hide_job = None
        if self._pointer_inside():
            # 鼠标压在窗上就续命，避免"正想读的时候它自己没了"
            self._hide_job = self.root.after(400, self._hide_tick)
            return
        self.hide()

    def _pointer_inside(self) -> bool:
        if not self.visible:
            return False
        try:
            px, py = self.win.winfo_pointerxy()
            return self.is_point_inside(px, py)
        except tk.TclError:
            return False

    def _cancel_hide(self) -> None:
        if self._hide_job is not None:
            try:
                self.root.after_cancel(self._hide_job)
            except Exception:
                pass
            self._hide_job = None

    def hide(self) -> None:
        self._cancel_hide()
        self._cancel_fade()
        self._stop_loading_anim()
        self._loading = False
        if self._built and self.win is not None:
            try:
                self.win.withdraw()
            except tk.TclError:
                pass
        self.visible = False

    # ---------------------------------------------------------------- 查询

    def is_point_inside(self, x: int, y: int) -> bool:
        if not self.visible or not self._built or self.win is None:
            return False
        try:
            x0, y0 = self.win.winfo_rootx(), self.win.winfo_rooty()
            w, h = self.win.winfo_width(), self.win.winfo_height()
        except tk.TclError:
            return False
        return x0 <= x <= x0 + w and y0 <= y <= y0 + h
