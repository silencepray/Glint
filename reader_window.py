# -*- coding: utf-8 -*-
"""整窗翻译的侧栏：左原文、右译文，滚动同步。

为什么不用浮窗：浮窗是"划一句、看一眼"的小卡片，几百字进去就撑到屏幕外；
整窗取字动辄几千字，需要一个能滚、能左右对照、能一直开着比对的窗口。

取舍：
* **滚轮同步**，但允许"解除同步"手动拖——很多人只想对某一段；
* **不做分页**，两栏就是两段纯文本，Tk 的 Text 足够；
* 关掉窗口不销毁（hide），下次打开复用同一个 Toplevel，省掉一次建窗的卡顿。
"""

from __future__ import annotations

import tkinter as tk
from typing import Callable, Optional

import langs
from popup import dpi_scale
from theme import palette, resolve_theme
from version import APP_TITLE

FONT = "Microsoft YaHei UI"
MAX_TITLE = 40


def _one_line(text: str, limit: int = MAX_TITLE) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _strip_own_prefix(title: str) -> str:
    """源窗口标题如果本身是我们自己的（"Glint · 划词翻译 — 整窗翻译 · …"），一层层剥掉。

    正常情况下上层已经把自家窗口过滤掉了；这里只是兜底，免得标题越套越长。
    """
    s = " ".join(str(title or "").split())
    prefixes = (APP_TITLE, "整窗翻译")
    changed = True
    while changed:
        changed = False
        for p in prefixes:
            if s.startswith(p):
                s = s[len(p):].lstrip(" —-·:：")
                changed = True
    return s


class ReaderWindow:
    """整窗翻译结果侧栏（单实例）。"""

    def __init__(
        self,
        root: tk.Tk,
        cfg: dict,
        *,
        on_refresh: Optional[Callable[[], None]] = None,
        on_closed: Optional[Callable[[], None]] = None,
    ):
        self.root = root
        self.on_refresh = on_refresh
        self.on_closed = on_closed
        self.scale = dpi_scale()

        p = cfg.get("popup", {}) or {}
        self.font_family = p.get("font", FONT)
        self.base = int(p.get("result_font_size", 11))
        self.t = palette(resolve_theme(p.get("theme", "auto")), p.get("accent"))

        self.win: Optional[tk.Toplevel] = None
        self.origin_box: Optional[tk.Text] = None
        self.result_box: Optional[tk.Text] = None
        self._syncing = False
        self._sync_var: Optional[tk.BooleanVar] = None
        self._meta: Optional[tk.Label] = None
        self._notice: Optional[tk.Label] = None
        self._shown = False

    # ---------------- 尺寸与小工具 ----------------

    def _px(self, n: int) -> int:
        return max(1, int(round(n * self.scale)))

    def _font(self, size: int, bold: bool = False) -> tuple:
        px = self._px(size)
        return (self.font_family, -px, "bold") if bold else (self.font_family, -px)

    # ---------------- 建窗 ----------------

    def _build(self) -> None:
        t = self.t
        self.win = tk.Toplevel(self.root)
        self.win.title(f"{APP_TITLE} — 整窗翻译")
        self.win.configure(bg=t["bg"])
        self.win.protocol("WM_DELETE_WINDOW", self.hide)

        w, h = self._px(1000), self._px(640)
        sw = self.win.winfo_screenwidth()
        sh = self.win.winfo_screenheight()
        x = max(self._px(12), sw - w - self._px(28))
        y = max(self._px(12), (sh - h) // 2 - self._px(40))
        self.win.geometry(f"{w}x{h}+{x}+{y}")
        self.win.minsize(self._px(560), self._px(320))

        # ---- 抬头 ----
        head = tk.Frame(self.win, bg=t["bg"])
        head.pack(fill="x", padx=self._px(14), pady=(self._px(12), self._px(6)))

        self._title = tk.Label(
            head,
            text="整窗翻译",
            bg=t["bg"],
            fg=t["fg"],
            font=self._font(self.base + 3, bold=True),
            anchor="w",
        )
        self._title.pack(side="left")

        self._meta = tk.Label(
            head,
            text="",
            bg=t["bg"],
            fg=t.get("muted", t["fg"]),
            font=self._font(self.base - 3),
            anchor="w",
        )
        self._meta.pack(side="right")

        self._notice = tk.Label(
            self.win,
            text="",
            bg=t["bg"],
            fg=t.get("error", t.get("accent", t["fg"])),
            font=self._font(self.base - 2),
            anchor="w",
            justify="left",
            wraplength=w - self._px(40),
        )

        # ---- 主体：左原文 / 右译文 ----
        body = tk.Frame(self.win, bg=t["bg"])
        self._body = body
        body.pack(fill="both", expand=True, padx=self._px(14), pady=(0, self._px(4)))
        body.columnconfigure(0, weight=1, uniform="col")
        body.columnconfigure(1, weight=1, uniform="col")
        body.rowconfigure(1, weight=1)

        def head_label(parent, text, col):
            tk.Label(
                parent,
                text=text,
                bg=t["bg"],
                fg=t.get("muted", t["fg"]),
                font=self._font(self.base - 3, bold=True),
                anchor="w",
            ).grid(row=0, column=col, sticky="w", pady=(0, self._px(4)))

        head_label(body, "原文", 0)
        head_label(body, "译文", 1)

        self.origin_box = self._make_box(body, t)
        self.origin_box.grid(row=1, column=0, sticky="nsew", padx=(0, self._px(6)))
        self.result_box = self._make_box(body, t)
        self.result_box.grid(row=1, column=1, sticky="nsew", padx=(self._px(6), 0))

        # 两栏共用一个滚动条：分开两个反而对不齐
        bar = tk.Scrollbar(self.win, orient="vertical", command=self._scroll_both)
        bar.pack(side="right", fill="y")
        for box in (self.origin_box, self.result_box):
            box.configure(yscrollcommand=lambda a, b, s=bar: s.set(a, b))
            box.bind("<MouseWheel>", self._on_wheel_all, add="+")

        self._sync_var = tk.BooleanVar(value=True)

        # ---- 底栏 ----
        foot = tk.Frame(self.win, bg=t["bg"])
        foot.pack(fill="x", padx=self._px(14), pady=(self._px(6), self._px(12)))

        def button(text, cmd, primary=False):
            return tk.Label(
                foot,
                text=text,
                bg=t.get("accent", "#2f6feb") if primary else t.get("bg_hover", t["bg"]),
                fg=(t.get("on_accent") or "#ffffff") if primary else t["fg"],
                font=self._font(self.base - 2, bold=primary),
                padx=self._px(12),
                pady=self._px(5),
                cursor="hand2",
            ).pack(side="left", padx=(0, self._px(8)))

        button("复制译文", self.copy_result, primary=True)
        button("重新取字", self.refresh)
        button("关闭", self.hide)

        tk.Checkbutton(
            foot,
            text="滚动同步",
            variable=self._sync_var,
            bg=t["bg"],
            fg=t.get("muted", t["fg"]),
            activebackground=t["bg"],
            activeforeground=t["fg"],
            selectcolor=t["bg"],
            font=self._font(self.base - 3),
            bd=0,
            highlightthickness=0,
        ).pack(side="right")

        self.win.bind("<Escape>", lambda e: self.hide())
        self.win.bind("<Control-c>", lambda e: None)  # 让 Text 自己处理复制

    def _make_box(self, parent, t) -> tk.Text:
        box = tk.Text(
            parent,
            wrap="word",
            bg=t.get("bg_soft", t["bg"]),
            fg=t["fg"],
            insertbackground=t["fg"],
            relief="flat",
            bd=0,
            padx=self._px(10),
            pady=self._px(8),
            font=self._font(self.base),
            spacing1=self._px(2),
            spacing3=self._px(3),
            cursor="arrow",
        )
        return box

    # ---------------- 滚动 ----------------

    def _scroll_both(self, *args):
        if not (self.origin_box and self.result_box):
            return
        for box in (self.origin_box, self.result_box):
            box.yview(*args)

    def _on_wheel_all(self, event):
        # 滚一个就滚两个：默认 Text 只滚自己，对照会错位
        if self._sync_var is not None and self._sync_var.get():
            self._scroll_both("scroll", -1 if event.delta > 0 else 1, "units")
            return "break"
        return None

    # ---------------- 内容 ----------------

    @staticmethod
    def _fill(box: tk.Text, text: str) -> None:
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", text or "")
        box.configure(state="disabled")
        box.yview_moveto(0)

    def show(
        self,
        *,
        title: str = "",
        origin: str = "",
        translated: str = "",
        target_lang: str = "",
        source_lang: str = "auto",
        engine: str = "",
        notice: str = "",
        loading: bool = False,
    ) -> None:
        if self.win is None or not self.win.winfo_exists():
            self._build()
        assert self.win is not None and self.origin_box and self.result_box

        name = _one_line(_strip_own_prefix(title)) or "整窗翻译"
        self._title.configure(text=name)
        self.win.title(f"{APP_TITLE} — 整窗翻译 · {name}")

        bits: list[str] = []
        if source_lang and source_lang != "auto":
            bits.append(langs.lang_name(source_lang))
        if target_lang:
            bits.append(f"→ {langs.lang_name(target_lang)}")
        if engine:
            bits.append(engine)
        bits.append(f"{len(origin)} 字")
        if self._meta is not None:
            self._meta.configure(text="  ".join(bits))

        self._fill(self.origin_box, origin)
        if loading:
            self._fill(self.result_box, "正在翻译…")
        else:
            self._fill(self.result_box, translated)

        if notice:
            self._notice.configure(text=notice)
            self._notice.pack(fill="x", padx=self._px(14), pady=(0, self._px(4)), before=self._body)
        elif self._notice is not None and self._notice.winfo_manager():
            self._notice.pack_forget()

        self.win.deiconify()
        self.win.lift()
        try:
            self.win.focus_force()
        except Exception:
            pass
        self._shown = True

    def update_result(self, translated: str, *, engine: str = "", notice: str = "") -> None:
        if not (self.win and self.win.winfo_exists() and self.result_box):
            return
        self._fill(self.result_box, translated)
        if notice:
            self._notice.configure(text=notice)
            self._notice.pack(fill="x", padx=self._px(14), pady=(0, self._px(4)), before=self._body)
        elif self._notice is not None and self._notice.winfo_manager():
            self._notice.pack_forget()

    def copy_result(self) -> None:
        if not (self.win and self.win.winfo_exists() and self.result_box):
            return
        text = self.result_box.get("1.0", "end-1c")
        try:
            self.win.clipboard_clear()
            self.win.clipboard_append(text)
            self._flash("已复制译文")
        except Exception:
            pass

    def _flash(self, message: str) -> None:
        if self._notice is None or self.win is None:
            return
        self._notice.configure(text=message)
        if not self._notice.winfo_manager():
            self._notice.pack(fill="x", padx=self._px(14), pady=(0, self._px(4)), before=self._body)
        self.win.after(1600, lambda: self._notice.pack_forget() if self._notice and self._notice.winfo_manager() else None)

    def refresh(self) -> None:
        if self.on_refresh:
            self.on_refresh()

    def hide(self) -> None:
        if self.win is not None and self.win.winfo_exists():
            self.win.withdraw()
        self._shown = False
        if self.on_closed:
            self.on_closed()

    def destroy(self) -> None:
        if self.win is not None and self.win.winfo_exists():
            self.win.destroy()
        self.win = None

    @property
    def visible(self) -> bool:
        return bool(self.win is not None and self.win.winfo_exists() and self.win.winfo_ismapped())