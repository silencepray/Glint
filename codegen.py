# -*- coding: utf-8 -*-
"""F1：把一个编程概念拆成 Python / C / C++ / Java 四段示例代码。

为什么不用现成的翻译引擎：MyMemory 和百度都是"逐句对译"，讲不出跨语言
的对应关系；只有大模型能做这件事。所以这里固定读 engine.openai 那组配置，
和当前选中的翻译引擎无关。
"""

from __future__ import annotations

import time
from typing import Optional

from translator import Result, TranslationError, _http_json, clean_output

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


def search_url(term: str, cfg: dict) -> str:
    """F2 的搜索地址。默认百度，可在 config.json 的 search.engine 改。"""
    import urllib.parse

    q = urllib.parse.quote_plus(" ".join(term.split()))
    spec = cfg.get("search") or {}
    engine = (spec.get("engine") or "baidu").strip().lower()
    templates = {
        "baidu": "https://www.baidu.com/s?wd={q}",
        "bing": "https://www.bing.com/search?q={q}",
        "google": "https://www.google.com/search?q={q}",
        "duckduckgo": "https://duckduckgo.com/?q={q}",
    }
    tpl = spec.get("url_template") or templates.get(engine) or templates["baidu"]
    return tpl.replace("{q}", q)


def open_search(term: str, cfg: dict) -> str:
    """用系统默认浏览器打开搜索页，返回实际打开的 URL（失败抛异常）。

    优先走 os.startfile（ShellExecute，立刻返回）；打包成 exe 后
    webbrowser 枚举注册表找浏览器会卡住 worker 线程，只当兜底。
    """
    import webbrowser
    import os

    url = search_url(term, cfg)
    errors: list[str] = []
    try:
        os.startfile(url)  # noqa: S606 - Windows 专用，这里就是要交给默认浏览器
        return url
    except Exception as e:  # noqa: BLE001
        errors.append(f"startfile: {e}")
    try:
        if webbrowser.open(url, new=2):
            return url
    except Exception as e:  # noqa: BLE001
        errors.append(f"webbrowser: {e}")
    raise TranslationError("没能打开浏览器：" + "；".join(errors))
