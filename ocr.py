# -*- coding: utf-8 -*-
"""系统自带 OCR：Windows.Media.Ocr（不用装 Tesseract，也不联网）。

只做两件事：把 PIL 图片丢给系统识别引擎，再把识别结果整理干净。
引擎来自 Windows 10/11 自带的多语言 OCR 包（设置 → 时间和语言 → 语言 →
中文/英文 → 语言功能里那个"光学字符识别"就是它），所以离线可用、无体积负担。

依赖：winrt-runtime + winrt-Windows.Media.Ocr / Graphics.Imaging / Storage.Streams
（pip 包名大小写不敏感，requirements.txt 里写成小写）。
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import threading
from typing import Optional

# Windows OCR 在汉字之间会塞空格（"翻 译 历 史"），但英文单词之间的空格必须留。
# 中文标点也算"汉字侧"，不然"。"前面会多出一个空格。
_CJK = (
    "\u3000-\u303f"      # 、。〈〉《》「」『』【】〔〕〖〗
    "\u3400-\u4dbf"      # 扩展 A
    "\u4e00-\u9fff"      # 基本区
    "\uf900-\ufaff"      # 兼容汉字
    "\uff00-\uffef"      # 全角标点、全角字母
    "\u3040-\u30ff"      # 平假名、片假名
    "\uac00-\ud7af"      # 谚文
)
_CJK_SPACE = re.compile(rf"(?<=[{_CJK}])[ \t]+(?=[{_CJK}])")
# 中文标点两侧不该有空格（"好 的 ， 就 这 么 办 。" → "好的，就这么办。"）。
# 单独一条规则：上面那条要求两侧都是汉字，而标点旁边常常是数字或英文。
_CJK_PUNCT = "，。、；：？！…—·（）【】《》「」『』“”‘’％．"
_PUNCT_SPACE = re.compile(rf"[ \t]*([{_CJK_PUNCT}])[ \t]*")
_MULTI_SPACE = re.compile(r"[ \t]{2,}")
_TRAILING_SPACE = re.compile(r"[ \t]+$", re.M)

_lock = threading.Lock()
_engine = None
_engine_lang = ""

# 没有 OCR 语言包时给用户看的话：把该点哪几项说清楚，别只说"不支持"
MISSING_HINT = (
    "这台机器没有 OCR 语言包：点这条提示可直达「语言设置」，在中文(或英文) → 语言功能里"
    "勾选「光学字符识别」安装，装完重开 Glint"
)

# 点击后会打开的设置页（Windows 11/10 都认这个 URI）
LANGUAGE_SETTINGS_URI = "ms-settings:regionlanguage"


def clean(text: str) -> str:
    """整理 OCR 原始输出：去掉汉字之间的空格、压掉行尾空白、丢掉空行。

    英文之间的多个空格也压成一个——OCR 对字距的判断本来就不准，
    保留原样反而更难看。换行照旧保留，多行文字按行读才对得上原图。
    """
    if not text:
        return ""
    out = text.replace("\r\n", "\n").replace("\r", "\n")
    out = _MULTI_SPACE.sub(" ", out)
    out = _CJK_SPACE.sub("", out)
    out = _PUNCT_SPACE.sub(r"\1", out)
    out = _TRAILING_SPACE.sub("", out)
    lines = [ln.strip() for ln in out.split("\n")]
    return "\n".join(ln for ln in lines if ln).strip()


def _import_winrt():
    """延迟导入：没装 OCR 依赖时，程序其余部分照常能用。"""
    from winrt.windows.graphics.imaging import BitmapDecoder  # noqa: F401
    from winrt.windows.media.ocr import OcrEngine  # noqa: F401
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream  # noqa: F401

    return True


def languages() -> list[str]:
    """这台机器装了哪些语言的 OCR 包，比如 ['en-US', 'zh-Hans-CN']。"""
    try:
        _import_winrt()
        from winrt.windows.media.ocr import OcrEngine

        return [lang.language_tag for lang in OcrEngine.available_recognizer_languages]
    except Exception:
        logging.info("读 OCR 语言列表失败", exc_info=True)
        return []


def available() -> bool:
    return bool(languages())


async def _recognize_async(png: bytes, language: str) -> str:
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.globalization import Language
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    global _engine, _engine_lang

    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream.get_output_stream_at(0))
    writer.write_bytes(png)
    await writer.store_async()
    await writer.flush_async()
    stream.seek(0)

    decoder = await BitmapDecoder.create_async(stream)
    bitmap = await decoder.get_software_bitmap_async()

    engine = None
    if language:
        try:
            engine = OcrEngine.try_create_from_language(Language(language))
        except Exception:
            engine = None
    if engine is None:
        # 指定语言不可用时复用缓存里的引擎，再不行按用户配置语言兜底
        if _engine is not None:
            engine = _engine
        else:
            engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise RuntimeError("系统没有可用的 OCR 语言包")

    _engine, _engine_lang = engine, engine.recognizer_language.language_tag
    result = await engine.recognize_async(bitmap)
    # 按行拼：Windows 给的 text 会把整段连起来，lines 才带换行
    lines = [ln.text for ln in result.lines]
    return "\n".join(lines) if lines else result.text


def recognize(image, language: str = "") -> str:
    """识别 PIL 图片里的文字，返回**未整理**的原始文本（用 clean() 收拾）。"""
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    png = buf.getvalue()
    with _lock:
        raw = asyncio.run(_recognize_async(png, language))
    return raw


def read_text(image, language: str = "") -> str:
    """识别 + 整理，日常调用走这个。"""
    return clean(recognize(image, language))


def engine_tag() -> str:
    """已经建好的引擎用的哪种语言（没建过就是空串，给日志和自检用）。"""
    return _engine_lang


def preferred_language() -> str:
    """挑一个引擎语言：优先中文包（中英混排的场景最多），否则用第一个。"""
    tags = languages()
    for want in ("zh-Hans-CN", "zh-Hans", "zh-CN"):
        if want in tags:
            return want
    return tags[0] if tags else ""


# 界面上一行就能说完的别名，认不出的标签原样保留
_LANG_ALIAS = {
    "zh-Hans-CN": "简体中文",
    "zh-Hant-TW": "繁体中文",
    "en-US": "英语",
    "ja-JP": "日语",
    "ko-KR": "韩语",
    "fr-FR": "法语",
    "de-DE": "德语",
    "es-ES": "西班牙语",
    "ru-RU": "俄语",
}


def summary() -> str:
    """给设置页/托盘用的一句话：装了几种、分别是哪些。"""
    tags = languages()
    if not tags:
        return "未安装任何 OCR 语言包（截图翻译不可用）"
    names = [f"{_LANG_ALIAS.get(t, t)}（{t}）" for t in tags]
    return f"已装 {len(tags)} 种：" + "、".join(names)


def open_language_settings() -> bool:
    """直接打开系统的「语言」设置页，省得用户自己找。

    打不开（被策略禁掉、系统太老）就返回 False，调用方照旧显示文字提示。
    """
    import os

    try:
        os.startfile(LANGUAGE_SETTINGS_URI)  # noqa: S606 - 固定 URI，不是用户输入
        return True
    except Exception:
        logging.info("打开语言设置失败", exc_info=True)
        return False