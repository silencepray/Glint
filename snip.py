# -*- coding: utf-8 -*-
"""框选截图：画一层全屏遮罩，拖个框，返回框里那块图。

给「截图翻译」用：用户按下热键 → 屏幕冻住 → 拖框 → 交给 ocr.py 识别。
先把整屏截下来再覆盖显示，所以框选期间页面上任何变化（悬停高亮、动画）
都不会跑到结果里，框到哪就是哪。
"""

from __future__ import annotations

import ctypes
import logging
import os
import tkinter as tk
from ctypes import wintypes
from dataclasses import dataclass
from typing import Optional

SHADE = "#000000"
ACCENT = "#4c9aff"
MIN_SIZE = 8          # 物理像素；再小基本是误点，不当成一次有效框选


@dataclass
class SnipResult:
    """框出来的那块图，外加它在屏幕上的位置（物理像素）。

    位置要留着：浮窗得贴着用户框的地方弹，不能跑到屏幕角落去。
    """

    image: object
    x: int
    y: int
    width: int
    height: int

    def center(self) -> tuple[int, int]:
        return (self.x + self.width // 2, self.y + self.height // 2)


def _virtual_screen() -> tuple[int, int, int, int]:
    try:
        from popup import virtual_screen

        return virtual_screen()
    except Exception:
        return (0, 0, 1920, 1080)


def _move_window(win: tk.Toplevel, x: int, y: int, w: int, h: int) -> None:
    """把窗口摆到虚拟桌面的指定位置。

    多显示器时左上角可能是负坐标，而 Tk 的 geometry 只认 ±数字，
    负号会变成"从右边量"，所以这里直接用 SetWindowPos。
    """
    try:
        user32 = ctypes.windll.user32
        user32.GetAncestor.restype = wintypes.HWND
        root_hwnd = user32.GetAncestor(win.winfo_id(), 2)  # GA_ROOT
        SWP_SHOWWINDOW = 0x0040
        HWND_TOPMOST = -1
        user32.SetWindowPos(
            wintypes.HWND(root_hwnd), wintypes.HWND(HWND_TOPMOST),
            int(x), int(y), int(w), int(h), SWP_SHOWWINDOW,
        )
    except Exception:
        logging.warning("SetWindowPos 失败，退回 geometry", exc_info=True)
        win.geometry(f"{w}x{h}+{max(0, x)}+{max(0, y)}")


class _Selector:
    def __init__(self, root: tk.Tk, full):
        from PIL import ImageTk

        self.full = full
        self.origin = _virtual_screen()
        self.result = None
        self.cancelled = False
        self.start: Optional[tuple[int, int]] = None

        x0, y0, x1, y1 = self.origin
        self.w, self.h = x1 - x0, y1 - y0

        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        try:
            self.win.attributes("-alpha", 1.0)
        except tk.TclError:
            pass

        self.canvas = tk.Canvas(
            self.win, width=self.w, height=self.h, highlightthickness=0,
            bd=0, bg=SHADE, cursor="crosshair",
        )
        self.canvas.pack(fill="both", expand=True)

        self.photo = ImageTk.PhotoImage(full)
        self.canvas.create_image(0, 0, anchor="nw", image=self.photo)

        # 四条压暗边：每次拖动就把它们重新摆到选区外侧，
        # 这样选中的那块保持原亮度（比整屏压暗、再想办法"抠亮"简单得多）
        self.shades = [
            self.canvas.create_rectangle(0, 0, 0, 0, fill=SHADE, stipple="gray50", outline=""),
            self.canvas.create_rectangle(0, 0, 0, 0, fill=SHADE, stipple="gray50", outline=""),
            self.canvas.create_rectangle(0, 0, 0, 0, fill=SHADE, stipple="gray50", outline=""),
            self.canvas.create_rectangle(0, 0, 0, 0, fill=SHADE, stipple="gray50", outline=""),
        ]
        self.box = self.canvas.create_rectangle(
            0, 0, 0, 0, outline=ACCENT, width=2, state="hidden",
        )
        self.size_text = self.canvas.create_text(
            0, 0, anchor="nw", fill="#ffffff", state="hidden",
            font=("Microsoft YaHei UI", 10),
        )
        self.hint = self.canvas.create_text(
            self.w // 2, 28, anchor="n", fill="#ffffff",
            font=("Microsoft YaHei UI", 11),
            text="拖动框选要翻译的区域 · Esc 或右键取消",
        )

        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.canvas.bind("<ButtonPress-3>", lambda e: self._cancel())
        for seq in ("<Escape>", "<KeyPress-Escape>"):
            self.win.bind(seq, lambda e: self._cancel())

        self._render(0, 0, self.w, self.h)
        self.win.deiconify()
        self.win.update_idletasks()
        _move_window(self.win, x0, y0, self.w, self.h)
        try:
            self.win.grab_set()
            self.win.focus_force()
        except tk.TclError:
            pass

    # ---------------------------------------------------------------- 绘制

    def _render(self, ax: int, ay: int, bx: int, by: int) -> None:
        left, top = min(ax, bx), min(ay, by)
        right, bottom = max(ax, bx), max(ay, by)
        # 上 / 下 / 左 / 右
        self.canvas.coords(self.shades[0], 0, 0, self.w, top)
        self.canvas.coords(self.shades[1], 0, bottom, self.w, self.h)
        self.canvas.coords(self.shades[2], 0, top, left, bottom)
        self.canvas.coords(self.shades[3], right, top, self.w, bottom)

    def _press(self, ev) -> None:
        self.start = (ev.x, ev.y)
        self.canvas.itemconfigure(self.hint, state="hidden")

    def _drag(self, ev) -> None:
        if self.start is None:
            return
        ax, ay = self.start
        self._render(ax, ay, ev.x, ev.y)
        self.canvas.coords(self.box, ax, ay, ev.x, ev.y)
        self.canvas.itemconfigure(self.box, state="normal")
        w, h = abs(ev.x - ax), abs(ev.y - ay)
        self.canvas.coords(self.size_text, min(ax, ev.x) + 6, max(ay, ev.y) + 6)
        self.canvas.itemconfigure(self.size_text, text=f"{w} × {h}", state="normal")

    def _release(self, ev) -> None:
        if self.start is None:
            return
        ax, ay = self.start
        x0, y0 = min(ax, ev.x), min(ay, ev.y)
        x1, y1 = max(ax, ev.x), max(ay, ev.y)
        if (x1 - x0) < MIN_SIZE or (y1 - y0) < MIN_SIZE:
            self._cancel()
            return
        try:
            crop = self.full.crop((x0, y0, x1, y1))
            self.result = SnipResult(
                image=crop,
                x=self.origin[0] + x0,
                y=self.origin[1] + y0,
                width=x1 - x0,
                height=y1 - y0,
            )
        except Exception:
            logging.exception("裁剪选框失败")
            self.result = None
        self._close()

    def _cancel(self) -> None:
        self.cancelled = True
        self.result = None
        self._close()

    def _close(self) -> None:
        try:
            self.win.grab_release()
        except tk.TclError:
            pass
        try:
            self.win.destroy()
        except tk.TclError:
            pass


def select_region(root: tk.Tk) -> Optional[SnipResult]:
    """冻屏 + 框选，返回框里那块图；用户取消或框太小返回 None。"""
    from PIL import ImageGrab

    x0, y0, x1, y1 = _virtual_screen()
    try:
        full = ImageGrab.grab(bbox=(x0, y0, x1, y1), all_screens=True)
    except Exception:
        logging.exception("截图失败")
        return None

    sel = _Selector(root, full)
    try:
        # 等用户拖完：靠 Tk 的事件循环，不用另起线程
        root.wait_window(sel.win)
    except Exception:
        logging.exception("框选窗口异常")
        return None
    if sel.result is not None and os.environ.get("GLINT_SNIP_SAVE"):
        # 排查"框对了却认不出字"时用：把框里那块原图存下来看
        try:
            sel.result.image.save(os.environ["GLINT_SNIP_SAVE"])
            logging.info("选区已保存：%s %sx%s", os.environ["GLINT_SNIP_SAVE"],
                         sel.result.width, sel.result.height)
        except Exception:
            logging.warning("保存选区失败", exc_info=True)
    return sel.result