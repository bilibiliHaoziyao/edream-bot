"""联网搜索与网页抓取：供内置 web_search / web_fetch 工具复用。

搜索后端由 ``search.backend`` 选择（博查 / Tavily / DeepSeek / 自定义），
后端调用失败一律转成面向模型的错误文本，不抛穿决策循环。
网页抓取带 SSRF 防护（每一跳重定向都校验公网地址）与体积、长度上限。
"""

from __future__ import annotations

import html.parser
import json
import logging
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

import httpx

from edream.config.loader import SearchConfig
from edream.net_safety import UnsafeURLError, ensure_public_url

logger = logging.getLogger("edream.search")

MAX_REDIRECTS = 5
_REDIRECT_STATUS = (301, 302, 303, 307, 308)
MAX_FETCH_BYTES = 2 * 1024 * 1024
_MAX_SNIPPET_CHARS = 400
_FETCH_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 EDreamBot"
)
BOCHA_URL = "https://api.bocha.cn/v1/web-search"
TAVILY_URL = "https://api.tavily.com/search"
DEEPSEEK_SEARCH_URL = "https://api.deepseek.com/v1/tools/search"


class SearchError(RuntimeError):
    """搜索 / 抓取失败；message 面向模型，不含密钥。"""


@dataclass(frozen=True)
class SearchHit:
    title: str
    url: str
    snippet: str = ""


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "***") if secret and secret in text else text


def _error_detail(body: bytes, secret: str) -> str:
    text = body.decode("utf-8", errors="replace")
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        data = None
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict) and error.get("message"):
            text = str(error["message"])
        elif isinstance(error, str) and error:
            text = error
        elif data.get("message"):
            text = str(data["message"])
    return _redact(" ".join(text.split())[:200], secret)


async def _post_json(
    url: str,
    *,
    payload: dict[str, Any],
    api_key: str,
    timeout: float,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    request_headers = {"Content-Type": "application/json"}
    if api_key:
        request_headers["Authorization"] = f"Bearer {api_key}"
    request_headers.update(headers or {})
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=True) as client:
            resp = await client.post(url, json=payload, headers=request_headers)
    except httpx.HTTPError as exc:
        raise SearchError(f"搜索请求失败：{type(exc).__name__}") from exc
    if resp.status_code >= 400:
        hint = "（API 密钥无效或未填）" if resp.status_code in (401, 403) else ""
        raise SearchError(
            f"搜索服务返回 HTTP {resp.status_code}{hint}: {_error_detail(resp.content, api_key)}"
        )
    try:
        data = resp.json()
    except ValueError as exc:
        raise SearchError("搜索服务响应不是合法 JSON") from exc
    if not isinstance(data, dict):
        raise SearchError("搜索服务响应结构异常")
    return data


def _parse_bocha(data: dict[str, Any]) -> list[SearchHit]:
    pages = ((data.get("data") or {}).get("webPages") or {}).get("value") or []
    hits: list[SearchHit] = []
    for item in pages if isinstance(pages, list) else []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("name") or "").strip()
        url = str(item.get("url") or "").strip()
        if not title or not url:
            continue
        snippet = str(item.get("summary") or item.get("snippet") or "").strip()
        hits.append(SearchHit(title, url, snippet))
    return hits


def _parse_tavily(data: dict[str, Any]) -> list[SearchHit]:
    results = data.get("results")
    hits: list[SearchHit] = []
    for item in results if isinstance(results, list) else []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        if not title or not url:
            continue
        hits.append(SearchHit(title, url, str(item.get("content") or "").strip()))
    return hits


def _parse_deepseek(data: dict[str, Any]) -> list[SearchHit]:
    results = data.get("results")
    hits: list[SearchHit] = []
    for item in results if isinstance(results, list) else []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        if not title or not url:
            continue
        snippet = str(item.get("summary") or item.get("snippet") or item.get("content") or "")
        hits.append(SearchHit(title, url, snippet.strip()))
    return hits


def _get_path(data: Any, path: str) -> Any:
    """按点路径取值；空路径返回原对象。"""
    node = data
    for part in [item for item in path.split(".") if item]:
        if isinstance(node, dict):
            node = node.get(part)
        else:
            return None
    return node


def _custom_headers(config: SearchConfig) -> dict[str, str]:
    headers: dict[str, str] = {}

    def _is_secret_key(key: str) -> bool:
        lowered = key.lower()
        return any(word in lowered for word in ("authorization", "api-key", "token", "secret", "key"))

    def _fill_secret(value: str) -> str:
        # 额外请求头里可用 {api_key} 占位符引用密钥，避免把 key 明文写两遍
        return value.replace("{api_key}", config.api_key) if config.api_key else value

    if config.api_key:
        header = config.auth_header.strip() or "Authorization"
        headers[header] = f"{config.auth_prefix}{config.api_key}"
    for line in config.extra_headers.splitlines():
        text = line.strip()
        if not text or ":" not in text:
            continue
        key, value = text.split(":", 1)
        key = key.strip()
        if not key:
            continue
        # 自定义头也支持 {api_key} 占位符；直接写出的密钥同样在配置里，不额外拦截
        headers[key] = _fill_secret(value.strip())
    return headers


async def _search_custom(config: SearchConfig, query: str, count: int) -> list[SearchHit]:
    base = config.base_url.rstrip("/")
    endpoint = f"{base}/{config.path.strip().lstrip('/')}" if config.path.strip() else base
    method = config.method.upper()
    headers = _custom_headers(config)
    params: dict[str, Any] = {}
    payload: dict[str, Any] = {}
    if config.query_field:
        if method == "GET":
            params[config.query_field] = query
        else:
            payload[config.query_field] = query
    if config.count_field:
        if method == "GET":
            params[config.count_field] = count
        else:
            payload[config.count_field] = count
    try:
        async with httpx.AsyncClient(timeout=config.timeout, trust_env=True) as client:
            if method == "GET":
                resp = await client.get(endpoint, params=params, headers=headers)
            else:
                resp = await client.post(endpoint, json=payload, headers=headers)
    except httpx.HTTPError as exc:
        raise SearchError(f"搜索请求失败：{type(exc).__name__}") from exc
    if resp.status_code >= 400:
        hint = "（API 密钥无效或未填）" if resp.status_code in (401, 403) else ""
        raise SearchError(
            f"搜索服务返回 HTTP {resp.status_code}{hint}: {_error_detail(resp.content, config.api_key)}"
        )
    try:
        data = resp.json()
    except ValueError as exc:
        raise SearchError("搜索服务响应不是合法 JSON") from exc
    items = _get_path(data, config.results_path)
    hits: list[SearchHit] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        title = str(_get_path(item, config.title_field) or "").strip()
        url = str(_get_path(item, config.url_field) or "").strip()
        snippet = (
            str(_get_path(item, config.snippet_field) or "").strip()
            if config.snippet_field.strip()
            else ""
        )
        if title and url:
            hits.append(SearchHit(title, url, snippet))
    return hits


async def search_web(
    config: SearchConfig,
    query: str,
    *,
    count: int | None = None,
    deepseek_key: str = "",
) -> list[SearchHit]:
    """按配置的搜索后端检索；后端未配置或调用失败抛 SearchError。"""
    text = (query or "").strip()
    if not text:
        raise SearchError("搜索关键词不能为空")
    backend = config.backend
    if backend == "off":
        raise SearchError(
            "联网搜索还没开启：请在管理面板「设置 → 配置 → 联网搜索」里选择搜索后端并填写密钥。"
        )
    limit = count if isinstance(count, int) and count > 0 else config.max_results
    limit = max(1, min(limit, 50))
    if backend == "bocha":
        if not config.api_key:
            raise SearchError("博查搜索需要先在「联网搜索」里填写 API 密钥。")
        data = await _post_json(
            BOCHA_URL,
            payload={"query": text, "count": limit, "summary": True, "freshness": "noLimit"},
            api_key=config.api_key,
            timeout=config.timeout,
        )
        return _parse_bocha(data)[:limit]
    if backend == "tavily":
        if not config.api_key:
            raise SearchError("Tavily 搜索需要先在「联网搜索」里填写 API 密钥。")
        data = await _post_json(
            TAVILY_URL,
            payload={"query": text, "max_results": limit, "search_depth": "basic"},
            api_key=config.api_key,
            timeout=config.timeout,
        )
        return _parse_tavily(data)[:limit]
    if backend == "deepseek":
        key = config.api_key or deepseek_key
        if not key:
            raise SearchError("DeepSeek 搜索需要填写 API 密钥，或在模型服务里配置 DeepSeek 服务。")
        data = await _post_json(
            DEEPSEEK_SEARCH_URL,
            payload={"query": text, "count": limit, "need_content": True},
            api_key=key,
            timeout=config.timeout,
        )
        return _parse_deepseek(data)[:limit]
    if backend == "custom":
        return (await _search_custom(config, text, limit))[:limit]
    raise SearchError(f"未知的搜索后端：{backend}")


def format_hits(query: str, hits: list[SearchHit], *, max_chars: int = 4000) -> str:
    """把搜索结果格式化成模型易读的文本；总长受限。"""
    if not hits:
        return f"没有搜到与「{query}」相关的结果。"
    lines = [f"「{query}」的搜索结果（共 {len(hits)} 条）："]
    for index, hit in enumerate(hits, 1):
        snippet = " ".join(hit.snippet.split())[:_MAX_SNIPPET_CHARS]
        lines.append(f"{index}. {hit.title}\n   {hit.url}" + (f"\n   {snippet}" if snippet else ""))
        if sum(len(line) for line in lines) > max_chars:
            lines.append("…（结果过多，已截断）")
            break
    return "\n".join(lines)


# ---------- 网页抓取 ----------


class _TextExtractor(html.parser.HTMLParser):
    """从 HTML 提取标题和正文；丢弃脚本、样式与不可见标签内容。"""

    _SKIP_TAGS = {"script", "style", "noscript", "svg", "template", "iframe"}
    _BLOCK_TAGS = {
        "p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
        "section", "article", "blockquote", "pre", "td", "th", "dt", "dd",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self._parts: list[str] = []
        self._skip_depth = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if tag == "title":
            self._in_title = True
        if tag in self._BLOCK_TAGS and self._skip_depth == 0:
            self._parts.append("\n")

    def handle_startendtag(self, tag: str, attrs: Any) -> None:
        if tag.lower() == "br" and self._skip_depth == 0:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title":
            self._in_title = False
            return
        if tag in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if tag in self._BLOCK_TAGS and self._skip_depth == 0:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
            return
        if self._skip_depth == 0:
            self._parts.append(data)

    def text(self) -> str:
        raw = "".join(self._parts)
        lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in raw.splitlines()]
        return "\n".join(line for line in lines if line)


def _html_to_text(body: str) -> tuple[str, str]:
    parser = _TextExtractor()
    try:
        parser.feed(body)
        parser.close()
    except Exception:  # noqa: BLE001 — 畸形 HTML 也要尽量返回已解析文本
        logger.debug("HTML 解析异常，返回已收集文本", exc_info=True)
    return " ".join(parser.title.split()), parser.text()


async def fetch_page(url: str, *, timeout: float = 15.0, max_chars: int = 6000) -> str:
    """抓取公开网页并返回标题 + 正文文本；带 SSRF 防护与体积上限。"""
    text_url = (url or "").strip()
    if not text_url.lower().startswith(("http://", "https://")):
        raise SearchError("网页链接必须以 http:// 或 https:// 开头")
    current = text_url
    body = b""
    content_type = ""
    try:
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            trust_env=True,
            headers={"User-Agent": _FETCH_UA, "Accept": "text/html,text/plain;q=0.9,*/*;q=0.5"},
        ) as client:
            for _ in range(MAX_REDIRECTS + 1):
                await ensure_public_url(current)
                async with client.stream("GET", current) as resp:
                    location = resp.headers.get("location")
                    if resp.status_code in _REDIRECT_STATUS and location:
                        current = urljoin(str(resp.url), location)
                        continue
                    resp.raise_for_status()
                    content_type = resp.headers.get("content-type", "").lower()
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in resp.aiter_bytes():
                        size += len(chunk)
                        if size > MAX_FETCH_BYTES:
                            break
                        chunks.append(chunk)
                    body = b"".join(chunks)
                break
            else:
                raise SearchError("网页重定向次数过多")
    except UnsafeURLError as exc:
        raise SearchError(f"网页地址不可访问：{exc}") from exc
    except httpx.HTTPStatusError as exc:
        raise SearchError(f"网页返回 HTTP {exc.response.status_code}") from exc
    except httpx.HTTPError as exc:
        raise SearchError(f"网页抓取失败：{type(exc).__name__}") from exc

    charset = "utf-8"
    match = re.search(r"charset=([\w-]+)", content_type)
    if match:
        charset = match.group(1)
    try:
        raw = body.decode(charset, errors="replace")
    except LookupError:
        raw = body.decode("utf-8", errors="replace")
    if "html" in content_type or raw.lstrip().lower().startswith(("<!doctype html", "<html")):
        title, text = _html_to_text(raw)
    else:
        title, text = "", "\n".join(line.strip() for line in raw.splitlines() if line.strip())
    if not text:
        raise SearchError("网页没有可提取的正文（可能是纯脚本页面或需要登录）")
    clipped = text[:max_chars] + ("\n…（正文过长，已截断）" if len(text) > max_chars else "")
    header = f"标题：{title}\n\n" if title else ""
    return header + clipped
