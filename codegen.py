# -*- coding: utf-8 -*-
"""F1 / F2 都走网页搜索，结果抽成"标题 + 摘要"放进浮窗，不弹浏览器。

F1 = 查询词后面补「用法」，看的是代码怎么写；
F2 = 原词直接搜。
两者都不依赖翻译引擎，也不需要大模型。
"""

from __future__ import annotations

import html
import random
import re
import time
import urllib.parse
import urllib.request

from translator import Result, TranslationError, _opener

TARGET_CODE = "code"   # F1 的 target_lang 占位值
MAX_CHARS = 1800       # 浮窗里的结果上限，超出会截断



# ------------------------------------------------------------------ F2 搜索
#
# 用户要的是"结果直接看，不弹浏览器"：这里直接抓百度结果页的 HTML，
# 抽出标题 + 摘要放进浮窗。百度对普通的浏览器 UA 不设验证页（实测可解析），
# 一旦被判验证或页面改版，抛 TranslationError 并把可手动打开的链接给用户。

SEARCH_LIMIT = 6
TARGET_SEARCH = "search"  # 浮窗拿它当 target_lang 的占位值

_UA_BROWSER = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 词里已经带语言名时就不再重复拼接
_LANG_HINTS = ("python", "java", "c++", "cpp", "c语言", "c#", "csharp",
               "go语言", "golang", "javascript", "typescript")


def _clean_text(raw: str) -> str:
    s = re.sub(r"<[^>]+>", "", raw)
    s = html.unescape(s).replace("\xa0", " ")
    return " ".join(s.split())


def query_of(term: str, cfg: dict, suffix: str = "") -> str | None:
    """拼出真正要搜的词。

    · 中文词前面补 search.lang（默认 python）—— 实测"装饰器 python"会被当成装修，
      "python 装饰器"才给技术文章；
    · 纯英文术语（decorator、RAII）本身就是编程词，不补语言；
    · 词里已经带语言名也就不重复补；
    · suffix 用于 F1 的「用法」。
    """
    base = " ".join(term.split())
    if not base:
        return None

    lang = str(((cfg.get("search") or {}).get("lang")) or "").strip()
    if not re.search(r"[\u4e00-\u9fff]", base) or not lang:
        q = base
    elif any(h in base.lower() for h in _LANG_HINTS):
        q = base
    else:
        pos = str((cfg.get("search") or {}).get("lang_pos") or "prefix").strip().lower()
        q = f"{base} {lang}" if pos == "suffix" else f"{lang} {base}"
    return f"{q} {suffix}".strip() if suffix else q


def search_url(term: str, cfg: dict, suffix: str = "") -> str:
    """搜索地址（失败提示里给用户手动核对用）。"""
    spec = cfg.get("search") or {}
    engine = (spec.get("engine") or "baidu").strip().lower()
    q = urllib.parse.quote_plus(query_of(term, cfg, suffix) or term)
    templates = {
        "baidu": "https://www.baidu.com/s?wd={q}&ie=utf-8",
        "bing": "https://www.bing.com/search?q={q}",
        "google": "https://www.google.com/search?q={q}",
        "duckduckgo": "https://duckduckgo.com/?q={q}",
    }
    tpl = spec.get("url_template") or templates.get(engine) or templates["baidu"]
    return tpl.replace("{q}", q)


_NOISE_TITLE = ("扫码下载百度", "大家还在搜", "百度App", "相关搜索", "百度热榜", "更多")
_NOISE_TEXT = ("百度快照", "查看更多", "下载百度", "查看此网页的中文翻译",
               "扫码", "举报该", "展开全文", "立即下载")
_DATE_PREFIX = re.compile(
    r"^(?:\d{4}年\d{1,2}月\d{1,2}日|\d{4}-\d{2}-\d{2}|\d+\s*(?:天|小时|分钟)前|刚刚|昨天)\s*"
)


def _plain_text(raw: str) -> str:
    """html → 一行行纯文本，去掉脚本/样式/注释。"""
    raw = re.sub(r"<(?:script|style)[^>]*>.*?</(?:script|style)>", " ", raw, flags=re.S)
    raw = re.sub(r"<!--.*?-->", " ", raw, flags=re.S)
    raw = re.sub(r"<[^>]+>", "\n", raw)
    return " ".join(html.unescape(raw).split())


def _pick_abstract(seg: str, title: str) -> str:
    """百度新版页面没有干净的摘要容器，只能从整段正文里挑一句像样的。"""
    body = _plain_text(seg).replace(title, " ")
    for part in re.split(r"[\n。！？]", body):
        part = _DATE_PREFIX.sub("", part.strip()).strip(" :：·-|")
        if 15 <= len(part) <= 150 and not any(n in part for n in _NOISE_TEXT):
            return part
    return ""


def _parse_baidu(markup: str) -> list[dict]:
    """百度结果页 → [{title, abstract}]。

    每条结果对应一个 h3（标题）；摘要没有稳定容器，取该 h3 到下一个 h3
    之间的正文，挑第一句长度合适的。广告（链接走 baidu.php）直接丢掉。
    """
    items: list[dict] = []
    h3s = list(re.finditer(r"<h3[^>]*>(.*?)</h3>", markup, re.S))
    for i, h in enumerate(h3s):
        end = h3s[i + 1].start() if i + 1 < len(h3s) else min(len(markup), h.end() + 4000)
        seg = markup[h.end():end]
        title = _clean_text(h.group(1))
        if not title or len(title) < 8 or any(n in title for n in _NOISE_TITLE):
            continue
        link_m = re.search(r'<a[^>]+href="([^"]+)"', h.group(1))
        link = (link_m.group(1) if link_m else "").replace("&amp;", "&")
        if "baidu.php" in link:  # 推广位
            continue
        items.append({"title": title[:90], "abstract": _pick_abstract(seg, title)[:120]})
        if len(items) >= SEARCH_LIMIT:
            break
    return items


def _fetch_baidu(term: str, cfg: dict, suffix: str = "") -> list[dict]:
    """取百度结果。不带 cookie 连续请求几次就会被甩到"百度安全验证"页，
    所以每次换一组随机 BAIDUID/BIDUPSID；真被限了就隔半秒再试一次。"""
    url = search_url(term, cfg, suffix)
    last = "百度没返回结果"
    for attempt in range(2):
        seed = "%032X" % random.randrange(16 ** 32)
        req = urllib.request.Request(url, headers={
            "User-Agent": _UA_BROWSER,
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Cookie": f"BAIDUID={seed}:FG=1; BIDUPSID={seed}",
        })
        try:
            with _opener(cfg.get("proxy") or None).open(req, timeout=15) as resp:
                raw = resp.read()
        except Exception as e:  # noqa: BLE001
            last = f"没连上百度（{type(e).__name__}）"
            time.sleep(0.5)
            continue

        markup = raw.decode("utf-8", "replace")
        if markup.count("\ufffd") > 8:
            markup = raw.decode("gb18030", "ignore")  # 老页面是 GBK
        if "百度安全验证" in markup or "wappass.baidu.com" in markup:
            last = "百度要求安全验证"
            time.sleep(0.5)
            continue
        items = _parse_baidu(markup)
        if items:
            return items
        last = "百度页面里没有可解析的结果"
        time.sleep(0.5)
    raise TranslationError(last)


def _fetch_bing(query: str, cfg: dict) -> list[dict]:
    """必应 RSS（format=rss）：XML 很小、标题摘要干净，百度被限流时顶上来。"""
    url = "https://www.bing.com/search?format=rss&q=" + urllib.parse.quote_plus(query)
    req = urllib.request.Request(url, headers={
        "User-Agent": _UA_BROWSER,
        "Accept": "application/rss+xml,text/xml,*/*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    with _opener(cfg.get("proxy") or None).open(req, timeout=15) as resp:
        xml = resp.read().decode("utf-8", "replace")
    items: list[dict] = []
    for it in re.findall(r"<item>(.*?)</item>", xml, re.S)[:SEARCH_LIMIT]:
        t = re.search(r"<title>(.*?)</title>", it, re.S)
        d = re.search(r"<description>(.*?)</description>", it, re.S)
        title = _clean_text(re.sub(r"<!\[CDATA\[|\]\]>", "", t.group(1))) if t else ""
        desc = _clean_text(re.sub(r"<!\[CDATA\[|\]\]>", "", d.group(1))) if d else ""
        if title:
            items.append({"title": title[:90], "abstract": desc[:120]})
    return items


def _format(items: list[dict], query: str, source: str) -> str:
    lines = [f"{source} · 前 {len(items)} 条（{query}）", ""]
    for i, it in enumerate(items, 1):
        lines.append(f"{i}. {it['title']}")
        if it["abstract"]:
            lines.append(f"   {it['abstract']}")
        if i < len(items):
            lines.append("")
    return "\n".join(lines).strip()


def search(
    term: str, cfg: dict, *, suffix: str = "", target: str = TARGET_SEARCH,
) -> Result:
    """抓搜索结果直接回给浮窗。百度优先，被限流就自动换必应。"""
    query = query_of(term, cfg, suffix)
    if not query:
        raise TranslationError("选中的内容里没有可搜索的词")

    t0 = time.monotonic()
    url = search_url(term, cfg, suffix)
    source = "百度"
    items: list[dict] = []
    baidu_note = ""
    try:
        items = _fetch_baidu(term, cfg, suffix)
    except TranslationError as e:
        baidu_note = str(e)
    except Exception as e:  # noqa: BLE001
        baidu_note = f"没连上百度（{type(e).__name__}）"

    if not items:
        try:
            items = _fetch_bing(query, cfg)
            source = "必应"
        except Exception as e2:  # noqa: BLE001
            raise TranslationError(
                f"搜索失败：{baidu_note or '百度没返回结果'}；必应也没连上"
                f"（{type(e2).__name__}）。\n可手动打开：{url}"
            )

    if not items:
        raise TranslationError(f"没搜到结果。可手动打开：{url}")

    if baidu_note:
        source = "必应"  # 百度被限流时自动换源，第一行标出来就够了

    text = _format(items, query, source)
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS] + "\n…（已截断）"
    return Result(
        text=text,
        target_lang=target,
        source_lang="auto",
        engine=source.split("（")[0],
        elapsed_ms=int((time.monotonic() - t0) * 1000),
    )


def search_example(term: str, cfg: dict) -> Result:
    """F1：搜「这个词怎么用、代码例子长什么样」。

    后缀只加一个「用法」，不是「用法 示例」：实测必应 RSS 对中文多词后缀很脆，
    "python 装饰器 用法 示例" 会被拉回 Python 官网的泛结果，只剩一个「用法」
    才稳稳给出菜鸟教程 / CSDN / 知乎这类讲代码的文章。
    """
    return search(term, cfg, suffix="用法", target=TARGET_CODE)


