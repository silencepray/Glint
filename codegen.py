# -*- coding: utf-8 -*-
"""F1：把一个编程概念拆成 Python / C / C++ / Java 四段示例代码。
F2：把选中的词拿去搜百度，结果直接抽出来显示在浮窗里（不弹浏览器）。

为什么 F1 不用现成的翻译引擎：MyMemory 和百度都是"逐句对译"，讲不出跨语言
的对应关系；只有大模型能做这件事。所以这里固定读 engine.openai 那组配置，
和当前选中的翻译引擎无关。
"""

from __future__ import annotations

import html
import random
import re
import time
import urllib.parse
import urllib.request
from typing import Optional

from translator import Result, TranslationError, _http_json, _opener, clean_output

LANGS = ("Python", "C", "C++", "Java")
TARGET = "code"  # 浮窗拿它当 target_lang 的占位值

SYSTEM_PROMPT = (
    "你是资深程序员。用户会给你一个编程概念（中文或英文都可能），"
    "请给出同一个概念在 Python、C、C++、Java 四门语言下的最小示例。\n"
    "严格按下面的格式输出，四段之间空一行，段外不要写任何多余的文字；"
    "不要 markdown 代码围栏，也就是不要出现三个反引号：\n"
    "Python\n<代码>\n\n"
    "C\n<代码>\n\n"
    "C++\n<代码>\n\n"
    "Java\n<代码>\n"
    "每段代码不超过 8 行，只保留体现这个概念的语句：不要 main、"
    "不要 include/import、不要注释、不要打印输出。"
    "如果这门语言里确实没有对应写法，这一段只写一行「无直接对应」。"
)

MAX_CHARS = 1800  # 浮窗里的结果上限，超出会截断


def _strip_fences(text: str) -> str:
    """模型有时还是会加 ```python 围栏，浮窗里显示出来很难看，直接丢掉这几行。"""
    keep = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
    return "\n".join(keep).strip()


def config_of(cfg: dict) -> dict:
    return (cfg.get("engine") or {}).get("openai") or {}


def available(cfg: dict) -> bool:
    o = config_of(cfg)
    return bool(o.get("api_key") and o.get("model") and o.get("base_url"))


def generate(term: str, cfg: dict) -> Result:
    """调大模型生成四段代码。失败抛 TranslationError（文案可直接给用户看）。"""
    o = config_of(cfg)
    if not o.get("api_key") or not o.get("model") or not o.get("base_url"):
        raise TranslationError(
            "F1 要大模型：请到 设置 → 翻译引擎 → OpenAI 兼容 "
            "填好 Base URL、模型名和 API Key"
        )

    t0 = time.monotonic()
    data = _http_json(
        f"{str(o['base_url']).rstrip('/')}/chat/completions",
        payload={
            "model": o["model"],
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": term},
            ],
        },
        headers={"Authorization": f"Bearer {o['api_key']}"},
        timeout=50,
        proxy=(cfg.get("proxy") or None),
    )

    try:
        out = data["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, TypeError):
        raise TranslationError(f"接口返回格式不符：{str(data)[:160]}")
    if not out:
        raise TranslationError("模型返回了空内容")

    out = _strip_fences(clean_output(out))
    if len(out) > MAX_CHARS:
        out = out[:MAX_CHARS] + "\n…（已截断）"

    return Result(
        text=out,
        target_lang=TARGET,
        source_lang="auto",
        engine="大模型",
        elapsed_ms=int((time.monotonic() - t0) * 1000),
    )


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


def query_of(term: str, cfg: dict) -> str | None:
    """拼出真正要搜的词：默认在前面补 search.lang（默认 python）。

    语言放在前面而不是后面：实测必应对"装饰器 python"会把"装饰器"当成
    "装饰"（满屏装修公司），对"python 装饰器"才给真正的技术文章。
    词里已经带语言名时就不重复拼。
    """
    base = " ".join(term.split())
    if not base:
        return None
    # 纯英文的术语本身就是编程词（decorator、RAII、list comprehension），
    # 再拼语言反而把关键词稀释掉；只有中文词才需要语言来锚定语境。
    if not re.search(r"[\u4e00-\u9fff]", base):
        return base
    if any(h in base.lower() for h in _LANG_HINTS):
        return base
    lang = str(((cfg.get("search") or {}).get("lang")) or "").strip()
    if not lang:
        return base
    spec = cfg.get("search") or {}
    pos = str(spec.get("lang_pos") or "prefix").strip().lower()
    return f"{base} {lang}" if pos == "suffix" else f"{lang} {base}"


def search_url(term: str, cfg: dict) -> str:
    """F2 的搜索地址（失败提示里用，方便用户手动核对）。"""
    spec = cfg.get("search") or {}
    engine = (spec.get("engine") or "baidu").strip().lower()
    q = urllib.parse.quote_plus(query_of(term, cfg) or term)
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


def _fetch_baidu(term: str, cfg: dict) -> list[dict]:
    """取百度结果。不带 cookie 连续请求几次就会被甩到"百度安全验证"页，
    所以每次换一组随机 BAIDUID/BIDUPSID；真被限了就隔半秒再试一次。"""
    url = search_url(term, cfg)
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


def search(term: str, cfg: dict) -> Result:
    """抓搜索结果直接回给浮窗。百度优先，被限流就自动换必应。"""
    query = query_of(term, cfg)
    if not query:
        raise TranslationError("选中的内容里没有可搜索的词")

    t0 = time.monotonic()
    url = search_url(term, cfg)
    source = "百度"
    items: list[dict] = []
    baidu_note = ""
    try:
        items = _fetch_baidu(term, cfg)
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
        target_lang=TARGET_SEARCH,
        source_lang="auto",
        engine=source.split("（")[0],
        elapsed_ms=int((time.monotonic() - t0) * 1000),
    )


