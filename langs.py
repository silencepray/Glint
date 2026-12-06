# -*- coding: utf-8 -*-
"""
语言表
======
这里是"支持哪些语言"的唯一事实来源。翻译层只认这里的语言码，
设置界面直接从这张表生成下拉框，两边不会走偏。

每种语言记四件事：
    name        中文名（界面显示、给大模型的提示词）
    en          英文名（给 OpenAI 类引擎的提示词用，比中文名更稳）
    mm          MyMemory 的 language code（RFC3066，带地区最保险）
    bd          百度翻译的语言码（百度自己的一套简写，不认识 ISO 码）

另外提供两个能力：
    lang_name(code)     代码 → 中文名
    detect_lang(text)   本地脚本级语言猜测，零网络开销

关于检测的诚实说明：
拉丁字母系（英/法/德/西/葡/意/荷…）在字符层面几乎不可分，
这里只能判定"这是拉丁文本"，统一返回 en，交给翻译引擎的 auto 去细化。
真正能分辨的是不同书写系统：假名→日语、谚文→韩语、汉字→中文、
西里尔→俄语、阿拉伯→阿拉伯语、泰文→泰语、希腊→希腊语、希伯来→希伯来语、
天城文→印地语。这个粒度对划词场景已经够用，而且完全免费、零延迟。
"""

from __future__ import annotations

# 语言码: (中文名, 英文名, MyMemory 码, 百度码)
LANGUAGES: dict[str, tuple[str, str, str, str]] = {
    "zh-CN": ("简体中文", "Chinese (Simplified)", "zh-CN", "zh"),
    "zh-TW": ("繁体中文", "Chinese (Traditional)", "zh-TW", "cht"),
    "en":    ("英语", "English", "en", "en"),
    "ja":    ("日语", "Japanese", "ja-JP", "jp"),
    "ko":    ("韩语", "Korean", "ko-KR", "kor"),
    "fr":    ("法语", "French", "fr-FR", "fra"),
    "de":    ("德语", "German", "de-DE", "de"),
    "es":    ("西班牙语", "Spanish", "es-ES", "spa"),
    "ru":    ("俄语", "Russian", "ru-RU", "ru"),
    "pt":    ("葡萄牙语", "Portuguese", "pt-PT", "pt"),
    "it":    ("意大利语", "Italian", "it-IT", "it"),
    "ar":    ("阿拉伯语", "Arabic", "ar-SA", "ara"),
    "th":    ("泰语", "Thai", "th-TH", "th"),
    "vi":    ("越南语", "Vietnamese", "vi-VN", "vie"),
    "id":    ("印尼语", "Indonesian", "id-ID", "id"),
    "ms":    ("马来语", "Malay", "ms-MY", "may"),
    "tr":    ("土耳其语", "Turkish", "tr-TR", "tr"),
    "nl":    ("荷兰语", "Dutch", "nl-NL", "nl"),
    "pl":    ("波兰语", "Polish", "pl-PL", "pl"),
    "sv":    ("瑞典语", "Swedish", "sv-SE", "swe"),
    "da":    ("丹麦语", "Danish", "da-DK", "dan"),
    "fi":    ("芬兰语", "Finnish", "fi-FI", "fin"),
    "no":    ("挪威语", "Norwegian", "nb-NO", "nor"),
    "cs":    ("捷克语", "Czech", "cs-CZ", "cs"),
    "el":    ("希腊语", "Greek", "el-GR", "ell"),
    "he":    ("希伯来语", "Hebrew", "he-IL", "heb"),
    "hi":    ("印地语", "Hindi", "hi-IN", "hi"),
    "uk":    ("乌克兰语", "Ukrainian", "uk-UA", "ukr"),
    "ro":    ("罗马尼亚语", "Romanian", "ro-RO", "rom"),
    "hu":    ("匈牙利语", "Hungarian", "hu-HU", "hu"),
}

# 界面里最常被选中的几种（设置面板把它们排在前面）
POPULAR = ["zh-CN", "en", "ja", "ko", "fr", "de", "es", "ru"]


def lang_name(code: str) -> str:
    """代码 → 中文名；不认识就原样返回，方便暴露配置错误。"""
    row = LANGUAGES.get(code)
    return row[0] if row else code


def lang_name_en(code: str) -> str:
    row = LANGUAGES.get(code)
    return row[1] if row else code


def mymemory_code(code: str) -> str:
    row = LANGUAGES.get(code)
    return row[2] if row else code


def baidu_code(code: str) -> str:
    row = LANGUAGES.get(code)
    return row[3] if row else code


# DeepL 只认大写的少数语言码，且中英之外覆盖有限；表里没有就交给它自己 auto
DEEPL: dict[str, str] = {
    "zh-CN": "ZH-HANS", "zh-TW": "ZH-HANT", "en": "EN-US", "ja": "JA", "ko": "KO",
    "fr": "FR", "de": "DE", "es": "ES", "ru": "RU", "pt": "PT-PT", "it": "IT",
    "nl": "NL", "pl": "PL", "tr": "TR", "uk": "UK", "cs": "CS", "da": "DA",
    "sv": "SV", "fi": "FI", "el": "EL", "hu": "HU", "ro": "RO", "no": "NB",
    "ar": "AR", "id": "ID",
}

# 有道智云的码：繁体是 zh-CHT，日语是 ja，其余基本同 ISO
YOUDao: dict[str, str] = {
    "zh-CN": "zh-CHS", "zh-TW": "zh-CHT", "en": "en", "ja": "ja", "ko": "ko",
    "fr": "fr", "de": "de", "es": "es", "ru": "ru", "pt": "pt", "it": "it",
    "ar": "ar", "th": "th", "vi": "vi", "id": "id", "ms": "ms", "tr": "tr",
    "nl": "nl", "pl": "pl", "sv": "sv", "da": "da", "fi": "fi", "no": "no",
    "cs": "cs", "el": "el", "he": "he", "hi": "hi", "uk": "uk", "ro": "ro",
    "hu": "hu",
}


def deepl_code(code: str) -> str:
    return DEEPL.get(code, "")


def youdao_code(code: str) -> str:
    return YOUDao.get(code, "auto")


def caiyun_trans_type(source: str, target: str) -> str:
    """彩云只做中/英/日三语互转，返回它的 trans_type；不支持的组合返回空串。"""
    def side(code: str) -> str:
        if code in ("zh-CN", "zh-TW"):
            return "zh"
        if code in ("en", "ja"):
            return code
        return ""

    src, dst = side(source), side(target)
    if not dst:
        return ""
    if not src or src == dst:
        return f"auto2{dst}"
    return f"{src}2{dst}"


def lang_label(code: str) -> str:
    """下拉框里的一行文字：中文名 + 代码，方便对照配置文件。"""
    name = lang_name(code)
    return f"{name}    {code}" if name != code else code


# --------------------------------------------------------------------------
# 本地语言检测
# ------------------------------------------------------------------

# Unicode 区段。用区间而不是正则，逐字符判断更快，也更好加新脚本。
_RANGES = {
    "kana":  [(0x3040, 0x30FF), (0x31F0, 0x31FF), (0xFF66, 0xFF9D)],
    "hangul": [(0xAC00, 0xD7AF), (0x1100, 0x11FF), (0x3130, 0x318F)],
    "han":   [(0x4E00, 0x9FFF), (0x3400, 0x4DBF), (0xF900, 0xFAFF)],
    "cyril": [(0x0400, 0x04FF), (0x0500, 0x052F)],
    "arab":  [(0x0600, 0x06FF), (0x0750, 0x077F), (0xFB50, 0xFDFF), (0xFE70, 0xFEFF)],
    "thai":  [(0x0E00, 0x0E7F)],
    "hebr":  [(0x0590, 0x05FF), (0xFB1D, 0xFB4F)],
    "greek": [(0x0370, 0x03FF), (0x1F00, 0x1FFF)],
    "deva":  [(0x0900, 0x097F)],
}


def _bucket(ch: str) -> str:
    code = ord(ch)
    for name, spans in _RANGES.items():
        for lo, hi in spans:
            if lo <= code <= hi:
                return name
    if ch.isalpha():
        return "latin"
    # 数字、空格、标点、符号、emoji 一律不参与语言判定。
    #
    # 以前这里会返回 "other" 并计入总数，于是 "**\*\*这轮\*\*" 这种
    # 符号占多数的文本被稀释成 auto；引擎拿 auto 去猜，猜出来是中文，
    # 和目标语言相同，直接回一句 "PLEASE SELECT TWO DISTINCT LANGUAGES"。
    return "skip"


def detect_lang(text: str) -> str:
    """
    根据书写系统猜语言，返回语言码；判断不了返回 "auto"。

    顺序有讲究：假名和谚文优先于汉字——日语、韩语里都夹带汉字，
    先判汉字会把它们误判成中文。汉字占三成以上才算中文，
    因为日文里的汉字通常不到这个比例。
    """
    if not text:
        return "auto"

    counts: dict[str, int] = {}
    for ch in text[:2000]:
        b = _bucket(ch)
        if b == "skip":
            continue
        counts[b] = counts.get(b, 0) + 1

    total = sum(counts.values())
    if total == 0:
        return "auto"

    def ratio(k: str) -> float:
        return counts.get(k, 0) / total

    # 日语：只要有一定比例的假名就认定（日语不可能完全不含假名）
    if counts.get("kana", 0) >= 2 and ratio("kana") >= 0.06:
        return "ja"
    if counts.get("hangul", 0) >= 1 and ratio("hangul") >= 0.15:
        return "ko"
    if ratio("thai") >= 0.5:
        return "th"
    if ratio("hebr") >= 0.5:
        return "he"
    if ratio("greek") >= 0.5:
        return "el"
    if ratio("arab") >= 0.5:
        return "ar"
    if ratio("deva") >= 0.5:
        return "hi"
    if ratio("cyril") >= 0.5:
        return "ru"
    if ratio("han") >= 0.3:
        return "zh-CN"
    if ratio("latin") >= 0.6:
        # 拉丁字母系内部无法可靠区分，交给引擎 auto 细化
        return "en"
    return "auto"
