# -*- coding: utf-8 -*-
"""朗读（TTS）：用 Windows 自带的 SAPI。

不引第三方包：comtypes 本来就在依赖里（UIA 取词靠它），
`SAPI.SpVoice` 是系统组件，打包体积一点不涨。

SAPI 是 COM 对象，只能在初始化了 COM 的线程里用，而且 Speak 是阻塞的。
所以这里单独起一个常驻线程：主线程（Tk）只管往队列里丢文本，
不会被"读一整段话"卡住；再点一次就是清空队列并让当前朗读停下。
"""

from __future__ import annotations

import logging
import queue
import threading
from typing import Optional, Sequence

# 一口气读 4000 字没人受得了，也会让"停止"要等很久才生效
MAX_SPEAK_CHARS = 600

# SAPI 的音色描述里带的语言词 -> 我们的语言码
LANG_HINTS: tuple[tuple[str, str], ...] = (
    ("chinese", "zh"),
    ("中文", "zh"),
    ("english", "en"),
    ("japanese", "ja"),
    ("korean", "ko"),
    ("french", "fr"),
    ("german", "de"),
    ("spanish", "es"),
    ("russian", "ru"),
    ("portuguese", "pt"),
    ("italian", "it"),
)


def clip_text(text: str, limit: int = MAX_SPEAK_CHARS) -> str:
    """整理成适合朗读的一段：压空白、去掉换行，太长就截断。"""
    flat = " ".join((text or "").split())
    if len(flat) <= limit:
        return flat
    return flat[: limit - 1].rstrip() + "…"


def lang_of_voice(description: str) -> str:
    """从 "Microsoft Huihui Desktop - Chinese (Simplified)" 猜出语言码。"""
    low = (description or "").casefold()
    for word, code in LANG_HINTS:
        if word in low:
            return code
    return ""


def pick_voice(descriptions: Sequence[str], lang: str) -> int:
    """挑一个最合适的音色下标；挑不到返回 -1（让系统用默认音色）。

    语言码按 "zh-CN" -> "zh" 归一化后比对，同语言多个音色取第一个。
    """
    want = (lang or "").split("-")[0].casefold()
    if not want:
        return -1
    for i, desc in enumerate(descriptions):
        if lang_of_voice(desc) == want:
            return i
    return -1


def enabled(cfg: Optional[dict]) -> bool:
    return bool((cfg or {}).get("enabled", True))


def rate_of(cfg: Optional[dict]) -> int:
    try:
        return max(-10, min(10, int((cfg or {}).get("rate", 0))))
    except (TypeError, ValueError):
        return 0


def volume_of(cfg: Optional[dict]) -> int:
    try:
        return max(0, min(100, int((cfg or {}).get("volume", 100))))
    except (TypeError, ValueError):
        return 100


def auto_read(cfg: Optional[dict]) -> bool:
    return bool((cfg or {}).get("auto_read", False))


def list_voices(timeout: float = 4.0) -> list[str]:
    """列出系统里的音色描述（给设置页下拉用）。

    COM 要在自己的线程里建，所以这里开个短命线程去问，加了超时——
    某些机器上 SAPI 初始化会卡住，不能让设置窗口跟着一起卡。
    """
    box: dict = {}

    def work() -> None:
        try:
            import comtypes
            import comtypes.client

            comtypes.CoInitialize()
            voice = comtypes.client.CreateObject("SAPI.SpVoice")
            tokens = voice.GetVoices()
            box["voices"] = [tokens.Item(i).GetDescription() for i in range(tokens.Count)]
        except Exception as e:  # pragma: no cover - 取决于系统装了什么音色
            box["error"] = e
        finally:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass

    th = threading.Thread(target=work, daemon=True, name="speech-voices")
    th.start()
    th.join(timeout)
    if "error" in box:
        logging.info("枚举音色失败：%s", box["error"])
    return list(box.get("voices") or [])


def speak_once(cfg: Optional[dict], text: str, lang: str = "",
               timeout: float = 15.0) -> bool:
    """试听：念一句就结束（会等它念完）。返回 SAPI 到底能不能用。

    设置页里用：不想为了听一句就建一个常驻线程，
    也不想让 Tk 主线程被 Speak 阻塞。
    """
    conf = dict(cfg or {})
    conf["enabled"] = True
    box: dict = {}

    def work() -> None:
        try:
            import comtypes
            import comtypes.client

            comtypes.CoInitialize()
            voice = comtypes.client.CreateObject("SAPI.SpVoice")
            tokens = voice.GetVoices()
            descs = [tokens.Item(i).GetDescription() for i in range(tokens.Count)]
            voice.Rate = rate_of(conf)
            voice.Volume = volume_of(conf)
            chosen = conf.get("voice") or ""
            index = descs.index(chosen) if chosen in descs else pick_voice(descs, lang)
            if index >= 0:
                voice.Voice = tokens.Item(index)
            voice.Speak(clip_text(text), 0)   # 0 = 同步，念完再返回
            box["ok"] = True
        except Exception as e:
            logging.info("试听失败：%s", e)
            box["ok"] = False
        finally:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass

    th = threading.Thread(target=work, daemon=True, name="speech-preview")
    th.start()
    th.join(timeout)
    return bool(box.get("ok"))


class Speaker:
    """一个常驻线程的朗读器。所有方法都能从主线程调，不会阻塞。"""

    def __init__(self, cfg_getter=None, on_ready=None):
        self._cfg_getter = cfg_getter or (lambda: {})
        # on_ready(ok) 在朗读线程里调：告诉界面 SAPI 到底能不能用
        self._on_ready = on_ready
        self._q: queue.Queue = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._current = ""
        self._available = True

    # ------------------------------------------------------------ 对外

    @property
    def available(self) -> bool:
        return self._available

    @property
    def current(self) -> str:
        """正在读的那段文本（供"再点一次就停"判断）。"""
        return self._current

    def warmup(self) -> None:
        """提前把朗读线程拉起来：SAPI 能不能用要早点知道，别等用户点了喇叭才发现没声音。"""
        self._ensure_thread()

    def say(self, text: str, lang: str = "") -> None:
        cfg = self._cfg_getter() or {}
        if not enabled(cfg):
            return
        clipped = clip_text(text)
        if not clipped:
            return
        self._ensure_thread()
        # 丢掉还没读的旧句子：用户连点两个词，只该听到后一个
        self._drain()
        self._current = clipped
        self._q.put(("say", clipped, lang, dict(cfg)))

    def stop(self) -> None:
        self._current = ""
        self._drain()
        self._q.put(("stop",))

    def shutdown(self) -> None:
        self._current = ""
        self._q.put(("quit",))

    # ------------------------------------------------------------ 内部

    def _notify_ready(self, ok: bool) -> None:
        if self._on_ready is None:
            return
        try:
            self._on_ready(ok)
        except Exception:
            logging.exception("朗读就绪回调失败")

    def _drain(self) -> None:
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                break

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._run, daemon=True, name="speech",
            )
            self._thread.start()

    def _run(self) -> None:  # pragma: no cover - 需要真实 SAPI
        try:
            import comtypes
            import comtypes.client

            comtypes.CoInitialize()
            voice = comtypes.client.CreateObject("SAPI.SpVoice")
            tokens = voice.GetVoices()
            descs = [tokens.Item(i).GetDescription() for i in range(tokens.Count)]
        except Exception as e:
            self._available = False
            logging.warning("朗读不可用（SAPI 初始化失败）：%s", e)
            self._notify_ready(False)
            return

        logging.info("朗读就绪，音色 %d 个：%s", len(descs), " / ".join(descs[:4]))
        self._notify_ready(True)
        current_index = -2  # -2 表示还没选过

        while True:
            item = self._q.get()
            if item[0] == "quit":
                break
            if item[0] == "stop":
                try:
                    voice.Speak("", 2)  # 2 = SVSFPurgeBeforeSpeak
                except Exception:
                    pass
                continue

            _, text, lang, cfg = item
            try:
                voice.Rate = rate_of(cfg)
                voice.Volume = volume_of(cfg)
                chosen = cfg.get("voice") or ""
                index = descs.index(chosen) if chosen in descs else pick_voice(descs, lang)
                if index >= 0 and index != current_index:
                    voice.Voice = tokens.Item(index)
                    current_index = index
                # 1=异步（线程还能收到"停止"），2=先清掉正在读/排队的
                # 两个一起用才能"换一句立刻读新的"，否则新句子会排在旧句子后面
                voice.Speak(text, 3)
            except Exception as e:
                logging.warning("朗读失败：%s", e)
                continue

        try:
            voice.Speak("", 2)
        except Exception:
            pass
        try:
            comtypes.CoUninitialize()
        except Exception:
            pass