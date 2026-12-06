# -*- coding: utf-8 -*-
"""单词卡片。

划词时选中的如果是一个英文单词，走整句翻译只会得到一条干巴巴的对译，
词性、音标、例句全丢了。这里换成词典结果，用小卡片摊开：

    ephemeral  /ɪˈfem(ə)rəl/
    adj. 短暂的、瞬息的
    例：Fame is often ephemeral. — 名声往往转瞬即逝。

数据源是免费的 dictionaryapi.dev（不用密钥），查不到就返回 None，
上层照常走翻译——词典只是锦上添花，绝不能因为它挂了就翻不出东西。
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

from translator import Result

ENDPOINT = "https://api.dictionaryapi.dev/api/v2/entries/en/"
UA = "Glint-Dict"
TIMEOUT = 6.0

# 只认干净的单个英文单词：带空格的、带中文的直接不走词典
_WORD = re.compile(r"^[A-Za-z][A-Za-z'’\-]{0,29}$")

# 卡片里最多摊开几组词性、每组几条释义
MAX_MEANINGS = 4
MAX_DEFS = 3
MAX_EXAMPLES = 2


def is_word(text: str) -> bool:
    """这段选中文本值不值得查词典。"""
    t = (text or "").strip()
    return bool(_WORD.match(t)) and not t.endswith(("-", "'", "’"))


def _pick_phonetic(entry: dict) -> str:
    """有的词 phonetic 在顶层，有的只在 phonetics 列表里，挑第一个非空的。"""
    if entry.get("phonetic"):
        return str(entry["phonetic"]).strip()
    for p in entry.get("phonetics") or []:
        if p.get("text"):
            return str(p["text"]).strip()
    return ""


def parse_entry(payload) -> Optional[dict]:
    """把接口返回的 JSON 压成 (音标, [(词性, [释义…], [例句…])])。

    接口给的结构很深，但程序只用得上这几层；把"取不到"都收敛成空列表，
    后面拼卡片就不用到处 try。
    """
    if not isinstance(payload, list) or not payload:
        return None
    entry = payload[0] if isinstance(payload[0], dict) else None
    if not entry:
        return None

    word = str(entry.get("word") or "").strip()
    meanings: list[tuple[str, list[str], list[str]]] = []
    for m in entry.get("meanings") or []:
        pos = str(m.get("partOfSpeech") or "").strip()
        defs, examples = [], []
        for d in m.get("definitions") or []:
            text = str(d.get("definition") or "").strip()
            if text:
                defs.append(text)
            ex = str(d.get("example") or "").strip()
            if ex and len(examples) < MAX_EXAMPLES:
                examples.append(ex)
        if defs:
            meanings.append((pos, defs[:MAX_DEFS], examples))
        if len(meanings) >= MAX_MEANINGS:
            break

    if not word or not meanings:
        return None
    return {"word": word, "phonetic": _pick_phonetic(entry), "meanings": meanings}


def fetch(word: str, timeout: float = TIMEOUT) -> Optional[dict]:
    """查一次词典；任何异常都返回 None。"""
    url = ENDPOINT + urllib.parse.quote((word or "").strip())
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        # 404 = 词库里没有，属于正常情况，不值得记 warning
        logging.info("词典没查到 %s（HTTP %s）", word, e.code)
        return None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        logging.info("词典接口不可用：%s", e)
        return None
    except (json.JSONDecodeError, ValueError):
        return None
    return parse_entry(payload)


def translate_lines(engine, lines: list[str], target: str) -> list[str]:
    """把释义整段丢给引擎翻一遍，行数对不上就放弃翻译（宁可不翻也不串行）。"""
    if not lines or engine is None or target == "en":
        return lines
    try:
        out = engine.translate("\n".join(lines), target).text
    except Exception as e:  # 词典失败绝不能拖累翻译
        logging.info("释义翻译失败，保留英文：%s", e)
        return lines
    rows = [r.strip() for r in (out or "").split("\n") if r.strip()]
    return rows if len(rows) == len(lines) else lines


def render(word: str, phonetic: str,
           meanings: list[tuple[str, list[str], list[str]]]) -> str:
    """把解析结果拼成卡片正文。空行控制节奏：头一行单词，之后一组词性一段。"""
    head = word
    if phonetic:
        ph = phonetic if phonetic.startswith("/") else f"/{phonetic}/"
        head = f"{word}  {ph}"

    blocks = [head]
    for pos, defs, examples in meanings:
        # 去掉每条释义自己的句号再拼：中文译文带"。"时，中间夹个分号很难看
        cleaned = [d.strip().rstrip("。.") for d in defs if d]
        body = "；".join(cleaned)
        blocks.append(f"{pos}. {body}" if pos else f"· {body}")
        for ex in examples[:MAX_EXAMPLES]:
            blocks.append(f"例：{ex}")
    return "\n".join(blocks)


def card(word: str, engine=None, target: str = "zh-CN") -> Optional[Result]:
    """查词典并组装成 Result；查不到返回 None，让调用方回到普通翻译。"""
    started = time.monotonic()
    entry = fetch(word)
    if entry is None:
        return None

    meanings = entry["meanings"]
    flat = [d for _, defs, _ in meanings for d in defs]
    if target != "en":
        translated = translate_lines(engine, flat, target)
        if len(translated) == len(flat):
            rebuilt, i = [], 0
            for pos, defs, examples in meanings:
                rebuilt.append((pos, translated[i:i + len(defs)], examples))
                i += len(defs)
            meanings = rebuilt

    return Result(
        text=render(entry["word"], entry["phonetic"], meanings),
        target_lang=target,
        source_lang="en",
        engine="dict",
        elapsed_ms=int((time.monotonic() - started) * 1000),
    )