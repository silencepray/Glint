# -*- coding: utf-8 -*-
"""翻译历史与收藏。

设计取舍：
1. 追加写 jsonl，不做数据库。历史是"看一眼就走"的数据，SQLite 要多带
   一个依赖、还要考虑文件锁；一行一个 json 最省事，坏行也只是丢一条。
2. 历史只保留最近 MAX_ENTRIES 条。裁剪不放在每次写入之后（每次都重写文件
   在机械盘上会明显卡），而是等文件超过 SOFT_LIMIT_BYTES 再重写一次。
3. 收藏单独一个文件，不塞进历史条目里的一个字段——否则取消收藏要重写历史、
   历史裁剪时还得小心别裁掉收藏。分开存以后收藏天然就是生词本。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Iterable, Optional

from paths import STATE_DIR

HISTORY_PATH = os.path.join(STATE_DIR, "history.jsonl")
FAVORITES_PATH = os.path.join(STATE_DIR, "favorites.jsonl")

MAX_ENTRIES = 500
# 单条正文上限：搜索结果是整屏文字，不截断的话几条就能把文件撑到几 MB
MAX_TEXT = 4000
# 搜索结果存下来没人会回读 4000 字摘要，单独收紧到 800 字：
# 500 条 × 800 字才是这个文件该有的量级
MAX_DST_TEXT = 800
# 条目数超过 TRIM_TRIGGER 才裁回 MAX_ENTRIES。
# 原来写成"写一条 → 超 512KB 就裁 → 裁回 500 条"，条目数一过 500
# 就变成每次翻译都重写 2~4MB 文件（机械盘上能明显感到卡）。
# 现在攒够 50 条再裁一次，摊到每次写入几乎为 0。
TRIM_TRIGGER = 550
# 兜底：万一某台机器上条目都特别大（长文翻译），单条再大也不该让文件无限涨
SOFT_LIMIT_BYTES = 4 * 1024 * 1024


def clean_text(text: str, limit: int = MAX_TEXT) -> str:
    """统一换行、去掉首尾空白、超长截断。"""
    s = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(s) > limit:
        s = s[: limit - 1] + "…"
    return s


def make_entry(
    origin: str,
    *,
    translated: str,
    target_lang: str,
    source_lang: str = "auto",
    engine: str = "",
    kind: str = "translate",
    ts: Optional[float] = None,
    elapsed_ms: int = 0,
) -> dict:
    """把一次翻译/搜索整理成一条历史记录。"""
    dst_limit = MAX_DST_TEXT if kind == "search" else MAX_TEXT
    return {
        "ts": float(ts if ts is not None else time.time()),
        "kind": kind,
        "src": clean_text(origin),
        "dst": clean_text(translated, dst_limit),
        "src_lang": source_lang or "auto",
        "tgt_lang": target_lang or "",
        "engine": engine or "",
        "ms": int(elapsed_ms or 0),
    }


def entry_key(entry: dict) -> str:
    """收藏用的身份：同样原文 + 同样目标语言 + 同样结果，算同一条。

    用哈希而不是直接把原文拼成 key，是因为搜索结果的正文很长，
    当字典键既费内存又不好写进文件。
    """
    raw = "\x1f".join(
        [str(entry.get("src", "")), str(entry.get("dst", "")), str(entry.get("tgt_lang", ""))]
    )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- 读写


def _ensure_parent(path: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)


_counts: dict[str, int] = {}


def _iter_lines(path: str) -> Iterable[dict]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue  # 断电写了半行，跳过就行
                if isinstance(obj, dict):
                    yield obj
    except FileNotFoundError:
        return
    except OSError:
        return


def append(entry: dict, path: str = HISTORY_PATH) -> None:
    """追加一条历史。写失败不抛异常——历史丢一条不该影响翻译本身。

    裁剪不再是"每次都看一眼文件大小"，而是按条目数滞后触发：
    超过 TRIM_TRIGGER 才重写一次，摊到每次翻译的成本接近于零。
    """
    try:
        _ensure_parent(path)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            f.flush()
    except OSError:
        return
    if path in _counts:
        _counts[path] += 1
    try:
        if _needs_trim(path):
            trim(path)
    except OSError:
        pass


def _entry_count(path: str) -> int:
    """当前条数。第一次问的时候数一遍文件，之后靠 append 自增。"""
    if path not in _counts:
        _counts[path] = sum(1 for _ in _iter_lines(path))
    return _counts[path]


def _needs_trim(path: str) -> bool:
    if _entry_count(path) > TRIM_TRIGGER:
        return True
    # 条目数没超但单条特别大（长文翻译），也别让文件无限涨
    try:
        return os.path.getsize(path) > SOFT_LIMIT_BYTES
    except OSError:
        return False


def load(path: str = HISTORY_PATH, limit: Optional[int] = None) -> list[dict]:
    """读历史，最新的在前。limit 默认取 MAX_ENTRIES。"""
    limit = MAX_ENTRIES if limit is None else limit
    items = list(_iter_lines(path))
    if limit and len(items) > limit:
        items = items[-limit:]
    items.reverse()
    return items


def trim(path: str = HISTORY_PATH, max_entries: Optional[int] = None) -> None:
    """只保留最后 max_entries 条，先写临时文件再替换，避免写一半崩掉。"""
    max_entries = MAX_ENTRIES if max_entries is None else max_entries
    items = list(_iter_lines(path))
    _counts[path] = len(items)
    if len(items) <= max_entries:
        return
    tmp = path + ".tmp"
    try:
        _ensure_parent(path)
        with open(tmp, "w", encoding="utf-8") as f:
            for obj in items[-max_entries:]:
                f.write(json.dumps(obj, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
        _counts[path] = max_entries
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


def clear(path: str = HISTORY_PATH) -> None:
    _counts.pop(path, None)
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError:
        pass


def count(path: str = HISTORY_PATH) -> int:
    return sum(1 for _ in _iter_lines(path))


# ---------------------------------------------------------------- 收藏


def favorites(path: str = FAVORITES_PATH) -> list[dict]:
    """读收藏，最新的在前。"""
    items = list(_iter_lines(path))
    items.reverse()
    return items


def favorite_keys(path: str = FAVORITES_PATH) -> set[str]:
    return {entry_key(e) for e in _iter_lines(path)}


def is_favorite(entry: dict, path: str = FAVORITES_PATH) -> bool:
    return entry_key(entry) in favorite_keys(path)


def toggle_favorite(entry: dict, path: str = FAVORITES_PATH) -> bool:
    """加收藏或取消，返回操作后是不是收藏状态。"""
    key = entry_key(entry)
    items = list(_iter_lines(path))
    kept = [e for e in items if entry_key(e) != key]
    if len(kept) == len(items):
        kept.append(entry)
        added = True
    else:
        added = False
    try:
        _ensure_parent(path)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            for obj in kept:
                f.write(json.dumps(obj, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
    except OSError:
        return is_favorite(entry, path)
    return added


# ---------------------------------------------------------------- 展示


def match(entry: dict, keyword: str) -> bool:
    """搜索：原文、译文、引擎名任一命中即可，不区分大小写。"""
    kw = (keyword or "").strip().lower()
    if not kw:
        return True
    blob = " ".join(
        str(entry.get(k, "")) for k in ("src", "dst", "engine", "tgt_lang", "src_lang")
    ).lower()
    return kw in blob


def format_time(ts: float, now: Optional[float] = None) -> str:
    """今天只给时分，昨天写"昨天"，今年省年份，跨年才写全。"""
    now = time.time() if now is None else now
    try:
        t = time.localtime(ts)
        n = time.localtime(now)
    except (ValueError, OSError):
        return ""
    if (t.tm_year, t.tm_yday) == (n.tm_year, n.tm_yday):
        return time.strftime("%H:%M", t)
    if t.tm_year == n.tm_year and t.tm_yday == n.tm_yday - 1:
        return time.strftime("昨天 %H:%M", t)
    if t.tm_year == n.tm_year:
        return time.strftime("%m-%d %H:%M", t)
    return time.strftime("%Y-%m-%d %H:%M", t)


# ---------------------------------------------------------------- 导出


def format_ts(ts: float) -> str:
    """导出用的完整时间：复习时要知道这条是什么时候存的。"""
    if not ts:
        return ""   # 老记录没有 ts 时别写出 1970 年
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
    except (ValueError, OSError, TypeError):
        return ""


def _cell(value, limit: int = 1000) -> str:
    """导出单元格：制表符和换行会把一行拆成多列/多行，压成空格。"""
    s = " ".join(str(value or "").split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def export_lines(entries: Iterable[dict], *, favorites_only: bool = False) -> list[list[str]]:
    """导出用的行数据：原文、译文、语言对、引擎、时间。

    两种格式都从这一份数据生成，避免 txt 和 csv 慢慢长歪。
    """
    rows: list[list[str]] = []
    for e in entries:
        src_lang = e.get("src_lang") or "auto"
        rows.append([
            _cell(e.get("src"), 4000),
            _cell(e.get("dst"), 4000),
            f"{src_lang}→{e.get('tgt_lang') or ''}",
            str(e.get("engine") or ""),
            format_ts(e.get("ts") or 0),
        ])
    return rows


def export_txt(entries: Iterable[dict], *, title: str = "Glint 生词本") -> str:
    """人看的纯文本：一条一段，原文、译文、来源各占一行。"""
    rows = list(export_lines(entries))
    head = [
        title,
        f"导出时间 {format_ts(time.time())} · 共 {len(rows)} 条",
        "",
    ]
    body: list[str] = []
    for src, dst, pair, engine, when in rows:
        body.append(src)
        body.append(dst)
        meta = " · ".join(x for x in (pair, engine, when) if x)
        body.append(meta)
        body.append("")
    return "\n".join(head + body)


def export_tsv(entries: Iterable[dict]) -> str:
    """制表符分隔：Anki / Excel 都能直接导入。

    不用逗号——译文里逗号太常见，加引号又会被一些导入器当成内容。
    """
    header = ["原文", "译文", "语言对", "引擎", "时间"]
    lines = ["\t".join(header)]
    for row in export_lines(entries):
        lines.append("\t".join(row))
    return "\n".join(lines) + "\n"