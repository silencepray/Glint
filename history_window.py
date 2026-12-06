# -*- coding: utf-8 -*-
"""翻译历史窗口。

一个列表 + 一个搜索框 + 一个收藏按钮，刻意不做分页、不做详情面板：
历史是"翻一眼、找回来"的用途，双击把当时那个浮窗重新弹出来就够了。

取舍：
* **用 Listbox 而不是 Treeview。** Treeview 要配 ttk 样式，跟浮窗的配色对不齐；
  这里每行只是一段文本，Listbox 更快也更省事。
* **收藏存在独立文件里，窗口这边只记一个 key 集合。** 列表滚动时不用反复读盘。
* **双击即重开浮窗。** 重开走的是 popup.show(..., result=...)，
  和正常翻译的结果渲染是同一条路径，所以外观、复制、收起行为全部一致。
"""

from __future__ import annotations

import os
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Optional

from langs import lang_name
from popup import dpi_scale
from theme import palette, resolve_theme
import history as hist
from version import APP_TITLE

FONT = "Microsoft YaHei UI"


def _one_line(text: str, limit: int = 60) -> str:
    """列表里一行放不下换行，压成一行再截断。"""
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _lang_pair(entry: dict) -> str:
    tgt = entry.get("tgt_lang") or ""
    if entry.get("kind") == "search":
        return "搜索"
    src = entry.get("src_lang") or "auto"
    src_name = "自动" if src == "auto" else lang_name(src)
    return f"{src_name}→{lang_name(tgt)}"


class HistoryWindow:
    def __init__(
        self,
        root: tk.Tk,
        cfg: dict,
        *,
        on_replay: Optional[Callable[[dict], None]] = None,
        on_closed: Optional[Callable[[], None]] = None,
    ):
        self.root = root
        self.on_replay = on_replay
        self.on_closed = on_closed
        self.scale = dpi_scale()

        p = cfg.get("popup", {}) or {}
        self.t = palette(resolve_theme(p.get("theme", "auto")), p.get("accent"))

        self.entries: list[dict] = hist.load()
        self.fav_keys: set[str] = hist.favorite_keys()
        self.shown: list[dict] = []

        self.win = tk.Toplevel(root)
        self.win.title(f"{APP_TITLE} — 翻译历史")
        self.win.configure(bg=self.t["bg"])
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        try:
            self.win.wm_attributes("-topmost", True)
        except tk.TclError:
            pass

        self._build()
        self._render()
        self._center()
        self._bind_keys()

    # ---------------------------------------------------------------- 界面

    def _px(self, v: float) -> int:
        return max(1, int(round(float(v) * self.scale)))

    def _font(self, size: int = 10, bold: bool = False) -> tuple:
        px = self._px(size + 1)
        return (FONT, -px, "bold") if bold else (FONT, -px)

    def _build(self) -> None:
        t = self.t
        pad = self._px(14)

        bar = tk.Frame(self.win, bg=t["bg"])
        bar.pack(fill="x", padx=pad, pady=(pad, self._px(8)))

        self.var_kw = tk.StringVar(value="")
        tk.Label(
            bar, text="搜索", font=self._font(9), bg=t["bg"], fg=t["muted"],
        ).pack(side="left", padx=(0, self._px(8)))
        self.entry_kw = tk.Entry(
            bar,
            textvariable=self.var_kw,
            font=self._font(10),
            bg=t["bg_soft"],
            fg=t["fg"],
            insertbackground=t["fg"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=t["border"],
            highlightcolor=t["accent"],
        )
        self.entry_kw.pack(side="left", fill="x", expand=True, ipady=self._px(5))
        self.var_kw.trace_add("write", lambda *_: self._render())

        self.var_fav = tk.BooleanVar(value=False)
        self.var_fav.trace_add("write", lambda *_: self._render())
        tk.Checkbutton(
            bar,
            text="只看收藏",
            variable=self.var_fav,
            font=self._font(9),
            bg=t["bg"],
            fg=t["fg"],
            activebackground=t["bg"],
            activeforeground=t["fg"],
            selectcolor=t["bg_soft"],
            relief="flat",
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        ).pack(side="left", padx=(self._px(10), self._px(2)))

        body = tk.Frame(self.win, bg=t["bg"])
        body.pack(fill="both", expand=True, padx=pad)

        self.list = tk.Listbox(
            body,
            font=self._font(10),
            bg=t["bg_soft"],
            fg=t["fg"],
            selectbackground=t["accent"],
            selectforeground=t["accent_fg"],
            activestyle="none",
            relief="flat",
            highlightthickness=1,
            highlightbackground=t["border"],
            highlightcolor=t["border"],
            bd=0,
            exportselection=False,
        )
        self.list.pack(side="left", fill="both", expand=True)
        self.list.bind("<Double-Button-1>", lambda e: self._replay())
        self.list.bind("<Return>", lambda e: self._replay())
        self.list.bind("<space>", lambda e: (self._toggle_fav(), "break")[1])

        sb = ttk.Scrollbar(body, orient="vertical", command=self.list.yview)
        sb.pack(side="right", fill="y")
        self.list.configure(yscrollcommand=sb.set)

        foot = tk.Frame(self.win, bg=t["bg"])
        foot.pack(fill="x", padx=pad, pady=(self._px(8), pad))

        # 状态行单独一行：之前和按钮挤在同一行，路径一长就把「重新显示」压到「导出…」上
        self.hint = tk.Label(
            foot, text="", font=self._font(8), bg=t["bg"], fg=t["muted"], anchor="w",
        )
        self.hint.pack(fill="x")

        btns = tk.Frame(foot, bg=t["bg"])
        btns.pack(fill="x", pady=(self._px(6), 0))

        self.btn_fav = self._button(btns, "收藏", self._toggle_fav, primary=False)
        self.btn_fav.pack(side="left", padx=(0, self._px(8)))
        self.btn_export = self._button(btns, "导出…", self._export_menu, primary=False)
        self.btn_export.pack(side="left")
        self._button(btns, "关闭", self.close, primary=False).pack(side="right")
        self._button(btns, "重新显示", self._replay, primary=True).pack(
            side="right", padx=(0, self._px(8))
        )

    def _button(self, parent, text, command, *, primary: bool):
        """和设置窗口底部同一套按钮：原生 Button + 平边 + 主题色。"""
        t = self.t
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=t["accent"] if primary else t["bg_soft"],
            fg=t["accent_fg"] if primary else t["fg"],
            activebackground=t["accent_hover"] if primary else t["bg_hover"],
            activeforeground=t["accent_fg"] if primary else t["fg"],
            font=self._font(9, bold=primary),
            relief="flat",
            bd=0,
            padx=self._px(14),
            pady=self._px(5),
            cursor="hand2",
            highlightthickness=0 if primary else 1,
            highlightbackground=t["border"],
        )

    def _center(self) -> None:
        w, h = self._px(560), self._px(460)
        self.win.geometry(f"{w}x{h}")
        self.win.update_idletasks()
        sw = self.win.winfo_screenwidth()
        sh = self.win.winfo_screenheight()
        x = int((sw - w) / 2)
        y = int((sh - h) / 3)
        self.win.geometry(f"{w}x{h}+{x}+{y}")
        self.win.minsize(self._px(420), self._px(300))

    def _bind_keys(self) -> None:
        self.win.bind("<Escape>", lambda e: self.close())
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.entry_kw.focus_set()

    # ---------------------------------------------------------------- 列表

    def _render(self) -> None:
        kw = self.var_kw.get()
        only_fav = bool(self.var_fav.get())
        shown = [
            e for e in self.entries
            if hist.match(e, kw)
            and (not only_fav or hist.entry_key(e) in self.fav_keys)
        ]
        self.shown = shown

        sel = self.list.curselection()
        keep = sel[0] if sel else None

        self.list.delete(0, "end")
        for e in shown:
            star = "★" if hist.entry_key(e) in self.fav_keys else "☆"
            line = (
                f"{star}  {hist.format_time(e.get('ts', 0))}   "
                f"{_lang_pair(e)}   {_one_line(e.get('src', ''), 42)}"
            )
            self.list.insert("end", line)

        if keep is not None and shown:
            self.list.selection_set(min(keep, len(shown) - 1))

        if not shown:
            if self.entries:
                self.hint.configure(text="没有符合条件的记录")
            else:
                self.hint.configure(text="还没有记录，用热键翻译一次就会出现")
        else:
            self.hint.configure(
                text=f"共 {len(shown)} 条 · 收藏 {len(self.fav_keys)} 条"
            )
        self._sync_fav_button()

    def _selected(self) -> Optional[dict]:
        sel = self.list.curselection()
        if not sel or sel[0] >= len(self.shown):
            return None
        return self.shown[sel[0]]

    def _sync_fav_button(self) -> None:
        e = self._selected()
        if e is None:
            self.btn_fav.configure(text="收藏", fg=self.t["muted"])
            return
        fav = hist.entry_key(e) in self.fav_keys
        self.btn_fav.configure(
            text="取消收藏" if fav else "收藏",
            fg=self.t["accent"] if fav else self.t["fg_soft"],
        )

    # ---------------------------------------------------------------- 动作

    def _replay(self) -> None:
        e = self._selected()
        if e is None or self.on_replay is None:
            return
        self.on_replay(e)

    def _toggle_fav(self) -> None:
        e = self._selected()
        if e is None:
            return
        key = hist.entry_key(e)
        now_fav = hist.toggle_favorite(e)
        if now_fav:
            self.fav_keys.add(key)
        else:
            self.fav_keys.discard(key)
        self._render()

    # ---------------------------------------------------------------- 导出

    def _export_menu(self) -> None:
        """导出格式就用这两个：带得走的纯文本，和能直接导进 Anki/Excel 的表。"""
        menu = tk.Menu(self.win, tearoff=0)
        menu.add_command(label="文本  .txt", command=lambda: self._export("txt"))
        menu.add_command(label="表格  .csv（制表符，Anki 可导入）",
                         command=lambda: self._export("csv"))
        try:
            x = self.btn_export.winfo_rootx()
            y = self.btn_export.winfo_rooty() + self.btn_export.winfo_height()
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _export(self, kind: str) -> None:
        entries = list(self.shown)
        if not entries:
            messagebox.showinfo("导出", "当前列表是空的，先翻几句再来。", parent=self.win)
            return

        only_fav = bool(self.var_fav.get())
        stem = f"Glint {'生词本' if only_fav else '历史'} {time.strftime('%Y-%m-%d')}"
        ext = ".txt" if kind == "txt" else ".csv"
        path = filedialog.asksaveasfilename(
            parent=self.win,
            title="导出生词本" if only_fav else "导出翻译历史",
            defaultextension=ext,
            initialfile=stem + ext,
            filetypes=[("文本文件", "*.txt")] if kind == "txt"
            else [("CSV 表格", "*.csv")],
        )
        if not path:
            return

        if kind == "txt":
            content = hist.export_txt(
                entries, title="Glint 生词本" if only_fav else "Glint 翻译历史",
            )
        else:
            content = hist.export_tsv(entries)

        try:
            # utf-8-sig：不加 BOM 的话 Excel 双击打开 csv 会是乱码
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                f.write(content)
        except OSError as e:
            messagebox.showerror("导出失败", str(e), parent=self.win)
            return
        self.hint.configure(text=f"已导出 {len(entries)} 条 → {os.path.basename(path)}")

    def close(self) -> None:
        try:
            self.win.grab_release()
        except tk.TclError:
            pass
        try:
            self.win.destroy()
        except tk.TclError:
            pass
        if self.on_closed is not None:
            self.on_closed()