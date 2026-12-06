# -*- coding: utf-8 -*-
"""
设置窗口
========
把 config.json 里那些需要手改的项，变成能点能填的界面。

设计取舍：
* **三个选项卡，而不是一页长表单。**
  一页堆到底会把窗口撑到 900 逻辑像素高，屏幕放不下、底部按钮被裁。
  分页后窗口固定 560x400，任何屏幕上都能完整显示。
* **不用 ttk 的默认皮肤。** clam 配自定义色，控件仍然土。
  这里全部用 tk 原生控件 + 显式配色，视觉才能和浮窗统一。
* **浅色/深色都跟随浮窗主题。** 打开设置时看到的颜色，
  就是浮窗会用的颜色。
* **非模态。** 不 grab_set，改完可以立刻在别的窗口划词验证。
* **保存即热重载。** 写回 config.json 后直接通知主程序重建引擎。

窗口打开期间，主程序会暂停"划词自动触发"——
否则在这里拖滚动条都会被当成划词。
"""

from __future__ import annotations

import copy
import json
import threading
import tkinter as tk
from tkinter import ttk
from typing import Callable, Optional

from langs import LANGUAGES, POPULAR, lang_label, lang_name
from popup import dpi_scale
from theme import palette, resolve_theme
import ocr
import startup
import translator
from version import APP_TITLE

FONT = "Microsoft YaHei UI"

# 强调色预设：几个足够分辨的品牌色
ACCENTS = ["#2f6feb", "#0f9d76", "#e0552f", "#8b5cf6", "#0b8fbf", "#d946a0"]

# 搜索时在查询词前面拼什么：普通搜索 = 不拼
SEARCH_TARGETS = {
    "Python": "python",
    "Java": "java",
    "C语言": "c语言",
    "C++": "c++",
    "普通搜索": "",
}

# 对照引擎选项：关闭 = 空串（不额外请求）
COMPARE_TARGETS = {
    "关闭": "",
    "MyMemory": "mymemory",
    "百度翻译": "baidu",
    "DeepL": "deepl",
    "有道智云": "youdao",
    "彩云小译": "caiyun",
    "大模型": "openai",
}

# 主引擎的可选项（顺序即界面顺序）
ENGINE_OPTIONS = (
    ("mymemory", "MyMemory（免费）"),
    ("baidu", "百度翻译（需密钥）"),
    ("deepl", "DeepL"),
    ("youdao", "有道智云"),
    ("caiyun", "彩云小译"),
    ("openai", "大模型（OpenAI 兼容）"),
)

# 引擎名 → 中文名，提示语里用
ENGINE_LABELS = dict(ENGINE_OPTIONS)

TABS = (
    ("general", "常规"),
    ("keys", "快捷键"),
    ("engine", "翻译引擎"),
    ("look", "外观"),
    ("speech", "朗读"),
)

# 快捷键页的行：(配置键, 显示名, 提示)
# 前三个是默认就有的语言键；其余语言行由用户在页面上「添加语言」追加
BASE_LANG_ROWS = (
    ("zh-CN", "译成简体中文", ""),
    ("en", "译成英语", ""),
    ("ja", "译成日语", ""),
)

ACTION_ROWS = (
    ("search", "搜索选中的词", "选中后抓搜索结果，不弹浏览器"),
    ("ocr", "截图翻译", "框选屏幕区域，用系统 OCR 认字后翻译"),
    ("window", "整窗翻译", "读当前窗口的全部文字，侧栏左右对照"),
    ("settings", "打开设置", ""),
    ("reload", "重载配置", "改完 config.json 想立即生效时用"),
    ("quit", "退出程序", ""),
)

HOTKEY_ROWS = BASE_LANG_ROWS + ACTION_ROWS

HOTKEY_LABELS = {key: label for key, label, _ in HOTKEY_ROWS}


def is_lang_key(key: str) -> bool:
    """这个热键键名是不是"翻译成某语言"。settings/search/quit 这些不是。"""
    return key in LANGUAGES


def lang_rows(spec: dict) -> list[tuple[str, str, str]]:
    """按当前配置算出快捷键页要显示哪些语言行。

    默认三种语言固定在最前，用户额外加的按 LANGUAGES 里的顺序排，
    这样同一个配置每次打开都是同一个顺序，不会"上次加的行跑上面去"。
    """
    base = {k for k, _, _ in BASE_LANG_ROWS}
    extra = [k for k in (spec or {}) if not k.startswith("_") and is_lang_key(k) and k not in base]
    order = list(LANGUAGES)
    extra.sort(key=lambda k: order.index(k) if k in order else 999)
    return list(BASE_LANG_ROWS) + [(k, f"译成{lang_name(k)}", "") for k in extra]


def build_hotkey_rows(spec: dict) -> list[tuple[str, str, str]]:
    """整页的行：语言行在上，动作行在下。"""
    return lang_rows(spec) + list(ACTION_ROWS)


class SettingsWindow:
    def __init__(
        self,
        root: tk.Tk,
        cfg: dict,
        cfg_path: str,
        *,
        on_saved: Optional[Callable[[dict], None]] = None,
        on_closed: Optional[Callable[[], None]] = None,
        on_record_state: Optional[Callable[[bool], None]] = None,
    ):
        self.root = root
        self.cfg = copy.deepcopy(cfg)
        self.cfg_path = cfg_path
        self.on_saved = on_saved
        self.on_closed = on_closed
        # 录制热键时通知主程序把全局热键停掉，否则按下的组合会顺带触发旧动作
        self.on_record_state = on_record_state
        self.scale = dpi_scale()
        self._active_tab = "general"
        self._recording: Optional[str] = None
        self._rec_mods: set[str] = set()
        self._rec_backup = ""

        p = self.cfg.get("popup", {}) or {}
        self.theme_name = resolve_theme(p.get("theme", "auto"))
        self.t = palette(self.theme_name, p.get("accent"))

        self.win = tk.Toplevel(root)
        self.win.title(f"{APP_TITLE} — 设置")
        self.win.configure(bg=self.t["bg"])
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        try:
            self.win.wm_attributes("-topmost", True)
        except tk.TclError:
            pass

        self._build_all()
        self._center()

    # ---------------------------------------------------------------- 工具

    def _px(self, v: float) -> int:
        return max(1, int(round(float(v) * self.scale)))

    def _font(self, size: int = 10, bold: bool = False) -> tuple:
        px = self._px(size + 1)
        return (FONT, -px, "bold") if bold else (FONT, -px)

    def _card(self, parent: tk.Widget, title: str) -> tk.Frame:
        """带标题的分组卡片。"""
        t = self.t
        outer = tk.Frame(parent, bg=t["bg"])
        outer.pack(fill="x", pady=(0, self._px(8)))

        tk.Label(
            outer, text=title, bg=t["bg"], fg=t["muted"],
            font=self._font(9, bold=True), anchor="w",
        ).pack(fill="x", pady=(0, self._px(4)))

        card = tk.Frame(
            outer, bg=t["bg_soft"],
            highlightthickness=1, highlightbackground=t["border"],
        )
        card.pack(fill="x")
        inner = tk.Frame(card, bg=t["bg_soft"])
        inner.pack(fill="x", padx=self._px(14), pady=self._px(10))
        return inner

    def _row(self, parent: tk.Widget, label: str, hint: str = "") -> tk.Frame:
        """一行设置项：左侧标题（可带说明），右侧控件容器。"""
        t = self.t
        row = tk.Frame(parent, bg=t["bg_soft"])
        row.pack(fill="x", pady=self._px(2))

        box = tk.Frame(row, bg=t["bg_soft"])
        box.pack(side="left", fill="x", expand=True)
        tk.Label(
            box, text=label, bg=t["bg_soft"], fg=t["fg"],
            font=self._font(9), anchor="w",
        ).pack(anchor="w")
        if hint:
            tk.Label(
                box, text=hint, bg=t["bg_soft"], fg=t["muted"],
                font=self._font(8), anchor="w", justify="left",
                wraplength=self._px(300),
            ).pack(anchor="w")

        right = tk.Frame(row, bg=t["bg_soft"])
        right.pack(side="right")
        return right

    def _entry(self, parent: tk.Widget, var: tk.StringVar, width: int = 20, show: str = "") -> tk.Entry:
        t = self.t
        e = tk.Entry(
            parent, textvariable=var, width=width, font=self._font(9),
            bg=t["bg"], fg=t["fg"], insertbackground=t["fg"],
            relief="flat", highlightthickness=1,
            highlightbackground=t["border"], highlightcolor=t["accent"],
        )
        if show:
            e.configure(show=show)
        return e

    def _radio(self, parent: tk.Widget, text: str, var: tk.StringVar, value: str) -> tk.Radiobutton:
        t = self.t
        return tk.Radiobutton(
            parent, text=text, variable=var, value=value,
            bg=t["bg_soft"], fg=t["fg"], font=self._font(9),
            activebackground=t["bg_soft"], activeforeground=t["fg"],
            selectcolor=t["bg"], highlightthickness=0, bd=0,
            anchor="w", cursor="hand2",
        )

    def _check(self, parent: tk.Widget, text: str, var: tk.BooleanVar) -> tk.Checkbutton:
        t = self.t
        return tk.Checkbutton(
            parent, text=text, variable=var,
            bg=t["bg_soft"], fg=t["fg"], font=self._font(9),
            activebackground=t["bg_soft"], activeforeground=t["fg"],
            selectcolor=t["bg"], highlightthickness=0, bd=0,
            anchor="w", cursor="hand2",
        )

    def _spin(self, parent: tk.Widget, var: tk.IntVar, lo: int, hi: int, width: int = 5) -> tk.Spinbox:
        t = self.t
        return tk.Spinbox(
            parent, from_=lo, to=hi, textvariable=var, width=width,
            font=self._font(9), bg=t["bg"], fg=t["fg"],
            buttonbackground=t["bg_soft"], relief="flat",
            highlightthickness=1, highlightbackground=t["border"],
            insertbackground=t["fg"],
        )

    def _style_combobox(self) -> None:
        """ttk 的 Combobox 只能靠样式改色，clam 主题下可控性最好。"""
        t = self.t
        style = ttk.Style(self.win)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "TCombobox",
            fieldbackground=t["bg"], background=t["bg_soft"],
            foreground=t["fg"], arrowcolor=t["muted"],
            bordercolor=t["border"], lightcolor=t["border"], darkcolor=t["border"],
            padding=self._px(3),
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", t["bg"])],
            foreground=[("readonly", t["fg"])],
            selectbackground=[("readonly", t["bg"])],
            selectforeground=[("readonly", t["fg"])],
        )
        self.win.option_add("*TCombobox*Listbox.background", t["bg"])
        self.win.option_add("*TCombobox*Listbox.foreground", t["fg"])
        self.win.option_add("*TCombobox*Listbox.selectBackground", t["accent_soft"])
        self.win.option_add("*TCombobox*Listbox.selectForeground", t["fg"])
        self.win.option_add("*TCombobox*Listbox.font", self._font(10))

    # ---------------------------------------------------------------- 构建

    def _build_all(self) -> None:
        t = self.t
        self._style_combobox()

        self.body = tk.Frame(self.win, bg=t["bg"])
        self.body.pack(fill="both", expand=True, padx=self._px(18), pady=self._px(12))

        # 标题
        head = tk.Frame(self.body, bg=t["bg"])
        head.pack(fill="x", pady=(0, self._px(8)))
        tk.Label(
            head, text=APP_TITLE, bg=t["bg"], fg=t["fg"],
            font=self._font(13, bold=True), anchor="w",
        ).pack(side="left")
        tk.Label(
            head, text="选中文字即译", bg=t["bg"], fg=t["muted"],
            font=self._font(8), anchor="w",
        ).pack(side="left", padx=(self._px(8), 0), pady=(self._px(3), 0))

        # 选项卡
        tab_bar = tk.Frame(self.body, bg=t["bg"])
        tab_bar.pack(fill="x", pady=(0, self._px(8)))
        self._tab_labels: dict[str, tk.Label] = {}
        self._tab_lines: dict[str, tk.Frame] = {}

        for key, text in TABS:
            holder = tk.Frame(tab_bar, bg=t["bg"])
            holder.pack(side="left", padx=(0, self._px(16)))
            lbl = tk.Label(
                holder, text=text, bg=t["bg"], fg=t["muted"],
                font=self._font(10, bold=True), cursor="hand2",
                pady=self._px(3),
            )
            lbl.pack()
            line = tk.Frame(holder, bg=t["bg"], height=self._px(2))
            line.pack(fill="x")
            lbl.bind("<Button-1>", lambda e, k=key: self._switch_tab(k))
            line.bind("<Button-1>", lambda e, k=key: self._switch_tab(k))
            self._tab_labels[key] = lbl
            self._tab_lines[key] = line

        # 页面容器：固定高度，切换时不跳
        self.page_host = tk.Frame(self.body, bg=t["bg"], height=self._px(306))
        self.page_host.pack(fill="both", expand=True)
        self.page_host.pack_propagate(False)

        self.pages: dict[str, tk.Frame] = {}
        for key, _ in TABS:
            page = tk.Frame(self.page_host, bg=t["bg"])
            self.pages[key] = page

        self._build_general(self.pages["general"])
        self._build_hotkeys(self.pages["keys"])
        self._build_engine(self.pages["engine"])
        self._build_appearance(self.pages["look"])
        self._build_speech(self.pages["speech"])

        # 底部
        self._build_footer(self.body)

        self._switch_tab(self._active_tab)

    def _switch_tab(self, key: str) -> None:
        self._active_tab = key
        t = self.t
        for page in self.pages.values():
            page.pack_forget()
        self.pages[key].pack(fill="both", expand=True)

        for k, lbl in self._tab_labels.items():
            if k == key:
                lbl.configure(fg=t["accent"])
                self._tab_lines[k].configure(bg=t["accent"])
            else:
                lbl.configure(fg=t["muted"])
                self._tab_lines[k].configure(bg=t["bg"])

    # ---- 常规

    def _build_general(self, parent: tk.Widget) -> None:
        inner = self._card(parent, "触发方式与目标")
        codes = POPULAR + [c for c in LANGUAGES if c not in POPULAR]
        self._label_map = {lang_label(c): c for c in codes}

        right = self._row(inner, "默认目标语言", "拖选后自动翻译成这个语言")
        self.var_lang = tk.StringVar(value=lang_label(self.cfg.get("target_lang", "zh-CN")))
        ttk.Combobox(
            right, textvariable=self.var_lang, values=list(self._label_map.keys()),
            state="readonly", width=16, font=self._font(9),
        ).pack()

        right = self._row(inner, "搜索内容", "Ctrl+/ 搜索选中的词时，在前面拼这个语言")
        cur = str(((self.cfg.get("search") or {}).get("lang")) or "")
        cur_label = next((k for k, v in SEARCH_TARGETS.items() if v == cur), "Python")
        self.var_search_lang = tk.StringVar(value=cur_label)
        ttk.Combobox(
            right, textvariable=self.var_search_lang, values=list(SEARCH_TARGETS.keys()),
            state="readonly", width=16, font=self._font(9),
        ).pack()

        right = self._row(inner, "触发方式")
        tr = self.cfg.get("trigger", {}) or {}
        self.var_trigger = tk.StringVar(value="drag" if tr.get("on_drag_select", True) else "hotkey")
        self._radio(right, "松开鼠标自动翻译", self.var_trigger, "drag").pack(anchor="e")
        self._radio(right, "仅按快捷键时翻译", self.var_trigger, "hotkey").pack(anchor="e")

        right = self._row(inner, "双击选词", "双击一个单词也触发")
        self.var_double = tk.BooleanVar(value=bool(tr.get("on_double_click", False)))
        self._check(right, "启用", self.var_double).pack()

        right = self._row(inner, "最短长度", "少于这个字数不翻译，过滤误触")
        self.var_min = tk.IntVar(value=int(tr.get("min_chars", 2)))
        self._spin(right, self.var_min, 1, 20).pack()

        # 注册表里的状态才是真实状态，config 只做记录
        self._startup_usable = startup.target_command() is not None
        hint = "登录 Windows 后自动在后台启动" if self._startup_usable else "打包成 exe 后才可用"
        right = self._row(inner, "开机自启", hint)
        self.var_startup = tk.BooleanVar(value=startup.is_enabled())
        cb = self._check(right, "启用", self.var_startup)
        cb.pack()
        if not self._startup_usable:
            cb.configure(state="disabled")

        # ---- 第二张卡：OCR 语言包 + 更新
        sys_card = self._card(parent, "系统与更新")

        ocr_row = tk.Frame(sys_card, bg=self.t["bg_soft"])
        ocr_row.pack(fill="x")
        tk.Label(
            ocr_row, text="OCR 语言包", width=10, anchor="nw", bg=self.t["bg_soft"],
            fg=self.t["muted"], font=self._font(8), justify="left",
        ).pack(side="left", anchor="n")
        ocr_box = tk.Frame(ocr_row, bg=self.t["bg_soft"])
        ocr_box.pack(side="left", fill="x", expand=True)
        tk.Label(
            ocr_box, text=ocr.summary(), bg=self.t["bg_soft"], fg=self.t["fg"],
            font=self._font(8), anchor="w", justify="left",
            wraplength=self._px(300),
        ).pack(fill="x")
        tk.Button(
            ocr_box, text="打开系统语言设置", command=self._open_ocr_settings,
            bg=self.t["bg"], fg=self.t["fg"], font=self._font(8),
            activebackground=self.t["bg_hover"], activeforeground=self.t["fg"],
            relief="flat", highlightthickness=1, highlightbackground=self.t["border"],
            padx=self._px(8), pady=self._px(2), cursor="hand2",
        ).pack(anchor="w", pady=(self._px(3), 0))

        right = self._row(sys_card, "检查更新", "启动时静默问一次 GitHub；断网不提示")
        self.var_update_check = tk.BooleanVar(
            value=bool((self.cfg.get("update") or {}).get("check_on_start", True))
        )
        self._check(right, "启动时检查", self.var_update_check).pack()

        tk.Label(
            sys_card, text="发现新版本会在托盘菜单里标出来，点那一条打开下载页。",
            bg=self.t["bg_soft"], fg=self.t["muted"], font=self._font(8),
            anchor="w", justify="left", wraplength=self._px(420),
        ).pack(fill="x", pady=(self._px(4), 0))

    def _open_ocr_settings(self) -> None:
        """设置页里的那个按钮：跳系统语言设置。"""
        if ocr.open_language_settings():
            return
        from tkinter import messagebox

        messagebox.showinfo(
            "没能打开设置页",
            "请手动打开：设置 → 时间和语言 → 语言 → 中文/英文 → 语言功能",
            parent=self.win,
        )

    # ---- 快捷键

    def _build_hotkeys(self, parent: tk.Widget) -> None:
        from hotkeys import format_combo

        t = self.t
        inner = self._card(parent, "全局快捷键")
        spec = self.cfg.get("hotkeys", {}) or {}

        tk.Label(
            inner, text="点右边的框，然后按下要用的组合键。至少要带 Ctrl 或 Alt；"
                        "留空的项不会注册。",
            bg=t["bg_soft"], fg=t["muted"], font=self._font(8),
            anchor="w", justify="left", wraplength=self._px(420),
        ).pack(fill="x", pady=(0, self._px(6)))

        self.hotkey_vars: dict[str, tk.StringVar] = {}
        self.hotkey_labels: dict[str, tk.Label] = {}
        self.hotkey_actions: dict[str, tk.Label] = {}
        base_keys = {k for k, _, _ in BASE_LANG_ROWS}

        # 两列：左边"译成某语言"（用户能加行，行数不固定），右边固定动作。
        # 挤成一列的话加到第四种语言就会把底部的说明挤出可视区。
        cols = tk.Frame(inner, bg=t["bg_soft"])
        cols.pack(fill="x")
        left = tk.Frame(cols, bg=t["bg_soft"])
        left.pack(side="left", fill="x", expand=True)
        right_col = tk.Frame(cols, bg=t["bg_soft"])
        right_col.pack(side="left", fill="x", expand=True, padx=(self._px(14), 0))

        for key, label, hint in build_hotkey_rows(spec):
            combo = str(spec.get(key) or "")
            host = left if is_lang_key(key) else right_col
            right = self._row(host, label, hint)
            var = tk.StringVar(value=combo)
            self.hotkey_vars[key] = var

            box = tk.Label(
                right, text=format_combo(combo), width=16, anchor="center",
                bg=t["bg"], fg=t["fg"], font=self._font(9),
                relief="flat", bd=0, padx=self._px(6), pady=self._px(2),
                highlightthickness=1, highlightbackground=t["border"],
                cursor="hand2",
            )
            box.pack(side="left")
            box.bind("<Button-1>", lambda e, k=key: self._begin_record(k))
            self.hotkey_labels[key] = box

            # 额外加的语言行给个 ×，不然只能清空键位、行还赖在那儿
            if is_lang_key(key) and key not in base_keys:
                kill = tk.Label(
                    right, text="×", bg=t["bg_soft"], fg=t["muted"],
                    font=self._font(10), cursor="hand2", padx=self._px(6),
                )
                kill.pack(side="left")
                kill.bind("<Button-1>", lambda e, k=key: self._remove_lang_row(k))
                self.hotkey_actions[key] = kill

        add = tk.Label(
            left, text="＋ 添加语言…", bg=t["bg_soft"], fg=t["accent"],
            font=self._font(9), cursor="hand2", anchor="w",
        )
        add.pack(fill="x", pady=(self._px(8), 0))
        add.bind("<Button-1>", lambda e: self._pick_lang(add))

        self.hotkey_msg = tk.Label(
            inner, text="", bg=t["bg_soft"], fg=t["muted"], font=self._font(8),
            anchor="w", justify="left", wraplength=self._px(430),
        )
        self.hotkey_msg.pack(fill="x", pady=(self._px(6), 0))

    # ---- 动态语言行

    def _stash_hotkeys(self) -> None:
        """把页面上还没保存的键位先记回 self.cfg，重建页面时不丢。"""
        spec = self.cfg.setdefault("hotkeys", {})
        for key, var in self.hotkey_vars.items():
            spec[key] = var.get()

    def _rebuild_hotkeys_page(self) -> None:
        page = self.pages["keys"]
        for child in page.winfo_children():
            child.destroy()
        self._build_hotkeys(page)
        self._switch_tab("keys")

    def _pick_lang(self, anchor: tk.Label) -> None:
        """列出还没加过的语言，选一个就多一行。"""
        used = {k for k in self.hotkey_vars}
        menu = tk.Menu(self.win, tearoff=0, font=self._font(9))
        codes = [c for c in POPULAR + [c for c in LANGUAGES if c not in POPULAR] if c not in used]
        if not codes:
            menu.add_command(label="所有语言都加上了", state="disabled")
        for i, code in enumerate(codes):
            if i and i % 12 == 0:
                menu.add_separator()
            menu.add_command(
                label=lang_name(code), command=lambda c=code: self._add_lang_row(c),
            )
        try:
            menu.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height())
        finally:
            menu.grab_release()

    def _add_lang_row(self, code: str) -> None:
        if code in self.hotkey_vars:
            return
        self._stash_hotkeys()
        self.cfg["hotkeys"][code] = ""
        self._rebuild_hotkeys_page()
        self.hotkey_msg.configure(
            text=f"已添加「{lang_name(code)}」：点它右边的框录制快捷键", fg=self.t["accent"],
        )

    def _remove_lang_row(self, code: str) -> None:
        self._stash_hotkeys()
        self.cfg["hotkeys"].pop(code, None)
        self._rebuild_hotkeys_page()
        self.hotkey_msg.configure(
            text=f"已移除「{lang_name(code)}」的快捷键", fg=self.t["muted"],
        )

    # ---- 录制态

    _MOD_KEYSYMS = {
        "Control_L": "ctrl", "Control_R": "ctrl",
        "Alt_L": "alt", "Alt_R": "alt", "Alt_Gr": "alt",
        "Shift_L": "shift", "Shift_R": "shift",
        "Super_L": "cmd", "Super_R": "cmd", "Win_L": "cmd", "Win_R": "cmd",
    }

    def _state_mods(self, state: int) -> set[str]:
        """从 Tk 的 event.state 里取修饰键。Windows 上 Alt 是 0x20000。"""
        mods = set()
        if state & 0x0004:
            mods.add("ctrl")
        if state & 0x0001:
            mods.add("shift")
        if state & 0x20000 or state & 0x0008:
            mods.add("alt")
        return mods

    def _begin_record(self, key: str) -> None:
        if self._recording == key:
            self._end_record(apply=False)
            return
        if self._recording is not None:
            self._end_record(apply=False)

        from hotkeys import format_combo

        self._recording = key
        self._rec_mods = set()
        self._rec_backup = self.hotkey_vars[key].get()

        box = self.hotkey_labels[key]
        box.configure(
            text="按下组合键…", fg=self.t["accent"],
            highlightbackground=self.t["accent"],
        )
        self.hotkey_msg.configure(text="按 Esc 取消", fg=self.t["muted"])

        if self.on_record_state:
            try:
                self.on_record_state(True)
            except Exception:
                pass

        self.win.bind("<KeyPress>", self._on_rec_key)
        self.win.bind("<KeyRelease>", self._on_rec_release)
        try:
            self.win.focus_force()
        except tk.TclError:
            pass

    def _on_rec_release(self, event) -> str:
        name = self._MOD_KEYSYMS.get(event.keysym)
        if name:
            self._rec_mods.discard(name)
        return "break"

    def _on_rec_key(self, event) -> str:
        from hotkeys import combo_from_press, format_combo

        key = self._recording
        if key is None:
            return "break"

        name = self._MOD_KEYSYMS.get(event.keysym)
        if name:
            self._rec_mods.add(name)
            return "break"

        if event.keysym == "Escape":
            self._end_record(apply=False)
            self.hotkey_msg.configure(text="已取消", fg=self.t["muted"])
            return "break"

        mods = self._rec_mods | self._state_mods(int(event.state))
        combo = combo_from_press(int(event.keycode), mods)
        if combo is None:
            self._end_record(apply=False)
            self.hotkey_msg.configure(
                text="这个键单独用不了，请重按一次并带上 Ctrl 或 Alt", fg=self.t["error"],
            )
            return "break"

        self.hotkey_vars[key].set(combo)
        self._end_record(apply=True)
        self.hotkey_msg.configure(
            text=f"已设为 {format_combo(combo)}，别忘点“保存并生效”", fg=self.t["ok"],
        )
        return "break"

    def _end_record(self, apply: bool) -> None:
        from hotkeys import format_combo

        key = self._recording
        self._recording = None
        try:
            self.win.unbind("<KeyPress>")
            self.win.unbind("<KeyRelease>")
        except tk.TclError:
            pass
        if key is not None:
            if not apply:
                # 取消/录不合法：把刚才的备份放回去，页面上的字和 config 始终一致
                backup = getattr(self, "_rec_backup", "")
                if backup:
                    self.hotkey_vars[key].set(backup)
            box = self.hotkey_labels.get(key)
            if box is not None:
                box.configure(
                    text=format_combo(self.hotkey_vars[key].get()),
                    fg=self.t["fg"], highlightbackground=self.t["border"],
                )
        if self.on_record_state:
            try:
                self.on_record_state(False)
            except Exception:
                pass

    # ---- 引擎

    def _build_engine(self, parent: tk.Widget) -> None:
        inner = self._card(parent, "引擎与密钥")
        spec = self.cfg.get("engine", {}) or {}

        right = self._row(inner, "当前引擎", "免费引擎够用；要质量就换成大模型")
        self.var_engine = tk.StringVar(value=(spec.get("name") or "mymemory").lower())
        for value, text in ENGINE_OPTIONS:
            self._radio(right, text, self.var_engine, value).pack(anchor="e")

        self.detail_host = tk.Frame(inner, bg=self.t["bg_soft"])
        self.detail_host.pack(fill="x", pady=(self._px(4), 0))
        self._render_engine_detail()

        # 对照引擎：两个引擎各翻一遍，浮窗分两栏。串行请求，避免撞同一家限流
        right = self._row(inner, "对照引擎", "选另一个引擎再翻一遍，浮窗分两栏对照；关闭则不加宽")
        cur = (spec.get("compare") or "").strip().lower()
        cur_label = next((k for k, v in COMPARE_TARGETS.items() if v == cur), "关闭")
        self.var_compare = tk.StringVar(value=cur_label)
        ttk.Combobox(
            right, textvariable=self.var_compare, values=list(COMPARE_TARGETS.keys()),
            state="readonly", width=16, font=self._font(9),
        ).pack()

        # 单个英文单词走词典（音标/词性/例句），而不是整句翻译
        right = self._row(inner, "单词词典", "选中一个英文单词时显示音标、词性和例句")
        self.var_dictionary = tk.BooleanVar(value=bool(spec.get("dictionary", True)))
        self._check(right, "启用", self.var_dictionary).pack()

        test_row = tk.Frame(inner, bg=self.t["bg_soft"])
        test_row.pack(fill="x", pady=(self._px(8), 0))
        self.test_btn = tk.Button(
            test_row, text="测试连接", command=self._test_connection,
            bg=self.t["bg"], fg=self.t["fg"], font=self._font(9),
            activebackground=self.t["bg_hover"], activeforeground=self.t["fg"],
            relief="flat", highlightthickness=1, highlightbackground=self.t["border"],
            padx=self._px(10), pady=self._px(3), cursor="hand2",
        )
        self.test_btn.pack(side="left")
        self.test_msg = tk.Label(
            test_row, text="", bg=self.t["bg_soft"], fg=self.t["muted"],
            font=self._font(8), anchor="w", justify="left",
            wraplength=self._px(320),
        )
        self.test_msg.pack(side="left", padx=(self._px(10), 0))

    def _render_engine_detail(self, *_args) -> None:
        for child in self.detail_host.winfo_children():
            child.destroy()

        t = self.t
        spec = self.cfg.get("engine", {}) or {}
        name = self.var_engine.get()
        self._detail_vars: dict[str, tuple[tk.StringVar, str]] = {}
        # 多密钥文本框：group -> (Text, 字段顺序)
        self._detail_creds: dict[str, tuple[tk.Text, tuple[str, ...]]] = {}

        def field(label: str, value: str, key: str, group: str, show: str = "") -> None:
            var = tk.StringVar(value=str(value or ""))
            row = tk.Frame(self.detail_host, bg=t["bg_soft"])
            row.pack(fill="x", pady=self._px(1))
            tk.Label(
                row, text=label, width=10, anchor="w", bg=t["bg_soft"],
                fg=t["muted"], font=self._font(8),
            ).pack(side="left")
            self._entry(row, var, width=26, show=show).pack(side="left", fill="x", expand=True)
            self._detail_vars[key] = (var, group)

        def creds_area(label: str, text: str, group: str, fields: tuple[str, ...],
                       hint: str = "") -> None:
            """一行一套密钥的文本框：主密钥被限流时自动换下一行。"""
            row = tk.Frame(self.detail_host, bg=t["bg_soft"])
            row.pack(fill="x", pady=self._px(1))
            tk.Label(
                row, text=label, width=10, anchor="nw", bg=t["bg_soft"],
                fg=t["muted"], font=self._font(8), justify="left",
            ).pack(side="left", anchor="n")
            box = tk.Text(
                row, height=3, width=26, wrap="none",
                bg=t["bg"], fg=t["fg"], insertbackground=t["fg"],
                font=self._font(8), relief="flat", bd=0,
                highlightthickness=1, highlightbackground=t["border"],
            )
            box.insert("1.0", text)
            box.pack(side="left", fill="x", expand=True)
            self._detail_creds[group] = (box, fields)
            if hint:
                tk.Label(
                    self.detail_host, text=hint, bg=t["bg_soft"], fg=t["muted"],
                    font=self._font(8), anchor="w", justify="left",
                    wraplength=self._px(330),
                ).pack(fill="x")

        if name == "mymemory":
            field("联系邮箱", (spec.get("mymemory", {}) or {}).get("email", ""), "email", "mymemory")
            tk.Label(
                self.detail_host, text="填邮箱可提高每日免费额度，非必填。",
                bg=t["bg_soft"], fg=t["muted"], font=self._font(8), anchor="w",
            ).pack(fill="x")
        elif name == "baidu":
            sub = spec.get("baidu", {}) or {}
            field("APP ID", sub.get("appid", ""), "appid", "baidu")
            field("密钥", sub.get("secret", ""), "secret", "baidu", show="*")
            creds_area(
                "备用密钥", translator.format_credentials(
                    sub.get("credentials") or [], ("appid", "secret"),
                ), "baidu", ("appid", "secret"),
                "一行一套：appid,密钥。百度超额（54003）时自动换下一套。",
            )
        elif name == "deepl":
            sub = spec.get("deepl", {}) or {}
            keys = [sub.get("key", "")] + list(sub.get("keys") or [])
            field("API Key", sub.get("key", ""), "key", "deepl", show="*")
            field("接口地址", sub.get("endpoint", ""), "endpoint", "deepl")
            creds_area(
                "备用 Key", "\n".join(k for k in keys[1:] if k), "deepl", ("key",),
                "一行一个 key。免费版 key 以 :fx 结尾，程序按 key 自动选接口域名。",
            )
        elif name == "youdao":
            sub = spec.get("youdao", {}) or {}
            field("应用 ID", sub.get("app_key", ""), "app_key", "youdao")
            field("应用密钥", sub.get("app_secret", ""), "app_secret", "youdao", show="*")
            creds_area(
                "备用密钥", translator.format_credentials(
                    sub.get("credentials") or [], ("app_key", "app_secret"),
                ), "youdao", ("app_key", "app_secret"),
                "一行一套：应用ID,应用密钥。有道限流（411）时自动换下一套。",
            )
        elif name == "caiyun":
            sub = spec.get("caiyun", {}) or {}
            field("Token", sub.get("token", ""), "token", "caiyun", show="*")
            tk.Label(
                self.detail_host, text="彩云只支持中/英/日互译，其他语种请换引擎。",
                bg=t["bg_soft"], fg=t["muted"], font=self._font(8), anchor="w",
            ).pack(fill="x")
        else:
            sub = spec.get("openai", {}) or {}
            field("接口地址", sub.get("base_url", ""), "base_url", "openai")
            field("模型名", sub.get("model", ""), "model", "openai")
            field("API Key", sub.get("api_key", ""), "api_key", "openai", show="*")

        self.win.after_idle(self._bind_engine_radios)

    def _bind_engine_radios(self) -> None:
        """引擎单选切换后要重画参数区；radiobutton 的 command 在这里统一挂。"""

        def on_change() -> None:
            self._render_engine_detail()

        def walk(w: tk.Widget) -> None:
            for c in w.winfo_children():
                if isinstance(c, tk.Radiobutton) and str(c.cget("variable")) == str(self.var_engine):
                    c.configure(command=on_change)
                walk(c)

        if self.win.winfo_exists():
            walk(self.win)

    # ---- 外观

    def _build_appearance(self, parent: tk.Widget) -> None:
        inner = self._card(parent, "配色与浮窗")
        p = self.cfg.get("popup", {}) or {}

        right = self._row(inner, "配色")
        cur = (p.get("theme") or "auto")
        self.var_theme = tk.StringVar(value=cur if cur in ("auto", "light", "dark") else "auto")
        for value, text in (("auto", "跟随系统"), ("light", "浅色"), ("dark", "深色")):
            self._radio(right, text, self.var_theme, value).pack(anchor="e")

        right = self._row(inner, "强调色")
        self.var_accent = tk.StringVar(value=p.get("accent", ""))
        sw = tk.Frame(right, bg=self.t["bg_soft"])
        sw.pack()
        current = (p.get("accent") or self.t["accent"]).lower()
        for color in ACCENTS:
            b = tk.Frame(
                sw, bg=color, width=self._px(15), height=self._px(15),
                highlightthickness=2,
                highlightbackground=(self.t["fg"] if color.lower() == current else color),
                cursor="hand2",
            )
            b.pack(side="left", padx=self._px(3))
            b.pack_propagate(False)
            b.bind("<Button-1>", lambda e, c=color: self._pick_accent(c))

        right = self._row(inner, "浮窗宽度", "逻辑像素，会按屏幕缩放放大")
        self.var_width = tk.IntVar(value=int(p.get("width", 400)))
        self._spin(right, self.var_width, 260, 720, width=6).pack()

        right = self._row(inner, "正文字号", "译文大小；原文固定小一号")
        self.var_fsize = tk.IntVar(value=int(p.get("result_font_size", 11)))
        self._spin(right, self.var_fsize, 9, 18).pack()

        right = self._row(inner, "自动收起", "鼠标移开后多少秒消失，0 表示不消失")
        self.var_hide = tk.IntVar(value=int(p.get("auto_hide_sec", 9)))
        self._spin(right, self.var_hide, 0, 60).pack()

        # 三个开关并排放，省一行高度
        switches = tk.Frame(inner, bg=self.t["bg_soft"])
        switches.pack(fill="x", pady=(self._px(2), 0))
        self.var_origin = tk.BooleanVar(value=bool(p.get("show_origin", True)))
        self.var_fade = tk.BooleanVar(value=bool(p.get("fade", True)))
        self.var_err = tk.BooleanVar(
            value=bool((self.cfg.get("ui") or {}).get("show_error_detail", True))
        )
        self._check(switches, "原文预览", self.var_origin).pack(side="left")
        self._check(switches, "淡入动效", self.var_fade).pack(side="left", padx=(self._px(14), 0))
        self._check(switches, "失败原因", self.var_err).pack(side="left", padx=(self._px(14), 0))

    def _build_speech(self, parent: tk.Widget) -> None:
        """朗读设置：用的是 Windows 自带 SAPI，不用装任何东西。"""
        sp = self.cfg.get("speech", {}) or {}
        inner = self._card(parent, "语音朗读")

        self.var_speech = tk.BooleanVar(value=bool(sp.get("enabled", True)))
        self.var_auto_read = tk.BooleanVar(value=bool(sp.get("auto_read", False)))
        self._check(inner, "启用朗读（浮窗上显示小喇叭）", self.var_speech).pack(anchor="w")
        self._check(
            inner, "译文出来后自动朗读", self.var_auto_read,
        ).pack(anchor="w", pady=(self._px(2), 0))

        right = self._row(inner, "音色", "「自动」按原文/译文语言挑一个")
        self.voice_box = ttk.Combobox(
            right, values=["自动"], state="readonly",
            width=34, font=self._font(9),
        )
        cur_voice = (sp.get("voice") or "").strip()
        self.voice_box.set(cur_voice or "自动")
        self.voice_box.pack()
        self._fill_voices(cur_voice)

        right = self._row(inner, "语速", "-10 最慢，0 正常，10 最快")
        self.var_rate = tk.IntVar(value=int(sp.get("rate", 0) or 0))
        self._spin(right, self.var_rate, -10, 10).pack()

        right = self._row(inner, "音量")
        self.var_volume = tk.IntVar(value=int(sp.get("volume", 100)))
        self._spin(right, self.var_volume, 0, 100, width=6).pack()

        preview = tk.Frame(inner, bg=self.t["bg_soft"])
        preview.pack(fill="x", pady=(self._px(8), 0))
        self.preview_btn = tk.Button(
            preview, text="试听", command=self._preview_speech,
            bg=self.t["bg"], fg=self.t["fg"], font=self._font(9),
            activebackground=self.t["bg_hover"], activeforeground=self.t["fg"],
            relief="flat", highlightthickness=1, highlightbackground=self.t["border"],
            padx=self._px(10), pady=self._px(3), cursor="hand2",
        )
        self.preview_btn.pack(side="left")
        self.preview_msg = tk.Label(
            preview, text="", bg=self.t["bg_soft"], fg=self.t["muted"],
            font=self._font(8), anchor="w",
        )
        self.preview_msg.pack(side="left", padx=(self._px(10), 0))

        tk.Label(
            inner,
            text="用的是 Windows 自带的语音（SAPI），不装额外组件。"
                 "想加更多语言，去「设置 → 时间和语言 → 语音」里安装对应语音包。",
            bg=self.t["bg_soft"], fg=self.t["muted"], font=self._font(8),
            anchor="w", justify="left", wraplength=self._px(430),
        ).pack(fill="x", pady=(self._px(8), 0))

    def _fill_voices(self, cur_voice: str) -> None:
        """音色列表要走 COM，可能卡几百毫秒，所以放后台线程里查。"""
        def work() -> None:
            import speech

            voices = speech.list_voices()
            try:
                self.win.after(0, lambda: self._voices_ready(voices, cur_voice))
            except (RuntimeError, tk.TclError):
                # 窗口已经关了，没人要看这个列表了
                pass

        threading.Thread(target=work, daemon=True).start()

    def _voices_ready(self, voices: list, cur_voice: str) -> None:
        try:
            if not self.win.winfo_exists():
                return
        except tk.TclError:
            return
        values = ["自动"] + list(voices)
        try:
            self.voice_box.configure(values=values)
            if cur_voice and cur_voice not in values:
                # 配置里存的音色在这台机器上没有，退回自动，别显示一个陌生值
                self.voice_box.set("自动")
        except tk.TclError:
            return
        if not voices:
            self.preview_msg.configure(text="没找到系统音色，朗读可能不可用", fg=self.t["error"])

    def _preview_speech(self) -> None:
        """试听用当前表单里的音色/语速，不必先保存。"""
        import speech

        voice = self.voice_box.get()
        conf = {
            "enabled": True,
            "rate": int(self.var_rate.get() or 0),
            "volume": int(self.var_volume.get() or 100),
            "voice": "" if voice == "自动" else voice,
        }
        self.preview_msg.configure(text="正在试听…", fg=self.t["muted"])
        self.preview_btn.configure(state="disabled")

        def work() -> None:
            ok = speech.speak_once(conf, "这是一段朗读试听，速度和音色都可以在这里调。", "zh-CN")
            try:
                self.win.after(0, lambda: self._preview_done(ok))
            except (RuntimeError, tk.TclError):
                pass

        threading.Thread(target=work, daemon=True).start()

    def _preview_done(self, ok: bool) -> None:
        try:
            if not self.win.winfo_exists():
                return
        except tk.TclError:
            return
        self.preview_btn.configure(state="normal")
        if ok:
            self.preview_msg.configure(text="试听中，听到就行", fg=self.t["muted"])
        else:
            self.preview_msg.configure(text="朗读不可用：系统没装语音包", fg=self.t["error"])

    def _pick_accent(self, color: str) -> None:
        # 先把当前表单里的其它改动固化回 cfg，否则重建会把没保存的编辑全丢掉
        if self._recording is not None:
            self._end_record(apply=False)
        self.var_accent.set(color)
        self._collect_into(self.cfg)
        self.cfg.setdefault("popup", {})["accent"] = color
        self._rebuild_window()

    # ---- 底部

    def _build_footer(self, parent: tk.Widget) -> None:
        t = self.t
        bar = tk.Frame(parent, bg=t["bg"])
        bar.pack(fill="x", pady=(self._px(10), 0))

        tk.Button(
            bar, text="保存并生效", command=self._save,
            bg=t["accent"], fg=t["on_accent"], font=self._font(9, bold=True),
            activebackground=t["accent_hover"], activeforeground=t["on_accent"],
            relief="flat", padx=self._px(16), pady=self._px(5), cursor="hand2",
        ).pack(side="right")

        tk.Button(
            bar, text="取消", command=self.close,
            bg=t["bg_soft"], fg=t["fg"], font=self._font(9),
            activebackground=t["bg_hover"], activeforeground=t["fg"],
            relief="flat", padx=self._px(14), pady=self._px(5), cursor="hand2",
            highlightthickness=1, highlightbackground=t["border"],
        ).pack(side="right", padx=(0, self._px(8)))

        tk.Button(
            bar, text="恢复默认", command=self._reset,
            bg=t["bg"], fg=t["muted"], font=self._font(8),
            activebackground=t["bg_hover"], activeforeground=t["fg"],
            relief="flat", padx=self._px(10), pady=self._px(5), cursor="hand2",
        ).pack(side="left")

        tk.Label(
            bar, text="快捷键在「快捷键」页里点一下就能改", bg=t["bg"],
            fg=t["muted"], font=self._font(8), anchor="w",
        ).pack(side="left", padx=(self._px(10), 0))

    # ---------------------------------------------------------------- 测试

    def _test_connection(self) -> None:
        from translator import build_engine

        tmp = self._collect_into(copy.deepcopy(self.cfg))
        target = tmp.get("target_lang", "zh-CN")
        sample = ("Hello, this is a connection test."
                  if target != "en" else "你好，这是一次连接测试。")

        self.test_btn.configure(state="disabled", text="测试中…")
        self.test_msg.configure(text="正在请求…", fg=self.t["muted"])

        def work() -> None:
            try:
                engine = build_engine(tmp)
                result = engine.translate(sample, target)
                msg, ok = f"成功：{result.text[:36]}", True
            except Exception as e:
                msg, ok = f"失败：{e}", False
            self.win.after(0, lambda: self._test_done(msg, ok))

        threading.Thread(target=work, daemon=True).start()

    def _test_done(self, msg: str, ok: bool) -> None:
        try:
            if not self.win.winfo_exists():
                return
        except tk.TclError:
            return
        self.test_btn.configure(state="normal", text="测试连接")
        self.test_msg.configure(text=msg, fg=self.t["ok"] if ok else self.t["error"])

    @staticmethod
    def _engine_incomplete(name: str, cfg: dict) -> bool:
        """凭据填全了吗？直接问工厂：报错就是没填全（省得两套判断走岔）。"""
        try:
            translator.build_engine(cfg, name=name)
            return False
        except Exception:
            return True

    # ---------------------------------------------------------------- 收集 / 保存

    def _collect_into(self, cfg: dict) -> dict:
        """把界面上的值写进 cfg 副本。"""
        label = self.var_lang.get()
        cfg["target_lang"] = self._label_map.get(label, cfg.get("target_lang", "zh-CN"))

        s = cfg.setdefault("search", {})
        s["lang"] = SEARCH_TARGETS.get(self.var_search_lang.get(), "python")

        hk = cfg.setdefault("hotkeys", {})
        for key, var in getattr(self, "hotkey_vars", {}).items():
            hk[key] = var.get().strip()

        tr = cfg.setdefault("trigger", {})
        tr["on_drag_select"] = self.var_trigger.get() == "drag"
        tr["on_double_click"] = bool(self.var_double.get())
        tr["min_chars"] = max(1, int(self.var_min.get()))

        pop = cfg.setdefault("popup", {})
        pop["theme"] = self.var_theme.get()
        pop["width"] = int(self.var_width.get())
        pop["result_font_size"] = int(self.var_fsize.get())
        pop["origin_font_size"] = max(8, int(self.var_fsize.get()) - 2)
        pop["auto_hide_sec"] = int(self.var_hide.get())
        pop["show_origin"] = bool(self.var_origin.get())
        pop["fade"] = bool(self.var_fade.get())
        if self.var_accent.get():
            pop["accent"] = self.var_accent.get()

        cfg.setdefault("ui", {})["show_error_detail"] = bool(self.var_err.get())
        cfg["ui"]["autostart"] = bool(getattr(self, "var_startup", None) and self.var_startup.get())

        upd = cfg.setdefault("update", {})
        if getattr(self, "var_update_check", None) is not None:
            upd["check_on_start"] = bool(self.var_update_check.get())

        sp = cfg.setdefault("speech", {})
        sp["enabled"] = bool(self.var_speech.get())
        sp["auto_read"] = bool(self.var_auto_read.get())
        sp["rate"] = max(-10, min(10, int(self.var_rate.get() or 0)))
        sp["volume"] = max(0, min(100, int(self.var_volume.get() or 100)))
        sp["voice"] = "" if self.voice_box.get() == "自动" else self.voice_box.get()

        spec = cfg.setdefault("engine", {})
        spec["name"] = self.var_engine.get()
        for key, (var, group) in getattr(self, "_detail_vars", {}).items():
            spec.setdefault(group, {})[key] = var.get().strip()

        # 多密钥文本框：解析成凭证列表。备用组永远只作备份，
        # 主密钥还是上面那两个输入框里的值（用户在界面上看到的就是生效的那个）
        for group, (box, fields) in getattr(self, "_detail_creds", {}).items():
            text = box.get("1.0", "end-1c") if box.winfo_exists() else ""
            creds = translator.parse_credentials(text, fields)
            sub = spec.setdefault(group, {})
            if group == "deepl":
                keys = [c["key"] for c in creds if c.get("key")]
                if not sub.get("key") and keys:
                    sub["key"] = keys.pop(0)
                sub["keys"] = keys
            else:
                sub["credentials"] = creds

        if getattr(self, "var_dictionary", None) is not None:
            spec["dictionary"] = bool(self.var_dictionary.get())

        compare = COMPARE_TARGETS.get(self.var_compare.get(), "")
        # 和主引擎选成同一个就没意义了：两栏译文一模一样，还白占一次限流额度
        spec["compare"] = "" if compare == spec["name"] else compare

        return cfg

    def _save(self) -> None:
        new_cfg = self._collect_into(copy.deepcopy(self.cfg))

        # 快捷键先校验：两个动作抢同一个组合、或压根没带修饰键，写进去就是静默失效
        from hotkeys import validate_hotkeys

        labels = dict(HOTKEY_LABELS)
        for key in (new_cfg.get("hotkeys") or {}):
            if is_lang_key(key) and key not in labels:
                labels[key] = f"译成{lang_name(key)}"
        errors, warns = validate_hotkeys(new_cfg.get("hotkeys", {}), labels)
        if errors:
            self.hotkey_msg.configure(text="；".join(errors), fg=self.t["error"])
            self._switch_tab("keys")
            return
        if warns:
            from tkinter import messagebox

            if not messagebox.askyesno(
                "快捷键冲突", "\n".join(warns) + "\n\n仍然保存吗？", parent=self.win,
            ):
                return

        # 开机自启直接写注册表，config 只是留个记录
        if getattr(self, "var_startup", None) is not None:
            want = bool(self.var_startup.get())
            if want and not getattr(self, "_startup_usable", False):
                self.test_msg.configure(
                    text="开机自启只在打包成 exe 后生效", fg=self.t["error"]
                )
                return
            startup.apply(want)

        name = new_cfg["engine"]["name"]
        missing = {
            "baidu": "百度引擎缺少 APP ID 或密钥，翻译会失败",
            "deepl": "DeepL 缺少 API Key，翻译会失败",
            "youdao": "有道智云缺少应用 ID 或密钥，翻译会失败",
            "caiyun": "彩云小译缺少 Token，翻译会失败",
            "openai": "大模型引擎缺少 API Key，翻译会失败",
        }
        if self._engine_incomplete(name, new_cfg):
            self._switch_tab("engine")
            self.test_msg.configure(text=missing.get(name, "引擎凭据不完整，翻译会失败"), fg=self.t["error"])
            return

        # 对照引擎缺密钥不算致命（只是那一栏空着），但要说清楚
        cmp_name = new_cfg["engine"].get("compare") or ""
        if cmp_name and self._engine_incomplete(cmp_name, new_cfg):
            self._switch_tab("engine")
            self.test_msg.configure(
                text=f"对照引擎选了{ENGINE_LABELS.get(cmp_name, cmp_name)}，但凭据没填全",
                fg=self.t["error"],
            )
            return

        try:
            with open(self.cfg_path, "w", encoding="utf-8") as f:
                json.dump(new_cfg, f, ensure_ascii=False, indent=2)
        except Exception as e:
            self.test_msg.configure(text=f"写入配置失败：{e}", fg=self.t["error"])
            return

        self.cfg = new_cfg
        if self.on_saved:
            try:
                self.on_saved(copy.deepcopy(new_cfg))
            except Exception:
                pass
        self.close()

    def _reset(self) -> None:
        """把表单恢复到出厂值（不写盘，仍需点保存）。"""
        from hotkeys import format_combo

        self.var_lang.set(lang_label("zh-CN"))
        self.var_search_lang.set("Python")
        self.var_trigger.set("drag")
        self.var_double.set(False)
        self.var_min.set(2)
        self.var_engine.set("mymemory")
        if hasattr(self, "var_compare"):
            self.var_compare.set("关闭")
        self.var_theme.set("auto")
        self.var_accent.set("")
        self.var_width.set(400)
        self.var_fsize.set(11)
        self.var_hide.set(9)
        self.var_origin.set(True)
        self.var_fade.set(True)
        self.var_err.set(True)
        self.var_speech.set(True)
        self.var_auto_read.set(False)
        self.var_rate.set(0)
        self.var_volume.set(100)
        self.voice_box.set("自动")
        self.var_startup.set(False)
        startup.disable()

        # 快捷键回出厂组合。默认值只在 run.DEFAULT_CONFIG 里维护一份，这里按需读
        defaults: dict = {}
        try:
            from run import DEFAULT_CONFIG

            defaults = DEFAULT_CONFIG.get("hotkeys", {}) or {}
        except Exception:
            pass
        for key, var in getattr(self, "hotkey_vars", {}).items():
            var.set(str(defaults.get(key, "") or ""))
            box = self.hotkey_labels.get(key)
            if box is not None:
                box.configure(text=format_combo(var.get()))

        self._render_engine_detail()

    # ---------------------------------------------------------------- 窗口

    def _center(self) -> None:
        self.win.update_idletasks()
        w = self._px(560)
        h = max(self.win.winfo_reqheight(), self._px(400))

        sw, sh = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        if h > sh - self._px(40):
            h = sh - self._px(40)

        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 3)
        self.win.geometry(f"{w}x{h}+{x}+{y}")

    def _rebuild_window(self) -> None:
        """改强调色后整套重画：颜色写死在控件上，重建最省事。"""
        geo = self.win.geometry()
        for child in self.win.winfo_children():
            child.destroy()

        self.theme_name = resolve_theme(
            (self.cfg.get("popup", {}) or {}).get("theme", "auto")
        )
        self.t = palette(self.theme_name, (self.cfg.get("popup", {}) or {}).get("accent"))
        self.win.configure(bg=self.t["bg"])
        self._build_all()
        try:
            self.win.geometry(geo)
        except tk.TclError:
            pass

    def close(self) -> None:
        if self._recording is not None:
            self._end_record(apply=False)
        try:
            self.win.destroy()
        except tk.TclError:
            pass
        if self.on_closed:
            try:
                self.on_closed()
            except Exception:
                pass

    def focus(self) -> None:
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
        except tk.TclError:
            pass

