# -*- coding: utf-8 -*-
"""
取词层
======
桌面程序拿不到"别的程序里选中的文字"——操作系统没有给这个能力。
所以只有两条路：

    1) UI Automation（UIA）
       通过 TextPattern.GetSelection() 直接读控件的选区。
       优点：不碰剪贴板，零副作用，速度快。
       缺点：取决于控件是否实现 TextPattern。
             Chrome/Edge/Office/记事本/大部分现代控件支持；
             老式 Delphi 程序、游戏、部分 Electron 应用不支持。

    2) 模拟 Ctrl+C + 读剪贴板
       优点：几乎在任何能复制的程序里都有效。
       缺点：污染用户剪贴板；某些程序的 Ctrl+C 有别的含义（终端里是中断信号）。

成熟做法是两条都上，按优先级回退。本模块就是这个回退链：

    UIA 命中 → 直接返回
    UIA 未命中 → 快照剪贴板 → 发 Ctrl+C → 轮询剪贴板序列号 → 取文本 → 还原剪贴板

几个必须处理的细节（都是踩过坑才知道的）：
    * 剪贴板序列号（GetClipboardSequenceNumber）比"轮询内容"可靠得多，
      而且序列号没变就说明"其实没有选区"，可以干净地放弃。
    * Ctrl+C 后不能 sleep 固定时长，要用"序列号变化 + 超时"来等，快程序几毫秒就返回。
    * 剪贴板要保存全部格式再还原，否则用户复制的一张图会被我们吃掉。
    * 终端类窗口必须排除，否则 Ctrl+C 会把用户正在跑的程序掐掉。
"""

from __future__ import annotations

import ctypes
import logging
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Optional

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# ---- 函数签名：64 位下不声明 restype，句柄会被截断成 32 位，必挂 ----
user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.restype = wintypes.BOOL
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE
user32.EnumClipboardFormats.argtypes = [wintypes.UINT]
user32.EnumClipboardFormats.restype = wintypes.UINT
user32.GetClipboardSequenceNumber.argtypes = []
user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD

kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HANDLE
kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
kernel32.GlobalUnlock.restype = wintypes.BOOL
kernel32.GlobalSize.argtypes = [wintypes.HANDLE]
kernel32.GlobalSize.restype = ctypes.c_size_t
kernel32.GlobalFree.argtypes = [wintypes.HANDLE]
kernel32.GlobalFree.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

# 这些窗口里的 Ctrl+C 不是"复制"，而是"中断当前进程"
CONSOLE_CLASSES = {
    "consolewindowclass",          # conhost / cmd / powershell
    "cascadia_hosting_window_class",  # Windows Terminal
    "mintty",                      # Git Bash
    "vtwindowclass",
}


# --------------------------------------------------------------------------
# 剪贴板
# --------------------------------------------------------------------------


class Clipboard:
    """用 ctypes 直接操作剪贴板，不引入 pywin32 依赖。"""

    @staticmethod
    def _open(retries: int = 10, delay: float = 0.012) -> bool:
        # 剪贴板是全局独占资源，别的程序正打开着就会失败，必须重试
        for _ in range(retries):
            if user32.OpenClipboard(None):
                return True
            time.sleep(delay)
        return False

    @staticmethod
    def sequence() -> int:
        return int(user32.GetClipboardSequenceNumber())

    @staticmethod
    def read_text() -> Optional[str]:
        if not Clipboard._open():
            return None
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return None
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return None
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()

    @staticmethod
    def write_text(text: str) -> bool:
        if not Clipboard._open():
            return False
        try:
            user32.EmptyClipboard()
            buf = ctypes.create_unicode_buffer(text)
            size = ctypes.sizeof(buf)
            handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
            if not handle:
                return False
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                kernel32.GlobalFree(handle)
                return False
            ctypes.memmove(ptr, buf, size)
            kernel32.GlobalUnlock(handle)
            if not user32.SetClipboardData(CF_UNICODETEXT, handle):
                kernel32.GlobalFree(handle)
                return False
            return True   # 成功后句柄所有权归系统，不能再 Free
        finally:
            user32.CloseClipboard()

    @staticmethod
    def snapshot() -> list[tuple[int, Optional[bytes]]]:
        """
        备份剪贴板上所有"内存型"格式的原始字节。

        CF_BITMAP / CF_PALETTE / CF_ENHMETAFILE 是 GDI 句柄而不是内存块，
        GlobalSize 拿不到长度，这类格式会被跳过（data=None），
        还原时同样跳过——这是已知且可接受的信息损失。
        """
        formats: list[tuple[int, Optional[bytes]]] = []
        if not Clipboard._open():
            return formats
        try:
            fmt = 0
            while True:
                fmt = user32.EnumClipboardFormats(fmt)
                if not fmt:
                    break
                handle = user32.GetClipboardData(fmt)
                data: Optional[bytes] = None
                if handle:
                    size = kernel32.GlobalSize(handle)
                    if size:
                        ptr = kernel32.GlobalLock(handle)
                        if ptr:
                            data = ctypes.string_at(ptr, size)
                            kernel32.GlobalUnlock(handle)
                formats.append((fmt, data))
        finally:
            user32.CloseClipboard()
        return formats

    @staticmethod
    def restore(snapshot: list[tuple[int, Optional[bytes]]]) -> None:
        if not snapshot:
            return
        if not Clipboard._open():
            return
        try:
            user32.EmptyClipboard()
            for fmt, data in snapshot:
                if data is None:
                    continue
                handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
                if not handle:
                    continue
                ptr = kernel32.GlobalLock(handle)
                if not ptr:
                    kernel32.GlobalFree(handle)
                    continue
                ctypes.memmove(ptr, data, len(data))
                kernel32.GlobalUnlock(handle)
                if not user32.SetClipboardData(fmt, handle):
                    kernel32.GlobalFree(handle)
        finally:
            user32.CloseClipboard()


# --------------------------------------------------------------------------
# 窗口 / 进程辅助
# --------------------------------------------------------------------------


def window_under_point(x: int, y: int) -> int:
    return int(user32.WindowFromPoint(wintypes.POINT(int(x), int(y)) ) or 0)


def class_name_of(hwnd: int) -> str:
    if not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def process_name_of(hwnd: int) -> str:
    """取窗口所属进程的可执行文件名（小写），用于按程序名过滤。"""
    if not hwnd:
        return ""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value.rsplit("\\", 1)[-1].lower()
        return ""
    finally:
        kernel32.CloseHandle(handle)


def foreground_title() -> str:
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return "(无)"
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return f"{buf.value!r} [hwnd={hwnd}]"


def modifiers_down() -> bool:
    """Ctrl / Alt / Shift 里是否还有按着的。"""
    for vk in (0x11, 0x12, 0x10):          # VK_CONTROL / VK_MENU / VK_SHIFT
        if user32.GetAsyncKeyState(vk) & 0x8000:
            return True
    return False


# --------------------------------------------------------------------------
# UIA 跳过名单
# --------------------------------------------------------------------------

# 某个程序连续这么多次 UIA 取不到选区，就记成"别走 UIA 了"，
# 之后直接走剪贴板。实测豆包、Discord 这类 Electron 应用永远拿不到
# TextPattern，每次先问一遍 UIA 等于白等，还可能挂在 ControlFromPoint 上。
UIA_FAIL_LIMIT = 3

_uia_fails: dict[str, int] = {}
_uia_skip: set[str] = set()
_uia_lock = threading.Lock()


def note_uia_result(proc: str, ok: bool, limit: int = UIA_FAIL_LIMIT) -> bool:
    """记一次 UIA 成败。返回 True 表示这个进程刚被拉黑。"""
    proc = (proc or "").strip().lower()
    if not proc:
        return False
    with _uia_lock:
        if ok:
            _uia_fails.pop(proc, None)
            _uia_skip.discard(proc)
            return False
        n = _uia_fails.get(proc, 0) + 1
        _uia_fails[proc] = n
        if n >= max(1, int(limit)) and proc not in _uia_skip:
            _uia_skip.add(proc)
            return True
    return False


def uia_skipped(proc: str) -> bool:
    return (proc or "").strip().lower() in _uia_skip


def reset_uia_skip(proc: str = "") -> None:
    """清空跳过名单；传进程名只清那一个（改配置重载、或用户手动重试时用）。"""
    with _uia_lock:
        if proc:
            key = proc.strip().lower()
            _uia_skip.discard(key)
            _uia_fails.pop(key, None)
        else:
            _uia_skip.clear()
            _uia_fails.clear()


# --------------------------------------------------------------------------
# 取词
# --------------------------------------------------------------------------


@dataclass
class GrabResult:
    text: str
    method: str            # "uia" 或 "clipboard"
    elapsed_ms: int = 0


class SelectionCapturer:
    """按配置在 UIA 与剪贴板之间选路。"""

    def __init__(self, cfg: dict):
        cap = cfg.get("capture", {}) or {}
        self.prefer_uia: bool = bool(cap.get("prefer_uia", True))
        self.restore_clipboard: bool = bool(cap.get("restore_clipboard", True))
        self.copy_timeout: float = float(cap.get("copy_timeout_ms", 260)) / 1000.0
        # 整次取词的总超时。UIA 碰上网页/Electron 元素时，单个属性查询就可能挂十几秒，
        # 不设上限会把这个单线程池彻底堵死，后面的划词全部排队。
        self.grab_timeout: float = float(cap.get("grab_timeout_ms", 2500)) / 1000.0
        self.ignore_processes = {p.lower() for p in cap.get("ignore_processes", []) or []}
        # 连续几次 UIA 失败就把这个进程拉黑（改成剪贴板优先）
        self.uia_fail_limit = int(cap.get("uia_fail_limit", UIA_FAIL_LIMIT))

        trig = cfg.get("trigger", {}) or {}
        self.min_chars = int(trig.get("min_chars", 2))
        self.max_chars = int(trig.get("max_chars", 5000))

        # 预加载 UIA，失败降级为纯剪贴板方案
        self._auto = None
        if self.prefer_uia:
            try:
                import uiautomation as auto

                auto.SetGlobalSearchTimeout(1.0)
                self._auto = auto
            except Exception:
                self._auto = None

    # ---------------- 对外主入口 ----------------

    def grab(self, x: int, y: int) -> Optional[GrabResult]:
        """
        带看门狗的取词入口。

        UIA 的 TextPattern 查询在 WebView2 / Electron 这类元素上可能挂住几十秒，
        而取词只跑在一个 worker 线程里——一旦卡住，后面的划词全部排队，
        表现就是"按了热键毫无反应"。这里给整次取词设上限，超时就放弃。
        """
        log = logging.getLogger(__name__)
        box: dict = {}

        def run() -> None:
            try:
                box["r"] = self._grab_now(x, y)
            except Exception as e:      # 取词失败不该拖垮调度
                box["err"] = e

        worker = threading.Thread(target=run, name="grab", daemon=True)
        worker.start()
        worker.join(self.grab_timeout)

        if worker.is_alive():
            log.info("取词超时（%.1fs），放弃 (%s,%s)", self.grab_timeout, x, y)
            return None
        if "err" in box:
            log.error("取词异常：%s", box["err"])
            return None
        return box.get("r")

    def _grab_now(self, x: int, y: int) -> Optional[GrabResult]:
        log = logging.getLogger(__name__)

        t0 = time.monotonic()

        hwnd = window_under_point(x, y)
        cls = class_name_of(hwnd)
        proc = process_name_of(hwnd)
        log.debug("取词 (%s,%s) hwnd=%s cls=%s proc=%s", x, y, hwnd, cls, proc)

        if hwnd:
            if proc in self.ignore_processes:
                log.info("取词跳过：进程 %s 在忽略列表", proc)
                return None
            if cls.lower() in CONSOLE_CLASSES:
                # 终端里没有 UIA 选区可用，且 Ctrl+C 会中断进程，直接放弃
                log.info("取词跳过：终端类窗口 %s", cls)
                return None

        if self._auto is not None and not (proc and uia_skipped(proc)):
            text = self._via_uia(x, y)
            log.debug("UIA 结果：%r", (text or "")[:80])
            if text:
                note_uia_result(proc, True)
                return GrabResult(text=self._clean(text), method="uia",
                                  elapsed_ms=int((time.monotonic() - t0) * 1000))
            if note_uia_result(proc, False, self.uia_fail_limit):
                log.info("UIA 对 %s 连续 %d 次没取到选区，之后直接走剪贴板",
                         proc, self.uia_fail_limit)
            log.info("UIA 没取到选区，改用剪贴板兜底")
        elif proc and uia_skipped(proc):
            log.debug("UIA 对 %s 已跳过，直接走剪贴板", proc)

        text = self._via_clipboard()
        log.debug("剪贴板结果：%r", (text or "")[:80])
        if text:
            return GrabResult(text=self._clean(text), method="clipboard",
                              elapsed_ms=int((time.monotonic() - t0) * 1000))
        return None

    # ---------------- UIA 路 ----------------

    def _via_uia(self, x: int, y: int) -> Optional[str]:
        auto = self._auto
        if auto is None:
            return None
        chain: list[str] = []
        try:
            with auto.UIAutomationInitializerInThread():
                ctrl = auto.ControlFromPoint(x, y)
                # 命中的可能是最内层元素，TextPattern 往往挂在祖先容器上，向上找几层
                for _ in range(8):
                    if ctrl is None:
                        break
                    # Electron 页面的 ClassName 是整串 Tailwind 原子类名，实测单条
                    # 能到上千字符，进日志前砍到 32 字符，否则日志被这类噪音撑爆
                    cls_name = (ctrl.ClassName or "")[:32]
                    chain.append(
                        f"{ctrl.ControlTypeName}({cls_name})" if cls_name else ctrl.ControlTypeName
                    )
                    text = self._selection_of(ctrl)
                    if text:
                        return text
                    ctrl = ctrl.GetParentControl()
        except Exception as e:
            logging.getLogger(__name__).info("UIA 查询异常：%s", e)
            return None
        # 取不到时把命中链记下来：正常是 EditControl/DocumentControl 能给出选区，
        # 如果链里全是 Pane/ToolBar 之类，说明坐标根本没落在文本控件上
        logging.getLogger(__name__).info("UIA 命中链：%s", " <- ".join(chain) or "(空)")
        return None

    def _selection_of(self, ctrl) -> Optional[str]:
        auto = self._auto

        # uiautomation 按控件类型生成不同的类，MenuItemControl / PaneControl 之类
        # 根本没有 GetTextPattern 方法，直接调用只会抛 AttributeError
        if not hasattr(ctrl, "GetTextPattern"):
            return None

        try:
            pattern = ctrl.GetTextPattern()
        except Exception:
            return None
        if pattern is None:
            return None

        try:
            ranges = pattern.GetSelection()
        except Exception:
            return None
        if not ranges:
            return None

        try:
            joined = "\n".join((r.GetText(200) or "") for r in ranges)
        except Exception:
            return None
        joined = joined.strip()
        if not joined:
            return None

        # 没有选区时，某些控件会把整篇文档返回；这种情况视为"没选中"
        try:
            whole = (pattern.GetText(200) or "").strip()
        except Exception:
            whole = ""
        if whole and joined == whole:
            return None
        if len(joined) > self.max_chars * 2:
            return None
        return joined

    # ---------------- 剪贴板路 ----------------

    def _via_clipboard(self) -> Optional[str]:
        from pynput.keyboard import Controller, Key   # 延迟导入，减少启动负担

        # 热键是在"按下的那一刻"触发的，此时用户的 Ctrl / Alt 还压着。
        # 这时候我们发的 Ctrl+C 会叠加成 Ctrl+Alt+C（或 AltGr+C），
        # 绝大多数程序不认，剪贴板序列号根本不会变——表现就是"取词为空"。
        # 先等修饰键松开再复制，最多等 0.8 秒。
        deadline = time.monotonic() + 0.8
        while time.monotonic() < deadline and modifiers_down():
            time.sleep(0.02)

        before_seq = Clipboard.sequence()
        backup = Clipboard.snapshot() if self.restore_clipboard else []

        kb = Controller()
        try:
            kb.press(Key.ctrl)
            kb.press("c")
            kb.release("c")
            kb.release(Key.ctrl)
        except Exception:
            return None

        # 用序列号变化判断"复制是否真的发生"，比 sleep 固定时长靠谱
        deadline = time.monotonic() + self.copy_timeout
        changed = False
        while time.monotonic() < deadline:
            if Clipboard.sequence() != before_seq:
                changed = True
                break
            time.sleep(0.012)

        text = Clipboard.read_text() if changed else None

        if self.restore_clipboard:
            # 序列号没变说明压根没复制到东西，此时不要动剪贴板
            if changed:
                Clipboard.restore(backup)

        log = logging.getLogger(__name__)
        log.info("剪贴板兜底：前台窗口=%s", foreground_title())
        if not changed:
            log.info("剪贴板序列号没变：Ctrl+C 没有落到目标窗口（焦点不在选中文字的程序里？）")
            return None
        if not text:
            log.info("剪贴板里没有文本内容")
            return None
        text = text.strip()
        if not text:
            log.info("剪贴板文本去空白后为空")
        return text or None

    # ---------------- 清洗 ----------------

    def _clean(self, text: str) -> str:
        text = text.replace("\u00a0", " ").replace("\r\n", "\n").replace("\r", "\n")
        # 折叠多余空行，保留段落
        lines = [ln.rstrip() for ln in text.split("\n")]
        out: list[str] = []
        blank = False
        for ln in lines:
            if not ln.strip():
                if not blank:
                    out.append("")
                blank = True
            else:
                out.append(ln)
                blank = False
        text = "\n".join(out).strip()
        return text[: self.max_chars]


# --------------------------------------------------------------------------
# 自测
# --------------------------------------------------------------------------

if __name__ == "__main__":
    print("=== 剪贴板往返测试 ===")
    sentinel = "剪贴板备份还原测试 ABC 123"
    original = Clipboard.snapshot()
    Clipboard.write_text(sentinel)
    print("写入后读回:", repr(Clipboard.read_text()))
    Clipboard.restore(original)
    print("还原后内容:", repr((Clipboard.read_text() or "")[:60]))
    print("格式数:", [f for f, _ in original])

    print("\n=== 窗口识别测试（取鼠标当前位置）===")
    import pynput.mouse as pm

    mx, my = pm.Controller().position
    hwnd = window_under_point(int(mx), int(my))
    print(f"坐标 ({int(mx)}, {int(my)})  hwnd={hwnd}")
    print("窗口类名:", class_name_of(hwnd))
    print("进程名:", process_name_of(hwnd))
    print("是否终端:", class_name_of(hwnd).lower() in CONSOLE_CLASSES)
