# -*- coding: utf-8 -*-
"""
划词翻译器 —— 主程序
=====================

架构（四层，层间只通过明确接口通信）：

    监听层  pynput 全局鼠标/键盘钩子        → 只产出"意图事件"，不碰 UI
    取词层  capturer.SelectionCapturer     → UIA 优先，Ctrl+C + 剪贴板兜底
    翻译层  translator.build_engine        → 可插拔引擎 + 缓存
    展示层  popup.Popup                    → 无边框置顶浮窗，不抢焦点
    设置层  settings.SettingsWindow        → 可视化配置，保存即热重载
    托盘    pystray                        → 常驻后台，不占终端窗口

三条线程纪律，决定了下面所有代码的写法：

    1. **tkinter 只能在主线程碰。**
       监听器、取词、翻译、托盘都在别的线程，所以一切都要经 queue 回到主线程。
       （root.after 也不能跨线程调用，Tcl 解释器不是线程安全的。）

    2. **慢操作绝不进主线程。**
       取词要等 260ms 超时、翻译要走网络，全部丢给单线程池。
       用 1 个 worker 而不是多个：剪贴板是全局独占资源，并发取词会互相打架。

    3. **请求要能作废。**
       每次触发分配一个自增 rid，结果回填时校验 rid。
       否则用户连续划两段，先发的慢请求会盖掉后发的结果。

启动：
    python run.py            常驻后台，托盘图标
    python run.py --settings 直接打开设置窗口
    python run.py --history  直接打开翻译历史

快捷键：Ctrl+Alt+T 中文 / E 英文 / J 日文 / S 设置 / R 重载 / Q 退出
"""

from __future__ import annotations

import ctypes
import functools
import json
import logging
import os
import queue
import sys
import threading
import time
import tkinter as tk
import traceback
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from paths import (
    BASE_DIR,
    COMTYPES_CACHE,
    CONFIG_PATH,
    CRASH_PATH,
    LOG_PATH,
    STATE_DIR,
)
import history as hist
import changelog
import dictionary
import ocr
import speech
import updates
import window_text
from translator import (
    Result,
    build_compare_engine,
    build_engine,
    compare_engine_name,
    detect_lang,
    translate_with_fallback,
)
from version import APP_TITLE, __version__


def setup_comtypes_cache() -> None:
    """让 comtypes 复用固定目录，别每次启动都在临时目录里重建。

    comtypes.client 在 import 时就会调 _find_gen_dir()，看 comtypes.gen.__path__
    的第一个元素能不能写。onefile 每次启动的 _MEIPASS 都是新目录，所以它
    每次都挑一个临时目录重新生成。这里先建好固定目录并塞到 __path__ 首位，
    再显式把 gen_dir 指过去（_find_gen_dir 取的是 __path__ 的**最后一个**，
    所以必须手动覆盖）。
    """
    try:
        os.makedirs(COMTYPES_CACHE, exist_ok=True)
        import comtypes.gen as _gen

        old_paths = [p for p in _gen.__path__ if p != COMTYPES_CACHE]
        # import comtypes.client 时 _find_gen_dir() 只看 __path__ 的第一个元素能不能写，
        # 而且返回值取的是最后一个元素。先只留固定目录，让这一轮判断和结果都落在它上面；
        # 之后再把原有路径接回去，免得读不到随包打进去的生成模块。
        _gen.__path__ = [COMTYPES_CACHE]
        import comtypes.client as _client

        _client.gen_dir = COMTYPES_CACHE
        _gen.__path__ = [COMTYPES_CACHE] + old_paths
    except Exception:
        # 缓存目录不可用不该影响启动，退回 comtypes 自己的默认行为
        pass


DEFAULT_CONFIG: dict = {
    # 上次运行时的版本号，用来判断是不是刚升级过（用户报问题时也能看出装的哪版）
    "last_version": "",
    "target_lang": "zh-CN",
    "trigger": {
        "on_drag_select": True,
        "on_double_click": False,
        "debounce_ms": 420,
        "min_chars": 2,
        "max_chars": 5000,
        "dedupe_ms": 600,
    },
    "hotkeys": {
        "zh-CN": "<ctrl>+<alt>+t",
        "en": "<ctrl>+<alt>+e",
        "ja": "<ctrl>+<alt>+j",
        "settings": "<ctrl>+<alt>+s",
        "reload": "<ctrl>+<alt>+r",
        "quit": "<ctrl>+<alt>+q",
        "search": "<ctrl>+/",
        "ocr": "<ctrl>+<alt>+o",
        "window": "<ctrl>+<alt>+w",
    },
    "capture": {
        "prefer_uia": True,
        "restore_clipboard": True,
        "copy_timeout_ms": 260,
        # 同一进程连续这么多次 UIA 取不到选区，就不再问 UIA，直接走剪贴板
        "uia_fail_limit": 3,
        "ignore_processes": ["explorer.exe", "SearchHost.exe"],
    },
    "engine": {
        "name": "mymemory",
        # 对照引擎：非空时浮窗分两栏，第二个引擎串行再翻一遍。留空=关闭
        "compare": "",
        # 选中单个英文单词时改走词典卡（音标/词性/释义/例句）
        "dictionary": True,
        "mymemory": {"email": ""},
        "openai": {
            "base_url": "https://ark.cn-beijing.volces.com/api/v3",
            "api_key": "",
            "model": "",
            "temperature": 0.0,
        },
        # 每家的 credentials 是"备用密钥组"：主密钥被限流/额度用尽时自动换下一组
        "baidu": {"appid": "", "secret": "", "credentials": []},
        "deepl": {
            # 免费版 key 以 :fx 结尾，付费版不带；endpoint 留空按 key 自动选
            "key": "",
            "keys": [],
            "endpoint": "",
        },
        "youdao": {"app_key": "", "app_secret": "", "credentials": []},
        "caiyun": {"token": ""},
    },
    # 整窗翻译：UIA 遍历当前窗口的文字，侧栏原文/译文对照
    "window": {
        "max_chars": 8000,
        "timeout_sec": 4.0,
    },
    # 启动时静默检查新版本；断网/被墙一律不吵
    "update": {"check_on_start": True},
    # 朗读（Windows 自带 SAPI，零新增依赖）
    "speech": {
        "enabled": True,
        # 翻译完成自动读一遍译文；默认关，别一划词就出声
        "auto_read": False,
        # -10 ~ 10，0 是系统默认语速
        "rate": 0,
        "volume": 100,
        # 空 = 按目标语言自动挑音色；也可以写死某个音色描述
        "voice": "",
    },
    "popup": {
        "theme": "auto",
        "accent": "",
        "auto_hide_sec": 9,
        "offset_x": 18,
        "offset_y": 22,
        "width": 400,
        "max_height": 340,
        "fade": True,
        "show_origin": True,
        "font": "Microsoft YaHei UI",
        "origin_font_size": 9,
        "result_font_size": 11,
    },
    "ui": {"tray": True, "show_error_detail": True, "autostart": False},
    "search": {"engine": "baidu", "lang": "python", "lang_pos": "prefix"},
}


# --------------------------------------------------------------------------
# 进程级准备
# --------------------------------------------------------------------------


def set_dpi_awareness() -> None:
    """
    必须在创建任何窗口之前调用。

    不做这一步，在 125%/150% 缩放的屏幕上，窗口会被系统位图拉伸，
    字会糊；而且 pynput 拿到的鼠标坐标和 tkinter 的坐标会对不上。
    """
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def single_instance() -> bool:
    """同名互斥量防止重复启动（两个实例会抢剪贴板和同一套热键）。"""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        handle = kernel32.CreateMutexW(None, False, "Local\\DoubaoSelectionTranslator")
        if not handle:
            return True
        # ERROR_ALREADY_EXISTS = 183
        return ctypes.get_last_error() != 183
    except Exception:
        return True


def deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def ensure_config() -> None:
    """首次运行（尤其是 exe 首次运行）时，把默认配置落盘，方便用户改。"""
    if os.path.exists(CONFIG_PATH):
        return
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, ensure_ascii=False, indent=2)
        logging.info("已生成默认配置：%s", CONFIG_PATH)
    except Exception as e:
        logging.warning("生成默认配置失败：%s", e)


def save_config(cfg: dict) -> None:
    """整份写回配置。只在程序自己需要落盘时用（如记录 last_version）。"""
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logging.warning("写配置失败：%s", e)


def sync_last_version(cfg: dict) -> str:
    """把当前版本记进 config，返回"用户原来装的是哪版"。

    返回值非空就说明刚升级过，调用方可以据此弹个升级提示。
    """
    last = str(cfg.get("last_version") or "").strip()
    if last == __version__:
        return ""
    if last:
        logging.info("版本变化：%s → %s", last, __version__)
    else:
        logging.info("首次运行，记录版本 %s", __version__)
    cfg["last_version"] = __version__
    save_config(cfg)
    return last


# --------------------------------------------------------------------------
# 崩溃兜底
# --------------------------------------------------------------------------

_APP: "Optional[App]" = None   # 崩溃时还要靠它拿到托盘图标弹气泡


def _notify_crash() -> None:
    icon = getattr(_APP, "tray", None) if _APP is not None else None
    if icon is None:
        return
    try:
        icon.notify(f"详情已写入 {CRASH_PATH}\n托盘菜单「打开日志目录」可查看",
                    title=f"{APP_TITLE} 出错了")
    except Exception:
        pass


def report_crash(exc_type, exc, tb, where: str) -> None:
    """把未捕获的异常写进 crash.log，并尽量让用户知道出事了。

    打包成 --windowed 之后 sys.stderr 是 None：默认 excepthook 打不出任何东西，
    tkinter 回调里的异常更是被 report_callback_exception 的默认实现吞掉，
    用户只看到「点了没反应」。两个入口都接到这里。
    """
    try:
        detail = "".join(traceback.format_exception(exc_type, exc, tb))
    except Exception:
        detail = f"{getattr(exc_type, '__name__', exc_type)}: {exc}"

    head = (
        f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} · "
        f"{APP_TITLE} {__version__} · {where} =====\n"
    )
    try:
        # 只留上一份，免得崩溃循环把 crash.log 写成无限大
        if os.path.exists(CRASH_PATH) and os.path.getsize(CRASH_PATH) > 256 * 1024:
            os.replace(CRASH_PATH, CRASH_PATH + ".1")
        with open(CRASH_PATH, "a", encoding="utf-8") as f:
            f.write(head + detail)
    except Exception:
        pass

    logging.error("未捕获异常（%s）：\n%s", where, detail.rstrip())
    _notify_crash()


def install_crash_hooks() -> None:
    """主线程兜底。界面回调另由 report_callback_exception 接，见 App.run()。"""

    def _hook(exc_type, exc, tb) -> None:
        report_crash(exc_type, exc, tb, "主线程")

    sys.excepthook = _hook


def load_config() -> dict:
    cfg = DEFAULT_CONFIG
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = deep_merge(DEFAULT_CONFIG, json.load(f))
        except Exception as e:
            logging.warning("读取配置失败，使用默认配置：%s", e)
    # 4d1a416 之前还有一个 "code" 热键（选中词查用法），入口删掉后老配置里可能还留着。
    # 留着会被当成语言代码走翻译，静默报「不支持 code 语言」，不如这里直接丢掉。
    hk = cfg.get("hotkeys")
    if isinstance(hk, dict) and "code" in hk:
        cfg["hotkeys"] = {k: v for k, v in hk.items() if k != "code"}
    return cfg


def update_menu_label(info, checking: bool = False) -> str:
    """托盘里那条菜单的文案。pystray 的菜单项不支持着色，用红点前缀代替"标红"。"""
    if info is not None:
        return f"🔴 有新版本 {info.version} › 下载"
    if checking:
        return "正在检查更新…"
    return "检查更新…"


# --------------------------------------------------------------------------
# 主应用
# --------------------------------------------------------------------------


class App:
    def __init__(self):
        from capturer import SelectionCapturer
        from popup import Popup

        self.cfg = load_config()
        self.events: "queue.Queue[dict]" = queue.Queue()
        self._seq = 0
        self._pending: dict[int, dict] = {}

        self._last_text: Optional[str] = None
        self._last_text_time = 0.0

        # 监听线程要判断"鼠标是不是压在我们自己的浮窗上"，
        # 但不能跨线程读 tk 的几何信息，所以主线程维护一份矩形缓存
        self._rect = (0, 0, 0, 0)
        self._popup_visible = False

        self._press = {"x": 0, "y": 0, "t": 0.0, "boxed": False}
        self._last_release = {"x": 0, "y": 0, "t": 0.0}

        # 设置窗口打开期间暂停划词，避免在设置里拖滚动条被当成划词
        self.suspended = False
        self.paused = False
        self.settings_win = None
        self.history_win = None
        self.tray = None
        self._updated_from = ""   # 非空表示这次启动是升级后第一次
        self._sniping = False     # 正在框选截图（此时忽略鼠标拖选）

        # 整窗翻译：侧栏是独立窗口，只在第一次用到时现建
        self.reader = None
        self._last_window_hwnd = 0
        self._reader_rect = (0, 0, 0, 0)
        # 检查更新：拿到的新版本信息放这儿，托盘菜单据此改文案
        self._update_info = None
        self._checking_update = False

        self.root = tk.Tk()
        self.root.withdraw()

        self.popup = Popup(self.root, self.cfg)
        # 错误态的「重试」由主程序接管：浮窗不知道上一次取词在哪
        self.popup.retry_handler = self._request_retry
        # 朗读同理：浮窗不碰 COM，把"读什么、什么语言"交给主程序
        self.speaker = speech.Speaker(
            lambda: (self.cfg.get("speech") or {}),
            on_ready=self._on_speech_ready,
        )
        self.speaker.warmup()
        self.popup.speak_handler = self._speak_text
        self.engine = build_engine(self.cfg)
        self.compare_engine = build_compare_engine(self.cfg)
        # 上一次请求的坐标与动作：错误态点「重试」时原样再来一次
        self._last_req: Optional[dict] = None
        self.capturer = SelectionCapturer(self.cfg)
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="worker")

        self._listeners: list = []
        self._hotkey_obj = None
        self._running = True
        self._polling = False

        # 崩溃兜底要拿托盘图标弹气泡；单实例保证只有一个 App
        global _APP
        _APP = self

    # ------------------------------------------------------------ 监听层

    def start_listeners(self) -> None:
        from pynput import keyboard, mouse

        ml = mouse.Listener(on_click=self._on_click)
        ml.daemon = True
        ml.start()
        self._listeners.append(ml)

        # Esc 关闭浮窗（只在浮窗可见时才理会，不抢占别的程序的 Esc）
        kl = keyboard.Listener(on_press=self._on_key)
        kl.daemon = True
        kl.start()
        self._listeners.append(kl)

        hotkeys = self._build_hotkey_map()
        if hotkeys:
            self._reregister_hotkeys()

    def _reregister_hotkeys(self) -> None:
        """按当前 cfg 重建热键监听。改配置后可以直接生效，不用重启。"""
        old = self._hotkey_obj
        if old is not None:
            try:
                old.stop()
            except Exception:
                pass
            self._hotkey_obj = None

        mapping = self._build_hotkey_map()
        if not mapping:
            return
        try:
            from hotkeys import HotkeyListener

            self._hotkey_obj = HotkeyListener(mapping)
            self._hotkey_obj.start()
            logging.info("已注册热键：%s", "、".join(self._hotkey_obj.combos))
        except Exception:
            logging.exception("注册热键失败")

    def _suspend_hotkeys(self, suspend: bool) -> None:
        """录制快捷键期间先停掉全局热键。

        否则用户按下 Ctrl+Alt+Q 想把它设成"打开设置"，程序会先真的退出。
        """
        if suspend:
            obj = self._hotkey_obj
            if obj is not None:
                try:
                    obj.stop()
                except Exception:
                    pass
        else:
            self._reregister_hotkeys()

    def _build_hotkey_map(self) -> dict:
        spec = self.cfg.get("hotkeys", {}) or {}
        mapping: dict[str, callable] = {}
        for key, combo in spec.items():
            if key.startswith("_") or not isinstance(combo, str) or not combo.strip():
                continue
            if key == "quit":
                mapping[combo] = self._hot_quit
            elif key == "reload":
                mapping[combo] = self._hot_reload
            elif key == "settings":
                mapping[combo] = self._hot_settings
            elif key == "search":
                mapping[combo] = functools.partial(self._hot_action, key)
            elif key == "ocr":
                mapping[combo] = self._hot_ocr
            elif key == "window":
                mapping[combo] = self._hot_window
            else:
                mapping[combo] = functools.partial(self._hot_translate, key)
        return mapping

    # ---- 以下回调都运行在 pynput 的监听线程，只能往队列里塞事件 ----

    def _in_rect(self, x: int, y: int) -> bool:
        """这个点落在我们自己的窗口里吗？（浮窗或整窗翻译侧栏）

        侧栏是常开的：用户在侧栏里选中译文想复制时，绝不能又触发一次划词。
        """
        if self._popup_visible:
            x0, y0, x1, y1 = self._rect
            if x0 <= x <= x1 and y0 <= y <= y1:
                return True
        if self.reader is not None:
            x0, y0, x1, y1 = self._reader_rect
            if x1 > x0 and x0 <= x <= x1 and y0 <= y <= y1:
                return True
        return False

    def _on_click(self, x, y, button, pressed) -> None:
        try:
            from pynput.mouse import Button

            if button != Button.left:
                return
            # 框选截图期间的所有点击都属于那层遮罩：不然松手的一瞬间
            # 会被当成"拖选了一行字"，屏幕上又冒出一个正常的取词浮窗
            if self._sniping:
                return
            x, y = int(x), int(y)
            now = time.monotonic()

            if pressed:
                self._press.update(x=x, y=y, t=now, boxed=self._in_rect(x, y))
                return

            prev = dict(self._last_release)
            px, py, pt = self._press["x"], self._press["y"], self._press["t"]
            moved = abs(x - px) > 6 or abs(y - py) > 6
            duration = now - pt

            # 先把状态记下来再判断，暂停/挂起期间状态才不会错乱
            self._last_release.update(x=x, y=y, t=now)

            if self.suspended or self.paused:
                return

            # 在浮窗上按下（拖窗口、选译文）——整段交互都不该触发翻译
            if self._press["boxed"] or self._in_rect(x, y):
                return

            if moved and duration > 0.06:
                if self.cfg["trigger"].get("on_drag_select", True):
                    delay = int(self.cfg["trigger"].get("debounce_ms", 420)) / 1000.0
                    self.events.put({
                        "kind": "trigger", "x": x, "y": y,
                        "target": self.cfg.get("target_lang", "zh-CN"),
                        "instant": False, "due": now + delay,
                    })
            elif self.cfg["trigger"].get("on_double_click", False):
                if (now - prev["t"] < 0.35 and abs(x - prev["x"]) < 6
                        and abs(y - prev["y"]) < 6):
                    delay = int(self.cfg["trigger"].get("debounce_ms", 420)) / 1000.0
                    self.events.put({
                        "kind": "trigger", "x": x, "y": y,
                        "target": self.cfg.get("target_lang", "zh-CN"),
                        "instant": False, "due": now + delay,
                    })
        except Exception:
            logging.exception("on_click")

    def _on_key(self, key) -> None:
        try:
            from pynput.keyboard import Key

            if key == Key.esc and self._popup_visible:
                self.events.put({"kind": "hide"})
        except Exception:
            pass

    def _hot_translate(self, target_lang: str) -> None:
        from pynput import mouse as pm

        try:
            x, y = pm.Controller().position
            self.events.put({
                "kind": "trigger", "x": int(x), "y": int(y),
                "target": target_lang, "instant": True, "due": time.monotonic(),
            })
        except Exception:
            logging.exception("hotkey")

    def _hot_action(self, action: str) -> None:
        """Ctrl+/：也先取词，取到之后走网页搜索而不是翻译，target 只是占位。"""
        from pynput import mouse as pm

        try:
            x, y = pm.Controller().position
            self.events.put({
                "kind": "trigger", "x": int(x), "y": int(y),
                "target": action, "action": action,
                "instant": True, "due": time.monotonic(),
            })
        except Exception:
            logging.exception("hotkey action")

    def _hot_ocr(self) -> None:
        """截图翻译：真正干活要在主线程（Tk 要建覆盖窗），这里只递个事件。"""
        self.events.put({"kind": "ocr"})

    def _hot_window(self) -> None:
        """整窗翻译：同样只在主线程建窗，这里递事件。"""
        self.events.put({"kind": "window"})

    def _hot_reload(self) -> None:
        self.events.put({"kind": "reload"})

    def _hot_settings(self) -> None:
        self.events.put({"kind": "settings"})

    def _hot_quit(self) -> None:
        self.events.put({"kind": "quit"})

    # ------------------------------------------------------------ 调度

    def _next_id(self) -> int:
        self._seq += 1
        return self._seq

    def _handle(self, ev: dict) -> None:
        kind = ev.get("kind")

        if kind == "hide":
            self.popup.hide()
        elif kind == "quit":
            self._shutdown()
        elif kind == "reload":
            self._reload()
        elif kind == "settings":
            self._open_settings()
        elif kind == "history":
            self._open_history()
        elif kind == "toggle_pause":
            self._toggle_pause()
        elif kind == "trigger":
            self._start(
                ev["x"], ev["y"], ev["target"], ev["instant"],
                action=ev.get("action", "translate"),
            )
        elif kind == "empty":
            self._on_empty(ev)
        elif kind == "grabbed":
            self._on_grabbed(ev)
        elif kind == "done":
            self._on_done(ev)
        elif kind == "compare":
            self._on_compare(ev)
        elif kind == "retry":
            self._retry_last()
        elif kind == "ocr":
            self._start_ocr()
        elif kind == "window":
            self._start_window()
        elif kind == "window_ready":
            self._on_window_ready(ev)
        elif kind == "window_done":
            self._on_window_done(ev)
        elif kind == "window_error":
            self._on_window_error(ev)
        elif kind == "update_checked":
            self._on_update_checked(ev)
        elif kind == "error":
            self._on_error(ev)
        elif kind == "speech_ready":
            self.popup.set_speech_available(bool(ev.get("ok")) and speech.enabled(self.cfg.get("speech")))
            if not ev.get("ok"):
                logging.warning("朗读不可用，浮窗上的喇叭已收起")
        else:
            logging.warning("未知事件：%s", kind)

    def _skip_point(self, x: int, y: int) -> bool:
        """这个点值不值得取词？不值得就当场返回，连任务都不起。"""
        # 贴着屏幕边缘的坐标基本都是拖选冲到边、或者滚屏时鼠标出界导致的
        try:
            from popup import virtual_screen

            x0, y0, x1, y1 = virtual_screen()
            if x <= x0 + 2 or y <= y0 + 2 or x >= x1 - 2 or y >= y1 - 2:
                logging.debug("跳过：坐标贴屏幕边缘 (%s,%s)", x, y)
                return True
        except Exception:
            pass

        try:
            from capturer import process_name_of, window_under_point

            ignore = self.cfg.get("capture", {}).get("ignore_processes") or []
            hwnd = window_under_point(x, y)
            if hwnd and ignore:
                proc = process_name_of(hwnd)
                if proc and proc.casefold() in {p.casefold() for p in ignore}:
                    logging.debug("跳过：进程 %s 在忽略列表", proc)
                    return True
        except Exception:
            pass
        return False

    def _start(
        self, x: int, y: int, target: str, instant: bool, action: str = "translate",
    ) -> None:
        if self.paused:
            return
        if self.popup.is_point_inside(x, y):
            logging.info("跳过：触发点在浮窗内 (%s,%s)", x, y)
            return

        # 桌面 / 任务栏上拖一下不该起任务：忽略名单过去写在 capturer.grab()
        # 里，等于每次都白排队、白枚举一遍进程，日志里能看到连续四条
        # "触发 translate -> 进程 explorer.exe 在忽略列表 -> 取词为空"。
        # 前移到这里，命中就直接返回；顺带挡掉贴着屏幕边缘的误触。
        if self._skip_point(x, y):
            return

        logging.info("触发 %s (%s,%s) -> %s instant=%s", action, x, y, target, instant)
        rid = self._next_id()
        self._pending[rid] = {
            "anchor": (x, y), "target": target, "instant": instant, "action": action,
        }
        # 记住这一组参数：出错时浮窗上的「重试」要原样再取一次
        self._last_req = {"x": x, "y": y, "target": target, "action": action}

        # 这里故意不先弹浮窗。
        # 浮窗会盖在鼠标位置的右下方，而取词点就是鼠标位置：UIA 的
        # ControlFromPoint 会直接命中浮窗自己（tk 控件没有 TextPattern），
        # 同时浮窗一显示就把前台焦点从用户正在选词的窗口上拿走，
        # Ctrl+C 兜底也就复制不到东西。两个通道会一起废掉。
        # 所以先取词，取到了再由 _on_grabbed 弹出加载态。
        self.executor.submit(
            self._grab_and_translate, rid, x, y, target, action,
        )

    def _request_retry(self) -> None:
        """浮窗上的「重试」：把队列里排一次原参数重跑（Tk 回调里不能直接取词）。"""
        self.events.put({"kind": "retry"})

    def _retry_last(self) -> None:
        req = self._last_req
        if not req:
            return
        logging.info("重试上一次取词 (%s,%s)", req["x"], req["y"])
        # 用户明确点了重试，按"热键"对待：不做拖选去重，失败也要回话
        self._start(req["x"], req["y"], req["target"], True, action=req["action"])

    def _grab_and_translate(
        self, rid: int, x: int, y: int, target: str, action: str = "translate",
    ) -> None:
        """worker 线程：取词 → 按 action 处理（翻译 / 搜索）→ 可选对照引擎。"""
        # 取词失败时要点名"在哪个程序里没取到"，先记下这个坐标属于谁
        proc = ""
        try:
            from capturer import process_name_of, window_under_point

            hwnd = window_under_point(x, y)
            if hwnd:
                proc = process_name_of(hwnd) or ""
        except Exception:
            proc = ""

        try:
            grab = self.capturer.grab(x, y)
            if grab is None or not grab.text:
                self.events.put({"kind": "empty", "rid": rid, "proc": proc})
                return

            text = grab.text
            if len(text) < self.cfg["trigger"].get("min_chars", 2):
                self.events.put({"kind": "empty", "rid": rid, "proc": proc})
                return

            self.events.put({
                "kind": "grabbed", "rid": rid, "text": text, "method": grab.method,
            })
            self._translate_text(rid, text, target, action)
        except Exception as e:
            logging.exception("grab")
            self.events.put({"kind": "empty", "rid": rid, "err": str(e), "proc": proc})

    def _translate_text(self, rid: int, text: str, target: str, action: str) -> None:
        """worker 线程：拿到文字之后的那半段（翻译 / 搜索 + 对照）。

        取词和截图 OCR 都汇到这里，省得两条路的兜底、对照、错误文案各写一遍。
        """
        try:
            used_fallback = False
            # 单个英文单词交给词典：整句翻译会把音标、词性、例句全丢掉，
            # 而这三样恰恰是"查一个词"最想要的
            if (action == "translate"
                    and self.cfg.get("engine", {}).get("dictionary", True)
                    and dictionary.is_word(text.strip())):
                card = None
                try:
                    card = dictionary.card(text.strip(), self.engine, target)
                except Exception:
                    logging.info("词典查询失败，改走整句翻译", exc_info=True)
                if card is not None:
                    self.events.put({
                        "kind": "done", "rid": rid, "result": card, "fallback": False,
                    })
                    return
            if action == "search":
                import codegen

                result = codegen.search(text, self.cfg)
            else:
                # 主引擎挂了就换配好的第二个顶上：免费公共接口最容易限流，
                # 用户不该为了这个再点一次"重试"
                result, used_fallback = translate_with_fallback(
                    self.engine, self.compare_engine, text, target,
                )
            self.events.put({
                "kind": "done", "rid": rid, "result": result,
                "fallback": used_fallback,
            })
        except Exception as e:
            from translator import TranslationError

            if isinstance(e, TranslationError):
                msg = str(e)
            else:
                logging.exception("action=%s", action)
                msg = f"处理异常：{e}"
            self.events.put({"kind": "error", "rid": rid, "msg": msg})
            return

        # 对照引擎：串行再翻一遍（并发打同一家接口最容易撞限流）。
        # 主译文已经先发出去了，用户不用等第二个。
        # 兜底那次本身就是对照引擎给的，再"对照"一遍没有意义。
        if action != "search" and self.compare_engine is not None and not used_fallback:
            try:
                second = self.compare_engine.translate(text, target)
                self.events.put({"kind": "compare", "rid": rid, "result": second})
            except Exception as e:
                logging.info("对照引擎失败（不影响主译文）：%s", e)

    # ------------------------------------------------------------ 截图 OCR

    def _start_ocr(self) -> None:
        """截图翻译：框选一块屏幕区域 → OCR → 走和取词一样的翻译管线。"""
        if self.paused:
            return
        target = self.cfg.get("target_lang", "zh-CN")

        if not ocr.available():
            logging.warning("截图翻译不可用：没有 OCR 语言包")
            from popup import virtual_screen

            x0, y0, x1, y1 = virtual_screen()
            self.popup.show(
                "", target, ((x0 + x1) // 2, (y0 + y1) // 2), error=ocr.MISSING_HINT,
            )
            # 提示之后紧跟一个"要不要现在去装"的询问：光说路径没人真去翻设置
            self.root.after(200, self._offer_ocr_language_pack)
            return

        # 框选必须在这一刻做完：晚一步用户已经切走窗口，截到的东西就不对了
        try:
            import snip

            self._sniping = True
            try:
                shot = snip.select_region(self.root)
            finally:
                self._sniping = False
        except Exception as e:
            logging.exception("框选失败")
            self.popup.show("", target, self._screen_center(), error=f"截图失败：{e}")
            return
        if shot is None:
            logging.info("截图翻译：已取消")
            return

        rid = self._next_id()
        self._pending[rid] = {
            "anchor": shot.center(), "target": target, "instant": True,
            "action": "translate", "source": "ocr",
        }
        # 截图没法"重试"（画面早变了），所以不留 _last_req：
        # 出错时浮窗不显示重试按钮，让用户重新按一次热键。
        self._last_req = None
        logging.info("截图翻译：框选 %sx%s", shot.width, shot.height)
        self.popup.show("", target, shot.center(), loading=True, rid=rid)
        self.executor.submit(self._ocr_and_translate, rid, shot.image, target)

    def _screen_center(self) -> tuple[int, int]:
        try:
            from popup import virtual_screen

            x0, y0, x1, y1 = virtual_screen()
            return ((x0 + x1) // 2, (y0 + y1) // 2)
        except Exception:
            return (400, 300)

    def _ocr_and_translate(self, rid: int, image, target: str) -> None:
        """worker 线程：识别 → 回填原文 → 翻译。"""
        try:
            started = time.monotonic()
            text = ocr.read_text(image, ocr.preferred_language())
            logging.info("OCR 完成 %sms %s字", int((time.monotonic() - started) * 1000), len(text))
        except Exception as e:
            logging.exception("OCR 失败")
            self.events.put({"kind": "empty", "rid": rid, "err": f"截图识别失败：{e}"})
            return

        if not text:
            self.events.put({"kind": "empty", "rid": rid})
            return

        self.events.put({"kind": "grabbed", "rid": rid, "text": text, "method": "ocr"})
        self._translate_text(rid, text, target, "translate")

    # ------------------------------------------------------------ 整窗翻译

    def _own_hwnds(self) -> set[int]:
        """自己这些窗口的句柄：整窗翻译不能把我们自己的界面当源。

        Tk 的 Toplevel 在 Windows 上套了两层，winfo_id() 是里层，
        GetForegroundWindow() 拿到的是外层，所以两层都记进来。
        """
        out: set[int] = set()
        for win in (
            getattr(self.popup, "win", None),
            getattr(self.reader, "win", None),
            getattr(self.settings_win, "win", None),
            getattr(self.history_win, "win", None),
        ):
            try:
                if win is not None and win.winfo_exists():
                    hwnd = int(win.winfo_id())
                    out.add(hwnd)
                    out.add(window_text.root_hwnd(hwnd))
            except Exception:
                pass
        return out

    def _ensure_reader(self):
        if self.reader is not None and self.reader.win is not None:
            try:
                if self.reader.win.winfo_exists():
                    return self.reader
            except tk.TclError:
                pass
        from reader_window import ReaderWindow

        self.reader = ReaderWindow(
            self.root, self.cfg,
            on_refresh=self._refresh_window,
            on_closed=self._on_reader_closed,
        )
        return self.reader

    def _start_window(self, hwnd: int = 0) -> None:
        """整窗翻译：UIA 遍历目标窗口的文字，交给侧栏对照显示。"""
        if self.paused:
            return
        own = self._own_hwnds()
        if not hwnd:
            hwnd = window_text.foreground_hwnd()
        hwnd = window_text.root_hwnd(hwnd)
        if window_text.should_skip(hwnd, own):
            # 从托盘菜单点进来时前台是任务栏；退回去翻"上一次那个窗口"
            hwnd = self._last_window_hwnd
        if not hwnd or window_text.should_skip(hwnd, own):
            logging.info("整窗翻译：没有可翻的窗口")
            x, y = self.root.winfo_pointerxy()
            self.popup.show(
                "", self.cfg.get("target_lang", "zh-CN"), (x, y),
                error="整窗翻译：先把要翻的窗口切到前台，再按热键（或从托盘菜单选一次）",
            )
            return

        self._last_window_hwnd = hwnd
        title = window_text.window_title(hwnd)
        if title.startswith(APP_TITLE):        # 上一层判断漏了也别翻自己
            logging.info("整窗翻译：前台是我们自己，跳过")
            return
        logging.info("整窗翻译开始：%s（hwnd=%s）", title or "(无标题)", hwnd)

        reader = self._ensure_reader()
        reader.show(title=title, origin="正在读取窗口文字…", translated="", loading=True)

        threading.Thread(
            target=self._window_worker, args=(hwnd,), daemon=True, name="window",
        ).start()

    def _window_worker(self, hwnd: int) -> None:
        """后台线程：取字 → 判语言 → 翻译 → 递回主线程。"""
        conf = self.cfg.get("window") or {}
        try:
            got = window_text.collect(
                hwnd,
                max_chars=int(conf.get("max_chars", 8000)),
                timeout=float(conf.get("timeout_sec", 4.0)),
            )
        except Exception as e:
            logging.exception("整窗取字失败")
            self.events.put({"kind": "window_error", "msg": f"读窗口文字失败：{e}"})
            return

        if not got.ok:
            self.events.put({
                "kind": "window_error",
                "msg": "这个窗口读不到文字（自绘界面、游戏、部分 Java 程序没有 UIA 文本），换个窗口试试",
            })
            return

        text = got.text
        src = detect_lang(text)
        target = self.cfg.get("target_lang", "zh-CN")
        # 原文已经是目标语言时自动换个方向：翻成中文的页面再翻成中文毫无意义
        if src == target:
            target = "en" if str(src).startswith("zh") else "zh-CN"

        notice = "窗口文字太多，只翻了前 %s 字" % len(text) if got.truncated else ""
        self.events.put({
            "kind": "window_ready", "title": got.title or window_text.window_title(hwnd),
            "origin": text, "target": target, "src": src, "notice": notice,
        })

        try:
            result, used_fallback = translate_with_fallback(
                self.engine, self.compare_engine, text, target,
            )
        except Exception as e:
            from translator import TranslationError

            msg = str(e) if isinstance(e, TranslationError) else f"翻译失败：{e}"
            logging.warning("整窗翻译失败：%s", msg)
            self.events.put({"kind": "window_error", "msg": msg})
            return

        self.events.put({
            "kind": "window_done", "result": result, "fallback": used_fallback,
        })

    def _refresh_window(self) -> None:
        """侧栏上的「重新取字」：目标窗口还是上次那个，重新读一遍。"""
        if self._last_window_hwnd:
            self._start_window(self._last_window_hwnd)

    def _on_reader_closed(self) -> None:
        logging.info("整窗翻译侧栏已收起")

    def _on_window_ready(self, ev: dict) -> None:
        reader = self._ensure_reader()
        reader.show(
            title=ev.get("title", ""),
            origin=ev.get("origin", ""),
            translated="",
            target_lang=ev.get("target", "zh-CN"),
            source_lang=ev.get("src", "auto"),
            notice=ev.get("notice", ""),
            loading=True,
        )

    def _on_window_done(self, ev: dict) -> None:
        result = ev["result"]
        reader = self._ensure_reader()
        notice = ""
        if ev.get("fallback"):
            notice = f"主引擎失败，已用 {result.engine or '备用引擎'} 兜底"
        reader.update_result(result.text or "", engine=result.engine or "", notice=notice)
        logging.info(
            "整窗翻译完成 engine=%s %sms %s字 -> %s",
            result.engine or "?", result.elapsed_ms, len(result.text or ""), result.target_lang,
        )

    def _on_window_error(self, ev: dict) -> None:
        msg = (ev.get("msg") or "整窗翻译失败").strip()
        if self.reader is not None and self.reader.win is not None:
            try:
                if self.reader.win.winfo_exists():
                    self.reader.update_result("", notice=msg)
                    return
            except tk.TclError:
                pass
        x, y = self.root.winfo_pointerxy()
        self.popup.show("", self.cfg.get("target_lang", "zh-CN"), (x, y), error=msg)

    # ------------------------------------------------------------ 检查更新

    def _start_update_check(self, manual: bool = False) -> None:
        """起一个后台线程问 GitHub。断网/被墙都只是"没查到"，绝不打扰使用。"""
        if self._checking_update:
            return
        self._checking_update = True
        threading.Thread(
            target=self._update_worker, args=(manual,), daemon=True, name="update",
        ).start()

    def _update_worker(self, manual: bool) -> None:
        info = None
        try:
            info = updates.check(__version__, timeout=6.0)
        except Exception:
            # updates.check 本身吞所有异常，这里再兜一层：更新检查永远不许崩
            logging.info("检查更新出现意外异常", exc_info=True)
        self.events.put({"kind": "update_checked", "info": info, "manual": manual})

    def _on_update_checked(self, ev: dict) -> None:
        self._checking_update = False
        info = ev.get("info")
        manual = bool(ev.get("manual"))
        self._update_info = info

        if self.tray is not None:
            try:
                self.tray.update_menu()
            except Exception:
                pass

        if info is None:
            if manual:
                x, y = self.root.winfo_pointerxy()
                self.popup.show(
                    "", self.cfg.get("target_lang", "zh-CN"), (x, y),
                    notice=f"当前已是最新版本 {__version__}（查不到发布页时会这样显示）",
                )
            return

        logging.info("发现新版本 %s（当前 %s）", info.version, __version__)
        if manual:
            x, y = self.root.winfo_pointerxy()
            self.popup.show(
                "", self.cfg.get("target_lang", "zh-CN"), (x, y),
                notice=f"发现新版本 {info.version}：点托盘菜单里的那一项去下载",
            )
            return
        if self.tray is not None:
            msg = f"当前 {__version__}，新版 {info.version}"
            if info.notes:
                msg += f"\n{info.notes}"
            try:
                self.tray.notify(msg, title=f"{APP_TITLE} 有新版本")
            except Exception:
                logging.info("新版本气泡没弹出来", exc_info=True)

    def _update_menu_text(self, item=None) -> str:
        return update_menu_label(self._update_info, self._checking_update)

    def _on_update_menu(self) -> None:
        """托盘线程里跑：有新版就开浏览器，没有就查一次。"""
        info = self._update_info
        if info is not None:
            url = info.url or updates.RELEASES_PAGE
            logging.info("打开发布页：%s", url)
            try:
                webbrowser.open(url)
            except Exception:
                logging.info("打开浏览器失败", exc_info=True)
            return
        self._start_update_check(manual=True)

    # ------------------------------------------------------------ OCR 语言包

    def _offer_ocr_language_pack(self) -> None:
        """缺语言包时不止给一句话，直接提供"打开系统语言设置"的按钮。"""
        from tkinter import messagebox

        detail = ocr.summary()
        if not messagebox.askyesno(
            "缺少 OCR 语言包",
            f"{ocr.MISSING_HINT}\n\n当前状态：{detail}\n\n现在就打开「语言设置」吗？",
            parent=self.root,
        ):
            return
        if not ocr.open_language_settings():
            messagebox.showinfo(
                "没能打开设置页",
                "请手动打开：设置 → 时间和语言 → 语言 → 中文/英文 → 语言功能",
                parent=self.root,
            )

    # ------------------------------------------------------------ 结果回填（主线程）

    def _on_empty(self, ev: dict) -> None:
        rid = ev["rid"]
        pending = self._pending.pop(rid, None)
        err = (ev.get("err") or "").strip()
        logging.info("取词为空 rid=%s err=%s", rid, err or "(无)")

        # 截图那条路是先弹加载态再识别，空了不能"一藏了之"——
        # 用户刚框完一块区域，屏幕上什么都没发生，只会以为程序卡了
        if pending is not None and pending.get("source") == "ocr":
            msg = err or "框选的区域里没认出文字：把文字框完整些、少带背景，再试一次"
            self.popup.show("", pending["target"], pending["anchor"], error=msg, rid=rid)
            return

        # 只有当前面的请求确实是"我们这次"才隐藏，别误关别人的窗
        if self.popup.request_id == rid and self.popup.visible:
            self.popup.hide()
            return

        # 热键是用户的明确指令，取不到词必须回一句，
        # 否则用户分不清是快捷键没生效，还是根本没选中文字。
        # 顺带点名当前程序：Electron 应用（豆包、VS Code、Discord 这类）
        # 是最常失败的，说出来比"没取到文字"有用得多。
        if pending is not None and pending.get("instant"):
            proc = (ev.get("proc") or "").strip()
            where = f"在 {proc} 里" if proc else ""
            if err and self.cfg.get("ui", {}).get("show_error_detail", True):
                msg = f"取词失败：{err}"
                if proc:
                    msg += f"（{proc}）"
            else:
                msg = f"{where}没取到选中的文字：先选中文字，把鼠标停在这段文字上，再按热键"
            self.popup.show("", pending["target"], pending["anchor"], error=msg, rid=rid)

    def _on_grabbed(self, ev: dict) -> None:
        rid = ev["rid"]
        pending = self._pending.get(rid)
        if pending is None:
            return

        text = ev["text"]
        now = time.monotonic()
        logging.info("取词成功 rid=%s method=%s len=%s", rid, ev.get("method"), len(text))

        # 去重：拖选释放后鼠标再动一下，会重复触发同一段文字
        dedupe = self.cfg["trigger"].get("dedupe_ms", 600) / 1000.0
        if (not pending["instant"] and self._last_text == text
                and now - self._last_text_time < dedupe):
            return
        self._last_text, self._last_text_time = text, now
        pending["text"] = text   # 结果回填时要用，不能依赖全局 _last_text

        src = detect_lang(text)

        if pending["instant"] and self.popup.request_id == rid:
            self.popup.update_origin(rid, text, pending["target"], src)
        else:
            self.popup.show(
                text, pending["target"], pending["anchor"],
                loading=True, source_lang=src, rid=rid,
            )

    def _on_speech_ready(self, ok: bool) -> None:
        """朗读线程在后台初始化完（可能在别的线程），转给主循环去改界面。"""
        self.events.put({"kind": "speech_ready", "ok": ok})

    def _sync_speech_buttons(self) -> None:
        """关掉朗读时把喇叭收起来；重新打开且 SAPI 可用再放出来。"""
        ok = self.speaker.available and speech.enabled(self.cfg.get("speech"))
        self.popup.set_speech_available(ok)

    def _speak_text(self, text: str, lang: str = "") -> None:
        """浮窗上的喇叭：同一段再点一次就停，换一段就念新的。"""
        text = (text or "").strip()
        if not text:
            return
        cfg = self.cfg.get("speech") or {}
        if not speech.enabled(cfg):
            logging.info("朗读已关闭，忽略这次请求")
            return
        if self.speaker.current and speech.clip_text(text) == self.speaker.current:
            self.speaker.stop()
            logging.info("停止朗读")
            return
        self.speaker.say(text, lang)
        logging.info("朗读 %s 字 · lang=%s", len(text), lang or "auto")

    def _on_done(self, ev: dict) -> None:
        rid = ev["rid"]
        pending = self._pending.pop(rid, None)
        if pending is None:
            return

        result = ev["result"]
        # 源语言和目标语言相同时，引擎是按"原样返回"处理的。
        # 如果不解释一句，用户看到译文和原文一模一样，会以为程序坏了。
        notices: list[str] = []
        if ev.get("fallback"):
            notices.append(f"主引擎失败，已用 {result.engine or '备用引擎'} 兜底")
        if result.source_lang == result.target_lang:
            from langs import lang_name

            notices.append(f"原文已经是{lang_name(result.target_lang)}，无需翻译")
        notice = " · ".join(notices)

        self.popup.update_in_place(
            rid, pending["target"], pending.get("text", ""), result=result, notice=notice,
        )

        # 一行把"这次谁翻的、多慢、翻成什么语言"记全：以后用户说"刚才很慢"
        # 或者"翻出来是错的"，翻日志就能直接看到，不用再猜
        logging.info(
            "完成 rid=%s engine=%s %sms %s字 -> %s",
            rid, result.engine or "?", result.elapsed_ms,
            len(result.text or ""), result.target_lang,
        )

        self._record_history(pending, result)

        # 自动朗读：只读译文，不读搜索结果（代码念出来没意义，还吵）
        if pending.get("action") != "search" and speech.auto_read(self.cfg.get("speech")):
            target = result.text or ""
            if target.strip():
                try:
                    self.speaker.say(target, result.target_lang)
                except Exception:
                    logging.exception("自动朗读失败")

    def _on_compare(self, ev: dict) -> None:
        """第二个引擎的结果到了。浮窗自己判断 rid 是否还是当前那次。"""
        try:
            self.popup.show_compare(ev["rid"], ev["result"])
            logging.info("对照结果已填入：%s", getattr(ev["result"], "engine", ""))
        except Exception:
            logging.exception("填充对照结果失败")

    def _record_history(self, pending: dict, result) -> None:
        """成功出结果时才落一条历史。

        写历史永远不能影响翻译本身——所以这里整体吞异常。
        译不出东西（空结果）也不记，否则历史上全是空气。
        """
        text = (result.text or "").strip()
        if not text:
            return
        try:
            hist.append(hist.make_entry(
                pending.get("text", ""),
                translated=text,
                target_lang=result.target_lang,
                source_lang=result.source_lang,
                engine=result.engine,
                kind="search" if pending.get("action") == "search" else "translate",
                elapsed_ms=result.elapsed_ms,
            ))
        except Exception:
            logging.exception("写翻译历史失败")

    def _on_error(self, ev: dict) -> None:
        rid = ev["rid"]
        pending = self._pending.pop(rid, None)
        if pending is None:
            return
        msg = (ev.get("msg") or "翻译失败").strip()
        logging.warning("翻译失败 rid=%s: %s", rid, msg)

        if self.popup.request_id == rid and self.popup.visible:
            self.popup.update_in_place(
                rid, pending["target"], pending.get("text", ""), error=msg,
            )
            return

        # 浮窗可能已经被关掉了。翻译失败不能静默，重新给一次反馈。
        self.popup.show(
            pending.get("text", ""), pending["target"], pending["anchor"],
            error=msg, rid=rid,
        )

    # ------------------------------------------------------------ 设置

    def _open_settings(self) -> None:
        if self.settings_win is not None:
            try:
                if self.settings_win.win.winfo_exists():
                    self.settings_win.focus()
                    return
            except tk.TclError:
                pass

        from settings import SettingsWindow

        self.suspended = True
        try:
            self.settings_win = SettingsWindow(
                self.root, self.cfg, CONFIG_PATH,
                on_saved=self._on_settings_saved,
                on_closed=self._on_settings_closed,
                on_record_state=self._suspend_hotkeys,
            )
        except Exception:
            self.suspended = False
            logging.exception("打开设置窗口失败")

    def _on_settings_saved(self, new_cfg: dict) -> None:
        """设置保存后立即生效，不用重启。"""
        from capturer import SelectionCapturer

        logging.info("应用新设置")
        self.cfg = new_cfg
        try:
            self.engine = build_engine(self.cfg)
        except Exception:
            logging.exception("重建引擎失败")
        try:
            self.compare_engine = build_compare_engine(self.cfg)
        except Exception:
            logging.exception("重建对照引擎失败")
        try:
            self.capturer = SelectionCapturer(self.cfg)
        except Exception:
            logging.exception("重建取词器失败")

        try:
            self.popup.refresh_theme(self.cfg)
        except Exception:
            logging.exception("刷新浮窗主题失败")

        # 侧栏的配色/字号跟着配置走：直接销毁，下次打开按新配置重建
        if self.reader is not None:
            try:
                self.reader.destroy()
            except Exception:
                logging.info("重建整窗翻译侧栏失败", exc_info=True)
            self.reader = None

        # 快捷键改了就当场换掉监听，不用重启（旧组合已经注册过，不换就是"改了没反应"）
        self._reregister_hotkeys()

        self._last_text = None
        x, y = self.root.winfo_pointerxy()
        self.popup.show(
            "", self.cfg.get("target_lang", "zh-CN"), (x, y), notice="设置已保存",
        )

    def _on_settings_closed(self) -> None:
        self.settings_win = None
        # 历史窗口可能还开着，别把划词触发提前恢复
        self.suspended = self.history_win is not None

    # ------------------------------------------------------------ 历史

    def _open_history(self) -> None:
        """托盘「翻译历史…」。与设置窗口一样，打开期间暂停划词触发。"""
        if self.history_win is not None:
            try:
                if self.history_win.win.winfo_exists():
                    self.history_win.win.deiconify()
                    self.history_win.win.lift()
                    self.history_win.win.focus_force()
                    return
            except tk.TclError:
                pass

        from history_window import HistoryWindow

        self.suspended = True
        try:
            self.history_win = HistoryWindow(
                self.root, self.cfg,
                on_replay=self._replay_history,
                on_closed=self._on_history_closed,
            )
        except Exception:
            self.suspended = False
            logging.exception("打开翻译历史失败")

    def _on_history_closed(self) -> None:
        self.history_win = None
        self.suspended = self.settings_win is not None

    def _replay_history(self, entry: dict) -> None:
        """双击历史行：把当时那条结果原样重新弹一遍。

        走的是 popup.show(..., result=...)，和正常翻译共用渲染路径，
        所以复制、主题、自动收起的行为完全一致。
        """
        try:
            x, y = self.root.winfo_pointerxy()
            result = Result(
                text=entry.get("dst", ""),
                target_lang=entry.get("tgt_lang") or "zh-CN",
                source_lang=entry.get("src_lang") or "auto",
                engine=entry.get("engine", ""),
                elapsed_ms=int(entry.get("ms", 0) or 0),
            )
            self.popup.show(
                entry.get("src", ""), result.target_lang, (x, y),
                result=result, source_lang=result.source_lang, notice="来自历史记录",
            )
        except Exception:
            logging.exception("重新显示历史记录失败")

    def _toggle_pause(self) -> None:
        self.paused = not self.paused
        logging.info("划词已%s", "暂停" if self.paused else "恢复")
        if self.tray is not None:
            try:
                self.tray.update_menu()
            except Exception:
                pass
        if self.paused and self.popup.visible:
            self.popup.hide()

    # ------------------------------------------------------------ 托盘

    def _make_icon(self, size: int = 64):
        """运行时现画图标，省得打包时还要带资源文件。"""
        from PIL import Image, ImageDraw, ImageFont

        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle(
            [1, 1, size - 2, size - 2], radius=int(size * 0.24),
            fill=(47, 111, 235, 255),
        )

        font = None
        for path in (
            r"C:\Windows\Fonts\msyhbd.ttc",
            r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\simhei.ttf",
        ):
            try:
                font = ImageFont.truetype(path, int(size * 0.62))
                break
            except Exception:
                continue

        if font is not None:
            d.text((size / 2, size / 2 - 1), "译", font=font, fill=(255, 255, 255, 255),
                   anchor="mm")
        else:
            # 没有中文字体时退化成两个箭头，仍能认出来
            d.line([(size * 0.25, size * 0.42), (size * 0.75, size * 0.42)],
                   fill="white", width=int(size * 0.09))
            d.line([(size * 0.25, size * 0.62), (size * 0.75, size * 0.62)],
                   fill="white", width=int(size * 0.09))
        return img

    def start_tray(self) -> None:
        if not (self.cfg.get("ui", {}) or {}).get("tray", True):
            return
        try:
            import pystray
        except Exception as e:
            logging.warning("托盘不可用（%s），程序仍在后台运行", e)
            return

        try:
            image = self._make_icon()
        except Exception:
            logging.exception("生成托盘图标失败")
            image = None

        menu = pystray.Menu(
            pystray.MenuItem(
                "打开设置…", lambda *a: self.events.put({"kind": "settings"}), default=True,
            ),
            pystray.MenuItem(
                lambda item: "恢复划词" if self.paused else "暂停划词",
                lambda *a: self.events.put({"kind": "toggle_pause"}),
            ),
            pystray.MenuItem("打开配置目录", lambda *a: self._open_config_dir()),
            pystray.MenuItem("整窗翻译…", lambda *a: self.events.put({"kind": "window"})),
            pystray.MenuItem("截图翻译…", lambda *a: self.events.put({"kind": "ocr"})),
            pystray.MenuItem("翻译历史…", lambda *a: self.events.put({"kind": "history"})),
            pystray.MenuItem(self._update_menu_text, lambda *a: self._on_update_menu()),
            pystray.MenuItem("打开日志目录", lambda *a: self._open_log_dir()),
            pystray.MenuItem(f"关于 {APP_TITLE}…", lambda *a: self._about()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", lambda *a: self.events.put({"kind": "quit"}))
        )

        try:
            self.tray = pystray.Icon("doubao_translator", image, APP_TITLE, menu)
            threading.Thread(target=self.tray.run, daemon=True, name="tray").start()
        except Exception:
            logging.exception("启动托盘失败")
            self.tray = None

    def _open_config_dir(self) -> None:
        try:
            os.startfile(BASE_DIR)
        except Exception:
            pass

    def _open_log_dir(self) -> None:
        try:
            os.startfile(STATE_DIR)
        except Exception:
            pass

    def _notify_updated(self) -> None:
        """升级后第一次启动，用托盘气泡说一句这版多了什么。

        只弹一次：sync_last_version() 已经把新版本号写进 config 了，
        下次启动返回值是空串，这里根本不会被排进 after。
        """
        old = self._updated_from
        what = changelog.highlights(__version__)
        logging.info("升级提示：%s → %s（%s）", old, __version__, what or "无亮点登记")
        icon = self.tray
        if icon is None:
            return
        msg = f"{what}（从 {old} 升级）" if what else f"从 {old} 升级，暂无版本说明"
        try:
            icon.notify(msg, title=f"{APP_TITLE} 已更新到 {__version__}")
        except Exception:
            # 气泡弹不出来不影响使用（系统通知被关了、专注助手开着都会这样）
            logging.warning("升级气泡没弹出来", exc_info=True)

    def _about(self) -> None:
        """版本信息一次性交代清楚：用户报问题时这三行就够了。"""
        from tkinter import messagebox

        cfg_path = CONFIG_PATH
        lines = [
            f"{APP_TITLE} {__version__}",
        ]
        what = changelog.bullets(__version__, limit=5)
        if what:
            lines += ["本版新增："] + [f"  · {b}" for b in what]
        lines += [
            "",
            f"程序目录：{BASE_DIR}",
            f"配置：{cfg_path}",
            f"日志：{LOG_PATH}",
            f"运行方式：{'打包 exe' if getattr(sys, 'frozen', False) else '源码'}（Python {sys.version.split()[0]}）",
        ]
        try:
            messagebox.showinfo(f"关于 {APP_TITLE}", "\n".join(lines), parent=self.root)
        except Exception:
            logging.exception("显示关于窗口失败")

    # ------------------------------------------------------------ 维护

    def _refresh_rect(self) -> None:
        self._popup_visible = self.popup.visible
        if self.popup.visible and self.popup.win is not None:
            try:
                x0 = self.popup.win.winfo_rootx()
                y0 = self.popup.win.winfo_rooty()
                self._rect = (x0, y0, x0 + self.popup.win.winfo_width(),
                              y0 + self.popup.win.winfo_height())
            except Exception:
                self._rect = (0, 0, 0, 0)

        # 侧栏的矩形也缓存一份：监听线程要判断鼠标是不是压在我们自己的窗口上
        self._reader_rect = (0, 0, 0, 0)
        if self.reader is not None and self.reader.win is not None:
            try:
                if self.reader.win.winfo_exists() and self.reader.win.winfo_ismapped():
                    x0 = self.reader.win.winfo_rootx()
                    y0 = self.reader.win.winfo_rooty()
                    self._reader_rect = (
                        x0, y0, x0 + self.reader.win.winfo_width(),
                        y0 + self.reader.win.winfo_height(),
                    )
            except Exception:
                self._reader_rect = (0, 0, 0, 0)

    def _reload(self) -> None:
        from capturer import SelectionCapturer

        logging.info("重载配置")
        self.cfg = load_config()
        try:
            self.engine = build_engine(self.cfg)
            self.compare_engine = build_compare_engine(self.cfg)
            self.capturer = SelectionCapturer(self.cfg)
            self.popup.refresh_theme(self.cfg)
            self._sync_speech_buttons()
            self._reregister_hotkeys()
            ok = True
            msg = "配置已重载"
        except Exception as e:
            ok = False
            msg = f"配置重载失败：{e}"
        x, y = self.root.winfo_pointerxy()
        self.popup.show(
            "", self.cfg.get("target_lang", "zh-CN"), (x, y),
            notice=msg, error="" if ok else msg,
        )

    def _shutdown(self) -> None:
        logging.info("退出")
        self._running = False
        for l in self._listeners:
            try:
                l.stop()
            except Exception:
                pass
        if self._hotkey_obj is not None:
            try:
                self._hotkey_obj.stop()
            except Exception:
                pass
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:
                pass
        self.executor.shutdown(wait=False, cancel_futures=True)
        try:
            self.speaker.shutdown()
        except Exception:
            pass
        # 有这个收尾行，日志里才分得清"自己退的"和"被任务管理器杀的"
        logging.info("正常退出 pid=%s", os.getpid())
        try:
            self.root.quit()
        except Exception:
            pass

    # ------------------------------------------------------------ 主循环

    def _poll(self) -> None:
        # 防重入：popup 排尺寸时会调 root.update()，主循环可能被再次触发
        if self._polling:
            return
        self._polling = True
        try:
            deadline = time.monotonic() + 0.028   # 这一轮最多干 28ms，别饿死 UI
            while time.monotonic() < deadline:
                try:
                    ev = self.events.get_nowait()
                except queue.Empty:
                    break

                due = ev.get("due")
                if due is not None and due > time.monotonic():
                    # 还没到点的（比如拖选后的 debounce），排个定时再来
                    delay = int((due - time.monotonic()) * 1000)
                    self.root.after(max(1, delay), functools.partial(self._handle, ev))
                    continue

                try:
                    self._handle(ev)
                except Exception:
                    logging.exception("处理事件失败：%s", ev.get("kind"))
        finally:
            self._polling = False

        self._refresh_rect()
        if self._running:
            self.root.after(30, self._poll)

    def _on_tk_crash(self, exc_type, exc, tb) -> None:
        # 签名由 tkinter 决定，不能省参数；这里不做任何恢复，写完日志继续跑
        report_crash(exc_type, exc, tb, "界面回调")

    def run(self, open_settings_first: bool = False, open_history_first: bool = False,
            updated_from: str = "") -> None:
        self._updated_from = updated_from
        self.start_listeners()
        self.start_tray()
        # tkinter 回调里抛的异常默认只往 stderr 打（打包后是 None，等于吞掉）
        self.root.report_callback_exception = self._on_tk_crash
        self.root.after(30, self._poll)
        if updated_from:
            # 托盘图标是另起线程 run 的，立刻 notify 会被丢弃（图标还没注册进任务栏），
            # 等两秒半，用户也来得及看到右下角冒出来
            self.root.after(2500, self._notify_updated)
        # 启动时的静默检查：等 6 秒，让托盘、热键、浮窗先就位；
        # 结果只进菜单文案，不弹窗（国内直连 GitHub 大概率失败）
        if (self.cfg.get("update") or {}).get("check_on_start", True):
            self.root.after(6000, lambda: self._start_update_check(manual=False))
        if open_settings_first:
            self.root.after(250, self._open_settings)
        if open_history_first:
            self.root.after(250, self._open_history)
        try:
            self.root.mainloop()
        finally:
            try:
                self.root.destroy()
            except Exception:
                pass


# --------------------------------------------------------------------------


def setup_logging() -> None:
    handlers = []
    try:
        # 日志只增不减会把磁盘写满（一次 Electron 取词失败就能写上千字符），
        # 512KB × 3 份够追溯当天问题，又不会无限涨
        from logging.handlers import RotatingFileHandler

        handlers.append(
            RotatingFileHandler(
                LOG_PATH, maxBytes=512 * 1024, backupCount=3, encoding="utf-8"
            )
        )
    except Exception:
        pass

    # exe 打包成无控制台版本时 stderr 可能是 None，不能直接挂上去
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers or [logging.NullHandler()],
    )
    # 日志首行固定记版本和运行方式：用户发来的日志一眼能看出装的是哪版、跑的哪种形态
    logging.info(
        "%s %s 启动 · %s · Python %s · %s",
        APP_TITLE,
        __version__,
        "打包 exe" if getattr(sys, "frozen", False) else "源码运行",
        sys.version.split()[0],
        BASE_DIR,
    )
    # 记 pid：正常退出会写一行"正常退出 pid="，任务管理器杀掉则没有。
    # 有了这两个锚点，"上次是被杀还是自己退的"就不用再猜。
    logging.info("pid %s", os.getpid())


def run_selftest() -> int:
    """
    `--selftest` 自检：不建窗口、不挂钩子，只检查打包后的运行环境是否完整。

    打包成 exe 之后，任何动态导入（pynput 的 win32 后端、comtypes 生成的
    UIAutomationClient）都可能悄悄缺件，而在真实划词时才发现就太晚了。
    这个模式把结果写到 selftest.log，方便排查。
    """
    lines: list[str] = []

    def rec(msg: str) -> None:
        lines.append(msg)

    rec(f"glint    : {APP_TITLE} {__version__}")
    rec(f"python   : {sys.version.split()[0]}")
    rec(f"frozen   : {getattr(sys, 'frozen', False)}")
    rec(f"base_dir : {BASE_DIR}")
    rec(f"state_dir: {STATE_DIR}")
    rec(f"config   : {'存在' if os.path.exists(CONFIG_PATH) else '缺失'}")
    rec("")

    for mod in ("pynput", "uiautomation", "comtypes", "PIL", "pystray"):
        try:
            m = __import__(mod)
            rec(f"import {mod:<14} ok  {getattr(m, '__version__', '')}")
        except Exception as e:
            rec(f"import {mod:<14} FAIL  {e}")

    rec("")
    try:
        import startup

        rec(f"startup cmd : {startup.target_command()}")
        rec(f"autostart   : {'已开启' if startup.is_enabled() else '未开启'}")
    except Exception as e:
        rec(f"startup     : FAIL {e}")

    rec("")
    try:
        import uiautomation as auto

        auto.UIAutomationInitializerInThread()
        root = auto.GetRootControl()
        kids = root.GetChildren()
        rec(f"uia root children : {len(kids)}")
        if kids:
            rec(f"uia sample        : {kids[0].Name!r} ({kids[0].ClassName})")
        rec("uia               : OK")
    except Exception as e:
        rec(f"uia               : FAIL {e}")

    rec("")
    try:
        from hotkeys import parse_combo

        cfg = load_config()
        for key, combo in (cfg.get("hotkeys") or {}).items():
            if key.startswith("_") or not isinstance(combo, str) or not combo.strip():
                continue
            try:
                mods, vk = parse_combo(combo)
                rec(f"hotkey {key:<8} {combo:<20} vk={vk} 修饰键={sorted(mods)}")
            except Exception as e:
                rec(f"hotkey {key:<8} {combo:<20} 解析失败：{e}")

        # 进程内实测一次：模拟按键能否真的被自己的热键识别
        hits: list[int] = []
        from hotkeys import HotkeyListener

        listener = HotkeyListener({"<ctrl>+<alt>+t": lambda: hits.append(1)})
        listener.start()
        time.sleep(1.2)
        from pynput import keyboard as _kb

        ctl = _kb.Controller()
        ctl.press(_kb.Key.ctrl)
        ctl.press(_kb.Key.alt)
        ctl.press("t")
        time.sleep(0.06)
        ctl.release("t")
        ctl.release(_kb.Key.alt)
        ctl.release(_kb.Key.ctrl)
        time.sleep(1.2)
        listener.stop()
        rec(f"hotkey 实测       : {'命中' if hits else '未命中'}")
    except Exception as e:
        rec(f"hotkey            : FAIL {e}")

    rec("")
    try:
        engine = build_engine(load_config())
        rec(f"engine            : {engine.name} 构造成功")
    except Exception as e:
        rec(f"engine            : FAIL {e}")

    rec("")
    try:
        import history as _hist

        import history_window  # noqa: F401  打包漏了会在这里先炸，不用等点开菜单

        rec(
            f"history           : {_hist.count()} 条 / 收藏 {len(_hist.favorites())} 条"
            f"（{_hist.HISTORY_PATH}）"
        )
    except Exception as e:
        rec(f"history           : FAIL {e}")

    rec("")
    try:
        # 朗读走系统 SAPI：这里只枚举音色，不真出声（自检不该突然响起来）
        voices = speech.list_voices()
        if voices:
            rec(f"speech            : {len(voices)} 个音色 · {voices[0]}")
            if len(voices) > 1:
                rec(f"                    {voices[1]}")
        else:
            rec("speech            : 没找到系统音色（朗读会不可用）")
    except Exception as e:
        rec(f"speech            : FAIL {e}")

    rec("")
    try:
        # OCR 依赖系统语言包：没有包时程序照跑，只是"截图翻译"会提示装语言包
        tags = ocr.languages()
        if tags:
            rec(f"ocr               : {len(tags)} 种语言 · {tags[0]}"
                f"（默认用 {ocr.preferred_language()}）")
            try:
                from PIL import Image, ImageDraw, ImageFont

                probe = Image.new("RGB", (420, 70), "white")
                ImageDraw.Draw(probe).text((8, 8), f"Glint OCR {__version__}", fill="black",
                                           font=ImageFont.load_default(28))
                got = ocr.read_text(probe, ocr.preferred_language())
                rec(f"ocr 实测          : {got!r}")
            except Exception as e:
                rec(f"ocr 实测          : FAIL {e}")
        else:
            rec("ocr               : 没有语言包（截图翻译会提示安装，其余功能不受影响）")
    except Exception as e:
        rec(f"ocr               : FAIL {e}")

    rec("")
    try:
        import dictionary
        import reader_window  # noqa: F401
        import updates
        import window_text

        cfg_now = load_config()
        eng = cfg_now.get("engine") or {}
        on = [n for n in ("mymemory", "baidu", "deepl", "youdao", "caiyun", "openai")
              if n in eng]
        rec(f"engines           : {len(on)} 种可配 · 当前 {eng.get('name')}")
        rec(f"dictionary        : {'开启' if eng.get('dictionary', True) else '关闭'}"
            f"（{dictionary.ENDPOINT}）")
        rec(f"window translate  : 就绪 · 单次最多 {window_text.MAX_NODES} 个控件"
            f" / 文档正文优先（{window_text.MAIN_MIN_CHARS}+ 字的编辑框同理）")
        rec(f"update check      : "
            f"{'开机检查' if (cfg_now.get('update') or {}).get('check_on_start', True) else '不检查'}"
            f" · 当前 {__version__}")
        rec(f"ocr 语言包        : {ocr.summary()}")
    except Exception as e:
        rec(f"新模块            : FAIL {e}")

    text = "\n".join(lines)
    out = os.path.join(BASE_DIR, "selftest.log")
    try:
        with open(out, "w", encoding="utf-8") as f:
            f.write(text)
    except Exception as e:
        print(f"写 selftest.log 失败：{e}")
    print(text)
    logging.info("自检完成")
    return 0


def main() -> int:
    set_dpi_awareness()
    # 先配日志，再碰 comtypes：它初始化时会打印缓存目录，日志早点就位才看得见
    setup_logging()
    setup_comtypes_cache()
    install_crash_hooks()

    if "--version" in sys.argv or "-V" in sys.argv:
        print(f"{APP_TITLE} {__version__}")
        # 打包成无控制台 exe 时 stdout 没人看，弹个框才看得见
        if getattr(sys, "frozen", False):
            try:
                from tkinter import messagebox

                root = tk.Tk()
                root.withdraw()
                messagebox.showinfo(f"关于 {APP_TITLE}", f"{APP_TITLE} {__version__}")
                root.destroy()
            except Exception:
                pass
        return 0

    if "--selftest" in sys.argv:
        return run_selftest()

    ensure_config()

    # exe 被挪过位置时，把自启注册表里的路径跟着改掉，免得开机启动一个不存在的文件
    try:
        import startup
        startup.sync_path()
    except Exception:
        logging.exception("同步开机自启路径失败")

    if not single_instance():
        logging.info("已有实例在运行")
        try:
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            messagebox.showinfo(APP_TITLE, "程序已经在运行了。\n看屏幕右下角的托盘图标即可。")
            root.destroy()
        except Exception:
            pass
        return 1

    try:
        app = App()
    except Exception as e:
        logging.exception("初始化失败")
        try:
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror(APP_TITLE, f"初始化失败：\n{e}")
            root.destroy()
        except Exception:
            pass
        return 1

    cfg = app.cfg
    updated_from = sync_last_version(cfg)
    if not getattr(sys, "frozen", False):
        print(f"{APP_TITLE} {__version__} 已启动（托盘运行，按 Ctrl+Alt+Q 退出）")
        print(f"  默认目标语言：{cfg.get('target_lang')}")
        for k, v in (cfg.get("hotkeys") or {}).items():
            if not k.startswith("_"):
                print(f"  {k:>9}  {v}")

    app.run(
        open_settings_first="--settings" in sys.argv,
        open_history_first="--history" in sys.argv,
        updated_from=updated_from,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
