# -*- coding: utf-8 -*-
"""
翻译层
======
把"翻译"抽象成一个可插拔接口：任何引擎只要实现
`translate(text, target_lang) -> Result` 就能接入。

内置引擎：
    mymemory  —— 免密钥、开箱即用（默认），适合验证整条链路
    openai    —— 任何 OpenAI 兼容接口（豆包 / DeepSeek / Kimi / 本地 Ollama），质量最好
    baidu     —— 百度翻译开放平台，国内稳定
    deepl     —— DeepL，欧美语言互译质量最好，国内要配代理
    youdao    —— 有道智云，中文语境顺，词库强
    caiyun    —— 彩云小译，中英日之间最自然

多套密钥：baidu / deepl / youdao 都支持一次配多组凭证，撞到额度或限流
就自动换下一组重试一次——公共免费额度的场景里，这比让用户手动重试有用。

设计要点：
1. 语言检测放在本地做（启发式），不发额外请求，也避免多一次网络延迟。
2. 长文本按句子边界分段，避免触发接口的单次长度限制。
3. 结果带 LRU 缓存，重复选中同一段文字不再产生请求。
"""

from __future__ import annotations

import hashlib
import html
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Optional

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)


# --------------------------------------------------------------------------
# 数据结构
# --------------------------------------------------------------------------


@dataclass
class Result:
    """一次翻译的完整结果。"""

    text: str                      # 译文
    target_lang: str               # 目标语言
    source_lang: str = "auto"      # 源语言（检测或用户指定）
    engine: str = ""               # 哪个引擎产出的
    elapsed_ms: int = 0            # 耗时
    skipped: bool = False          # True 表示"已经是目标语言"，未真正翻译
    error: str = ""                # 非空表示失败


class TranslationError(Exception):
    """引擎抛出的可展示错误。"""


# 除 \n \t 之外的控制字符交给引擎会出各种怪问题，回来时也顺手清掉
def clean_output(text: str) -> str:
    """反转义 HTML 实体，去掉控制字符。"""
    text = html.unescape(text or "")
    text = "".join(ch for ch in text if ch in ("\n", "\t") or ord(ch) >= 32)
    return text.strip()


# --------------------------------------------------------------------------
# 语言标识与检测
# --------------------------------------------------------------------------

from langs import (
    LANGUAGES,
    baidu_code,
    caiyun_trans_type,
    deepl_code,
    detect_lang,
    lang_name,
    lang_name_en,
    mymemory_code,
    youdao_code,
)


def lang_name_of(code: str) -> str:
    """兼容旧调用名。"""
    return lang_name(code)



# --------------------------------------------------------------------------
# 文本分段
# --------------------------------------------------------------------------

# 在句末标点之后切开，标点留在前一段
_SENTENCE_END = re.compile(r"(?<=[。！？；.!?;\n])")


def chunk_text(text: str, limit: int = 420) -> list[str]:
    """
    按句子边界把长文本切成若干块，每块不超过 limit 个字符。
    尽量不切断句子；单句本身超长时才硬切。
    """
    if len(text) <= limit:
        return [text]

    raw = [p for p in _SENTENCE_END.split(text) if p]
    chunks: list[str] = []
    buf = ""

    for piece in raw:
        if len(piece) > limit:
            # 先把 buf 落盘
            if buf:
                chunks.append(buf)
                buf = ""
            # 超长句硬切
            for i in range(0, len(piece), limit):
                seg = piece[i : i + limit]
                if len(seg) == limit and i + limit < len(piece):
                    chunks.append(seg)
                else:
                    buf = seg
            continue

        if len(buf) + len(piece) > limit:
            chunks.append(buf)
            buf = piece
        else:
            buf += piece

    if buf:
        chunks.append(buf)
    return chunks or [text]


# --------------------------------------------------------------------------
# HTTP 小工具
# --------------------------------------------------------------------------


def _opener(proxy: Optional[str] = None) -> urllib.request.OpenerDirector:
    if proxy:
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        return urllib.request.build_opener(handler)
    return urllib.request.build_opener()


def _http_json(
    url: str,
    *,
    params: Optional[dict] = None,
    payload: Optional[dict] = None,
    headers: Optional[dict] = None,
    timeout: float = 12.0,
    proxy: Optional[str] = None,
) -> dict:
    if params:
        url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)

    data = None
    hdrs = {"User-Agent": UA, "Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    if headers:
        hdrs.update(headers)

    req = urllib.request.Request(url, data=data, headers=hdrs, method="POST" if data else "GET")
    try:
        with _opener(proxy).open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:200] if e.fp else ""
        raise TranslationError(f"接口返回 HTTP {e.code}{('：' + detail) if detail else ''}") from None
    except urllib.error.URLError as e:
        raise TranslationError(f"网络不可达（{e.reason}）") from None
    except TimeoutError:
        raise TranslationError("请求超时") from None

    try:
        return json.loads(body)
    except json.JSONDecodeError:
        raise TranslationError(f"接口返回非 JSON：{body[:120]}") from None


def _http_form(
    url: str,
    *,
    fields: dict,
    headers: Optional[dict] = None,
    timeout: float = 12.0,
    proxy: Optional[str] = None,
) -> dict:
    """表单提交（DeepL / 有道都是 application/x-www-form-urlencoded）。"""
    data = urllib.parse.urlencode(fields).encode("utf-8")
    hdrs = {
        "User-Agent": UA,
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
    }
    if headers:
        hdrs.update(headers)

    req = urllib.request.Request(url, data=data, headers=hdrs, method="POST")
    try:
        with _opener(proxy).open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:200] if e.fp else ""
        raise TranslationError(f"接口返回 HTTP {e.code}{('：' + detail) if detail else ''}") from None
    except urllib.error.URLError as e:
        raise TranslationError(f"网络不可达（{e.reason}）") from None
    except TimeoutError:
        raise TranslationError("请求超时") from None

    try:
        return json.loads(body)
    except json.JSONDecodeError:
        raise TranslationError(f"接口返回非 JSON：{body[:120]}") from None


# 这些字样出现时按"这组密钥的额度没了"处理，换下一组再试
_QUOTA_HINTS = (
    "quota", "limit", "rate", "too many", "额度", "余额", "超出", "超过",
    "character_limit", "54003", "54004", "411", "412",
)


def _looks_like_quota(msg: str) -> bool:
    low = (msg or "").casefold()
    return any(h.casefold() in low for h in _QUOTA_HINTS)


class _Rotator:
    """一组凭证里按顺序轮换。

    只有一个候选时 rotate() 返回 False，调用方就不会白试第二遍。
    """

    def __init__(self, items: list[dict]):
        self.items = [i for i in items if i]
        self.index = 0

    def __bool__(self) -> bool:
        return bool(self.items)

    def current(self) -> dict:
        return self.items[self.index % len(self.items)] if self.items else {}

    def rotate(self) -> bool:
        if len(self.items) < 2:
            return False
        self.index = (self.index + 1) % len(self.items)
        return True


def _with_rotation(rotator: _Rotator, one_call):
    """拿当前凭证调一次；撞额度就换下一组，最多把整组试完。"""
    attempts = max(1, len(rotator.items) if rotator else 1)
    last: Optional[TranslationError] = None
    for _ in range(attempts):
        try:
            return one_call(rotator.current() if rotator else {})
        except TranslationError as e:
            last = e
            if not _looks_like_quota(str(e)) or not rotator or not rotator.rotate():
                raise
            logging.warning("引擎额度用尽，换下一组密钥重试：%s", e)
    raise last or TranslationError("没有可用的密钥")


# --------------------------------------------------------------------------
# 引擎
# --------------------------------------------------------------------------


class BaseEngine:
    name = "base"

    def translate(self, text: str, target_lang: str, source_lang: str = "auto") -> Result:
        raise NotImplementedError

    # 供子类复用的收尾逻辑
    def _finish(self, text: str, target: str, source: str, t0: float) -> Result:
        return Result(
            text=clean_output(text),
            target_lang=target,
            source_lang=source,
            engine=self.name,
            elapsed_ms=int((time.monotonic() - t0) * 1000),
        )


class MyMemoryEngine(BaseEngine):
    """
    MyMemory 免费接口：无需注册即可用，适合开箱验证。
    限制：单次约 500 字节、匿名有每日额度。长文本会自动分段。
    """

    name = "mymemory"
    ENDPOINT = "https://api.mymemory.translated.net/get"
    CHUNK = 380

    def __init__(self, email: str = "", proxy: Optional[str] = None):
        self.email = (email or "").strip()
        self.proxy = proxy

    def _one(self, text: str, target: str, source: str) -> Optional[str]:
        """返回译文；返回 None 表示接口认为"原文就是目标语言"，无需翻译。"""
        dst = mymemory_code(target)
        src = "Autodetect" if source in ("auto", "", None) else mymemory_code(source)

        params = {"q": text, "langpair": f"{src}|{dst}"}
        if self.email:
            params["de"] = self.email

        data = _http_json(self.ENDPOINT, params=params, timeout=12, proxy=self.proxy)

        status = data.get("responseStatus")
        translated = ((data.get("responseData") or {}).get("translatedText") or "").strip()
        details = (data.get("responseDetails") or "").strip()

        # 源语言与目标语言相同时，MyMemory 不翻译，而是回这句提示。
        # 这不是故障：用户选中的本来就是目标语言，原样显示即可。
        if "PLEASE SELECT TWO DISTINCT LANGUAGES" in (translated + " " + details).upper():
            return None

        if data.get("quotaFinished"):
            raise TranslationError("MyMemory 今日免费额度已用完，请切换到其他引擎")
        if status not in (200, "200", None) or not translated:
            msg = details or f"responseStatus={status}"
            raise TranslationError(f"MyMemory 返回异常：{msg}")

        # 接口偶尔会回 "PLEASE SELECT TWO DISTINCT LANGUAGES" 之类的提示语
        if "MYMEMORY WARNING" in translated.upper():
            raise TranslationError("MyMemory 限流，请稍后重试或切换引擎")

        return translated

    def translate(self, text: str, target_lang: str, source_lang: str = "auto") -> Result:
        t0 = time.monotonic()
        if source_lang == "auto":
            source_lang = detect_lang(text)

        # 源语言 == 目标语言，不必发请求
        if source_lang == target_lang:
            return Result(
                text=text, target_lang=target_lang, source_lang=source_lang,
                engine=self.name, elapsed_ms=0, skipped=True,
            )

        chunks = chunk_text(text, self.CHUNK)
        parts = [self._one(c, target_lang, source_lang) for c in chunks]

        # 全都判成"已经是目标语言"，说明本地检测只是没认出这段符号很多的文本
        if all(p is None for p in parts):
            return Result(
                text=text, target_lang=target_lang, source_lang=source_lang,
                engine=self.name, elapsed_ms=int((time.monotonic() - t0) * 1000), skipped=True,
            )

        merged = "".join(p if p is not None else c for p, c in zip(parts, chunks))
        return self._finish(merged, target_lang, source_lang, t0)


class OpenAICompatEngine(BaseEngine):
    """
    任何 OpenAI 兼容的 /chat/completions 接口。
    用大模型做翻译的好处：能听懂上下文、术语、语气；缺点是要花钱和配 key。
    """

    name = "openai"

    SYSTEM_PROMPT = (
        "你是专业翻译。把用户给出的文本翻译成{target}。"
        "要求：只输出译文本身，不要解释、不要加引号、不要重复原文；"
        "保留原文的换行与段落结构；专有名词按通行译法处理；"
        "如果原文已是{target}，原样返回。"
    )

    def __init__(self, base_url: str, api_key: str, model: str,
                 temperature: float = 0.0, proxy: Optional[str] = None):
        if not api_key:
            raise TranslationError("openai 引擎缺少 api_key")
        if not model:
            raise TranslationError("openai 引擎缺少 model")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.temperature = temperature
        self.proxy = proxy

    def translate(self, text: str, target_lang: str, source_lang: str = "auto") -> Result:
        t0 = time.monotonic()
        if source_lang == "auto":
            source_lang = detect_lang(text)
        if source_lang == target_lang:
            return Result(text=text, target_lang=target_lang, source_lang=source_lang,
                          engine=self.name, elapsed_ms=0, skipped=True)

        target_name = lang_name(target_lang)
        data = _http_json(
            f"{self.base_url}/chat/completions",
            payload={
                "model": self.model,
                "temperature": self.temperature,
                "messages": [
                    {"role": "system", "content": self.SYSTEM_PROMPT.format(target=target_name)},
                    {"role": "user", "content": text},
                ],
            },
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=40,
            proxy=self.proxy,
        )

        try:
            out = data["choices"][0]["message"]["content"].strip()
        except (KeyError, IndexError, TypeError):
            raise TranslationError(f"接口返回格式不符：{json.dumps(data)[:160]}")
        if not out:
            raise TranslationError("模型返回了空内容")

        return self._finish(out, target_lang, source_lang, t0)


class BaiduEngine(BaseEngine):
    """百度翻译开放平台（通用文本翻译）。"""

    name = "baidu"
    ENDPOINT = "https://fanyi-api.baidu.com/api/trans/vip/translate"
    CHUNK = 1800

    def __init__(self, appid: str, secret: str, proxy: Optional[str] = None,
                 credentials: Optional[list[dict]] = None):
        creds = list(credentials or [])
        if appid and secret:
            creds.insert(0, {"appid": appid, "secret": secret})
        # 配置里可能重复写第一组，去重后只留有效项
        seen, uniq = set(), []
        for c in creds:
            pair = (c.get("appid", ""), c.get("secret", ""))
            if pair[0] and pair[1] and pair not in seen:
                seen.add(pair)
                uniq.append(c)
        if not uniq:
            raise TranslationError("baidu 引擎缺少 appid / secret")
        self.keys = _Rotator(uniq)
        self.proxy = proxy

    def _one(self, cred: dict, text: str, target: str, source: str) -> str:
        salt = str(int(time.time() * 1000))
        raw = cred["appid"] + text + salt + cred["secret"]
        sign = hashlib.md5(raw.encode("utf-8")).hexdigest()

        data = _http_json(
            self.ENDPOINT,
            params={
                "q": text,
                "from": "auto" if source in ("auto", "", None) else baidu_code(source),
                "to": baidu_code(target),
                "appid": cred["appid"],
                "salt": salt,
                "sign": sign,
            },
            timeout=12,
            proxy=self.proxy,
        )

        if data.get("error_code") not in (None, "0", 0, "52000"):
            raise TranslationError(f"百度接口错误 {data.get('error_code')}：{data.get('error_msg')}")

        rows = data.get("trans_result") or []
        if not rows:
            raise TranslationError("百度接口未返回译文")
        return "\n".join(r.get("dst", "") for r in rows)

    def translate(self, text: str, target_lang: str, source_lang: str = "auto") -> Result:
        t0 = time.monotonic()
        if source_lang == "auto":
            source_lang = detect_lang(text)
        if source_lang == target_lang:
            return Result(text=text, target_lang=target_lang, source_lang=source_lang,
                          engine=self.name, elapsed_ms=0, skipped=True)
        chunks = chunk_text(text, self.CHUNK)
        parts = [
            _with_rotation(self.keys, lambda c, ch=ch: self._one(c, ch, target_lang, source_lang))
            for ch in chunks
        ]
        return self._finish("\n".join(parts), target_lang, source_lang, t0)


class DeepLEngine(BaseEngine):
    """DeepL。免费版 key 以 :fx 结尾，接口域名也不同，这里按 key 自动挑。"""

    name = "deepl"
    FREE_ENDPOINT = "https://api-free.deepl.com/v2/translate"
    PAID_ENDPOINT = "https://api.deepl.com/v2/translate"
    CHUNK = 4000

    def __init__(self, keys: list[str], proxy: Optional[str] = None,
                 endpoint: str = ""):
        clean = [k.strip() for k in keys if k and k.strip()]
        if not clean:
            raise TranslationError("deepl 引擎缺少 api key")
        self.keys = _Rotator([{"key": k} for k in clean])
        self.proxy = proxy
        self.endpoint = endpoint.strip()

    def endpoint_for(self, key: str) -> str:
        if self.endpoint:
            return self.endpoint
        return self.FREE_ENDPOINT if key.endswith(":fx") else self.PAID_ENDPOINT

    def _one(self, cred: dict, text: str, target: str, source: str) -> str:
        key = cred["key"]
        fields = {"text": text, "target_lang": deepl_code(target) or target.upper()}
        src = deepl_code(source)
        if src:
            fields["source_lang"] = src
        data = _http_form(
            self.endpoint_for(key),
            fields=fields,
            headers={"Authorization": f"DeepL-Auth-Key {key}"},
            timeout=20,
            proxy=self.proxy,
        )
        rows = data.get("translations") or []
        if not rows:
            # DeepL 超额/欠费时回的是 {"message": "..."}，把它带出来，
            # 上层才能认出这是额度问题并换下一组 key
            msg = data.get("message") or data.get("detail") or "未返回译文"
            raise TranslationError(f"DeepL：{msg}")
        return "".join(r.get("text", "") for r in rows)

    def translate(self, text: str, target_lang: str, source_lang: str = "auto") -> Result:
        t0 = time.monotonic()
        if source_lang == "auto":
            source_lang = detect_lang(text)
        if source_lang == target_lang:
            return Result(text=text, target_lang=target_lang, source_lang=source_lang,
                          engine=self.name, elapsed_ms=0, skipped=True)
        chunks = chunk_text(text, self.CHUNK)
        parts = [
            _with_rotation(self.keys, lambda c, ch=ch: self._one(c, ch, target_lang, source_lang))
            for ch in chunks
        ]
        return self._finish("".join(parts), target_lang, source_lang, t0)


def youdao_sign(app_key: str, query: str, salt: str, curtime: str, app_secret: str) -> str:
    """有道智云 v3 签名：sha256(appKey + truncate(q) + salt + curtime + appSecret)。

    truncate 规则：长度 ≤20 取原文，否则取前 10 + 长度 + 后 10。
    """
    n = len(query)
    short = query if n <= 20 else query[:10] + str(n) + query[-10:]
    return hashlib.sha256((app_key + short + salt + curtime + app_secret).encode("utf-8")).hexdigest()


class YoudaoEngine(BaseEngine):
    """有道智云文本翻译（v3 签名）。"""

    name = "youdao"
    ENDPOINT = "https://openapi.youdao.com/api"
    CHUNK = 1800

    def __init__(self, app_key: str = "", app_secret: str = "",
                 credentials: Optional[list[dict]] = None,
                 proxy: Optional[str] = None):
        creds = list(credentials or [])
        if app_key and app_secret:
            creds.insert(0, {"app_key": app_key, "app_secret": app_secret})
        seen, uniq = set(), []
        for c in creds:
            pair = (c.get("app_key", ""), c.get("app_secret", ""))
            if pair[0] and pair[1] and pair not in seen:
                seen.add(pair)
                uniq.append(c)
        if not uniq:
            raise TranslationError("youdao 引擎缺少 app_key / app_secret")
        self.keys = _Rotator(uniq)
        self.proxy = proxy

    def _one(self, cred: dict, text: str, target: str, source: str) -> str:
        salt = str(int(time.time() * 1000))
        curtime = str(int(time.time()))
        fields = {
            "q": text,
            "from": "auto" if source in ("auto", "", None) else youdao_code(source),
            "to": youdao_code(target),
            "appKey": cred["app_key"],
            "salt": salt,
            "sign": youdao_sign(cred["app_key"], text, salt, curtime, cred["app_secret"]),
            "signType": "v3",
            "curtime": curtime,
        }
        data = _http_form(self.ENDPOINT, fields=fields, timeout=15, proxy=self.proxy)

        code = str(data.get("errorCode", "0"))
        if code != "0":
            raise TranslationError(f"有道接口错误 {code}：{_youdao_error(code)}")
        rows = data.get("translation") or []
        if not rows:
            raise TranslationError("有道接口未返回译文")
        return "\n".join(str(r) for r in rows)

    def translate(self, text: str, target_lang: str, source_lang: str = "auto") -> Result:
        t0 = time.monotonic()
        if source_lang == "auto":
            source_lang = detect_lang(text)
        if source_lang == target_lang:
            return Result(text=text, target_lang=target_lang, source_lang=source_lang,
                          engine=self.name, elapsed_ms=0, skipped=True)
        chunks = chunk_text(text, self.CHUNK)
        parts = [
            _with_rotation(self.keys, lambda c, ch=ch: self._one(c, ch, target_lang, source_lang))
            for ch in chunks
        ]
        return self._finish("\n".join(parts), target_lang, source_lang, t0)


_Youdao_ERRORS = {
    "101": "缺少必填参数",
    "102": "不支持的语言类型",
    "103": "翻译文本过长",
    "108": "appKey 无效（应用未上线或填错）",
    "110": "无相关服务的有效实例",
    "111": "开发者账号无效",
    "112": "服务不支持该语言",
    "201": "解密失败，请检查 appSecret",
    "202": "签名校验失败",
    "401": "账户余额不足",
    "411": "访问频率受限",
}


def _youdao_error(code: str) -> str:
    return _Youdao_ERRORS.get(code, "未知错误")


class CaiyunEngine(BaseEngine):
    """彩云小译：中/英/日之间互译最自然，其他语言组合它会直接拒绝。"""

    name = "caiyun"
    ENDPOINT = "https://api.interpreter.caiyunai.com/v1/translator"

    def __init__(self, token: str, proxy: Optional[str] = None):
        if not (token or "").strip():
            raise TranslationError("caiyun 引擎缺少 token")
        self.token = token.strip()
        self.proxy = proxy

    def _one(self, text: str, target: str, source: str) -> str:
        trans_type = caiyun_trans_type(source, target)
        if not trans_type:
            raise TranslationError(
                f"彩云只支持中/英/日互译，翻译成 {lang_name(target)} 请换其他引擎"
            )
        data = _http_json(
            self.ENDPOINT,
            payload={
                "source": [text],
                "trans_type": trans_type,
                "request_id": f"glint-{int(time.time() * 1000)}",
                "detect": True,
            },
            headers={"x-authorization": f"token {self.token}"},
            timeout=20,
            proxy=self.proxy,
        )
        rows = data.get("target") or []
        if not rows:
            msg = data.get("message") or "彩云未返回译文"
            raise TranslationError(f"彩云：{msg}")
        return "".join(str(r) for r in rows)

    def translate(self, text: str, target_lang: str, source_lang: str = "auto") -> Result:
        t0 = time.monotonic()
        if source_lang == "auto":
            source_lang = detect_lang(text)
        if source_lang == target_lang:
            return Result(text=text, target_lang=target_lang, source_lang=source_lang,
                          engine=self.name, elapsed_ms=0, skipped=True)
        return self._finish(self._one(text, target_lang, source_lang),
                            target_lang, source_lang, t0)


class CachedEngine(BaseEngine):
    """
    给任意引擎套一层进程内缓存。

    划词场景里"反复选中同一句"很常见，缓存能同时省额度、省延迟。
    """

    name = "cached"

    def __init__(self, inner: BaseEngine, maxsize: int = 256):
        self.inner = inner
        self.name = inner.name
        self.maxsize = maxsize
        self._store: "dict[tuple[str, str], Result]" = {}
        self._order: list[tuple[str, str]] = []

    def translate(self, text: str, target_lang: str, source_lang: str = "auto") -> Result:
        key = (text, target_lang)
        hit = self._store.get(key)
        if hit is not None:
            return Result(
                text=hit.text, target_lang=hit.target_lang, source_lang=hit.source_lang,
                engine=hit.engine, elapsed_ms=0, skipped=hit.skipped, error=hit.error,
            )

        result = self.inner.translate(text, target_lang, source_lang)
        if not result.error:
            self._store[key] = result
            self._order.append(key)
            while len(self._order) > self.maxsize:
                self._store.pop(self._order.pop(0), None)
        return result


# --------------------------------------------------------------------------
# 工厂
# --------------------------------------------------------------------------


def build_engine(cfg: dict, name: Optional[str] = None) -> BaseEngine:
    """按配置构造引擎；配置不完整时抛出 TranslationError，由上层展示给用户。

    name 用来临时指定另一个引擎（对照模式要同时持有两个主引擎之外的实例）。
    """
    spec = cfg.get("engine", {}) or {}
    name = (name or spec.get("name") or "mymemory").lower()
    proxy = spec.get("proxy") or None

    if name == "mymemory":
        sub = spec.get("mymemory", {}) or {}
        engine: BaseEngine = MyMemoryEngine(email=sub.get("email", ""), proxy=proxy)
    elif name in ("openai", "llm", "ark", "deepseek", "ollama"):
        sub = spec.get("openai", {}) or {}
        engine = OpenAICompatEngine(
            base_url=sub.get("base_url", "https://api.openai.com/v1"),
            api_key=sub.get("api_key", ""),
            model=sub.get("model", ""),
            temperature=float(sub.get("temperature", 0.0)),
            proxy=proxy,
        )
    elif name == "baidu":
        sub = spec.get("baidu", {}) or {}
        engine = BaiduEngine(
            sub.get("appid", ""), sub.get("secret", ""), proxy=proxy,
            credentials=sub.get("credentials") or [],
        )
    elif name == "deepl":
        sub = spec.get("deepl", {}) or {}
        keys = list(sub.get("keys") or [])
        if sub.get("key"):
            keys.insert(0, sub["key"])
        engine = DeepLEngine(keys, proxy=proxy, endpoint=sub.get("endpoint", ""))
    elif name == "youdao":
        sub = spec.get("youdao", {}) or {}
        engine = YoudaoEngine(
            sub.get("app_key", ""), sub.get("app_secret", ""),
            credentials=sub.get("credentials") or [], proxy=proxy,
        )
    elif name == "caiyun":
        sub = spec.get("caiyun", {}) or {}
        engine = CaiyunEngine(sub.get("token", ""), proxy=proxy)
    else:
        raise TranslationError(f"未知引擎：{name}")

    return CachedEngine(engine)


def parse_credentials(text: str, fields: tuple[str, ...]) -> list[dict]:
    """把设置页里"一行一套密钥"的多行文本解析成凭证列表。

    每一行按逗号/制表符/空白切分，字段数不够的行直接跳过——宁可少一组密钥，
    也不要把半行的东西当凭证发出去（发出去的后果是 401，看着像密钥错）。
    多套密钥的用途只有一个：当前这套被限流/额度用尽时自动换下一套。
    """
    out: list[dict] = []
    for raw in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in re.split(r"[,，\t]+|\s{2,}", line) if p.strip()]
        if len(parts) < len(fields) and len(parts) == 1 and len(fields) > 1:
            # 单空格分隔也认（有人习惯 "appid secret" 直接粘过来）
            parts = [p for p in re.split(r"\s+", parts[0]) if p]
        if len(parts) < len(fields):
            continue
        cred = {k: v for k, v in zip(fields, parts)}
        if all(cred[k] for k in fields) and cred not in out:
            out.append(cred)
    return out


def format_credentials(creds: list[dict], fields: tuple[str, ...]) -> str:
    """反向：把配置里的凭证列表还原成多行文本，设置页打开时用。"""
    lines = []
    for cred in creds or []:
        if not isinstance(cred, dict):
            continue
        values = [str(cred.get(f, "") or "") for f in fields]
        if all(values):
            lines.append(",".join(values))
    return "\n".join(lines)


def primary_engine_name(cfg: dict) -> str:
    spec = cfg.get("engine", {}) or {}
    return (spec.get("name") or "mymemory").strip().lower()


def compare_engine_name(cfg: dict) -> str:
    """对照引擎的名字；空串表示没开对照。

    和主引擎同名时也当作没开——两边调同一个接口只会得到两段一样的译文，
    还白白多占一次限流额度。
    """
    spec = cfg.get("engine", {}) or {}
    name = (spec.get("compare") or "").strip().lower()
    if not name or name == primary_engine_name(cfg):
        return ""
    return name


def build_compare_engine(cfg: dict) -> Optional["BaseEngine"]:
    """构造对照引擎；没配或者建不起来就返回 None（对照只是锦上添花，不该拖垮翻译）。"""
    name = compare_engine_name(cfg)
    if not name:
        return None
    try:
        return build_engine(cfg, name=name)
    except TranslationError:
        return None


def translate_with_fallback(
    engine: BaseEngine,
    fallback: Optional[BaseEngine],
    text: str,
    target_lang: str,
) -> tuple[Result, bool]:
    """主引擎失败时，用配好的第二个引擎再试一次。

    返回 (结果, 是否用了兜底)。只对 TranslationError 兜底——网络超时、
    限流、密钥失效都属于这一类；其它异常是真 bug，吞掉只会更难查。
    fallback 也失败时把它的错误抛出去，因为那句错误通常更接近用户能懂的原因。
    """
    try:
        return engine.translate(text, target_lang), False
    except TranslationError as e:
        if fallback is None:
            raise
        logging.warning("主引擎 %s 失败，改用 %s 兜底：%s",
                        getattr(engine, "name", "?"), getattr(fallback, "name", "?"), e)
        result = fallback.translate(text, target_lang)
        logging.info("兜底成功：%s %sms", result.engine, result.elapsed_ms)
        return result, True


# --------------------------------------------------------------------------
# 自测：python translator.py "hello world" zh-CN
# --------------------------------------------------------------------------

if __name__ == "__main__":
    import sys

    sample = sys.argv[1] if len(sys.argv) > 1 else "The quick brown fox jumps over the lazy dog."
    target = sys.argv[2] if len(sys.argv) > 2 else "zh-CN"

    print(f"原文: {sample}")
    print(f"检测语言: {detect_lang(sample)}")
    r = MyMemoryEngine().translate(sample, target)
    print(f"[{r.engine}] {r.source_lang} -> {r.target_lang}  {r.elapsed_ms}ms")
    print(f"译文: {r.text}")
