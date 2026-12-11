"""B 站公开 API 客户端：WBI 签名 + 热门列表 + 关键词搜索，失败抛 BilibiliAPIError。

风控对策（-352 拦截）：
- 所有 web-interface 读接口带 WBI 签名（wts + w_rid），密钥经 nav 接口获取并缓存 12h；
- 可选账号 Cookie（游客模式下 B 站风控更严格）；
- nav 失败或密钥缺失时降级为不带签名请求，仍被拦则按原语义抛错/返回空列表，不崩插件。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode

import httpx

BASE_URL = "https://api.bilibili.com"
_NAV_PATH = "/x/web-interface/nav"
# 真实浏览器 UA（非浏览器 UA 会被风控拦截）；末尾保留项目标识便于站点侧归属
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 EDreamCompanion/0.1"
)
_DEFAULT_TIMEOUT = 10.0
_WBI_TTL_SECONDS = 12 * 3600.0
# WBI 签名要求从参数值中剔除的字符（bilibili-API-collect 文档规定）
_WBI_FILTER_CHARS = "!'()*"
_TAG_RE = re.compile(r"</?em[^>]*>")

logger = logging.getLogger("edream.plugins.feed_video")

# B 站官方公开的 WBI 混淆置换表（bilibili-API-collect docs/misc/sign/wbi.md，长 64）
MIXIN_KEY_ENC_TAB: tuple[int, ...] = (
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
)


class BilibiliAPIError(RuntimeError):
    """B 站接口返回 code != 0 或响应结构异常。"""


@dataclass(frozen=True)
class VideoInfo:
    """一条候选视频。"""

    title: str
    bvid: str
    author: str
    desc: str = ""


def get_mixin_key(img_key: str, sub_key: str) -> str:
    """按官方混淆表置换 img_key+sub_key，取前 32 字符得到签名密钥。"""
    raw = img_key + sub_key
    mixed = "".join(raw[i] for i in MIXIN_KEY_ENC_TAB if i < len(raw))
    return mixed[:32]


def sign_wbi_params(params: dict[str, Any], mixin_key: str, wts: int) -> dict[str, str]:
    """对 query 参数做 WBI 签名：过滤特殊字符 -> 按键排序 -> md5(query + mixin_key)。

    返回包含原始参数与 wts / w_rid 的新 dict；不修改入参。
    """
    filtered = {
        key: "".join(char for char in str(value) if char not in _WBI_FILTER_CHARS)
        for key, value in params.items()
    }
    filtered["wts"] = str(wts)
    # quote_via=quote：空格编码为 %20、十六进制大写（官方要求 encodeURIComponent 语义，
    # 默认 quote_plus 会把空格编成 +，与风控校验的规范化串不一致）
    query = urlencode(dict(sorted(filtered.items())), quote_via=quote)
    w_rid = hashlib.md5((query + mixin_key).encode("utf-8")).hexdigest()
    signed = dict(filtered)
    signed["w_rid"] = w_rid
    return signed


@dataclass(frozen=True)
class _WbiKeys:
    mixin_key: str
    fetched_at: float


def _parse_video(item: dict) -> VideoInfo | None:
    """从接口条目解析 VideoInfo；字段缺失时返回 None 跳过该条。"""
    try:
        bvid = str(item["bvid"]).strip()
        title = _TAG_RE.sub("", str(item["title"])).strip()
        author = str(item["owner"]["name"] if "owner" in item else item["author"]).strip()
    except (KeyError, TypeError):
        return None
    if not bvid or not title:
        return None
    return VideoInfo(
        title=title,
        bvid=bvid,
        author=author,
        desc=str(item.get("desc", "")).strip(),
    )


class BilibiliClient:
    """B 站公开接口客户端（httpx）：WBI 签名 + 可选 Cookie，transport 可注入供测试。"""

    def __init__(
        self,
        timeout: float = _DEFAULT_TIMEOUT,
        transport: httpx.AsyncHTTPTransport | None = None,
        cookie: str = "",
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=BASE_URL,
            headers={"User-Agent": USER_AGENT, "Referer": "https://www.bilibili.com"},
            timeout=timeout,
            transport=transport,
        )
        self._cookie = cookie
        self._wbi: _WbiKeys | None = None
        self._wbi_lock = asyncio.Lock()

    def set_cookie(self, cookie: str) -> None:
        """运行时更新 Cookie（配合配置热更；空串即游客模式）。"""
        self._cookie = cookie

    async def _get_wbi_mixin_key(self) -> str | None:
        """获取缓存的 WBI mixin key；过期时请求 nav 刷新，失败返回 None 降级。

        nav 未登录也返回 wbi_img（code 可能为 -101，但不影响取钥），因此不校验 code。
        """
        cached = self._wbi
        if cached is not None and time.time() - cached.fetched_at < _WBI_TTL_SECONDS:
            return cached.mixin_key
        async with self._wbi_lock:
            cached = self._wbi
            if cached is not None and time.time() - cached.fetched_at < _WBI_TTL_SECONDS:
                return cached.mixin_key
            try:
                resp = await self._client.get(_NAV_PATH)
                resp.raise_for_status()
                wbi_img = ((resp.json().get("data") or {}).get("wbi_img")) or {}
                img_key = str(wbi_img.get("img_key", "")).strip()
                sub_key = str(wbi_img.get("sub_key", "")).strip()
            except Exception as exc:  # noqa: BLE001 — 拿不到签名密钥时降级为不带签名
                logger.warning("获取 WBI 签名密钥失败，本次请求不带签名: %s", exc)
                return None
            if not img_key or not sub_key:
                logger.warning("nav 接口未返回 wbi_img 密钥，本次请求不带签名")
                return None
            self._wbi = _WbiKeys(get_mixin_key(img_key, sub_key), time.time())
            return self._wbi.mixin_key

    async def _get_data(self, path: str, params: dict[str, Any]) -> dict:
        """带 WBI 签名与可选 Cookie 的 GET；code 校验交调用方保持原语义。"""
        mixin_key = await self._get_wbi_mixin_key()
        request_params: dict[str, Any] = params
        if mixin_key is not None:
            request_params = sign_wbi_params(params, mixin_key, int(time.time()))
        headers = {"Cookie": self._cookie} if self._cookie else None
        resp = await self._client.get(path, params=request_params, headers=headers)
        resp.raise_for_status()
        return resp.json()

    async def popular(self, ps: int = 20) -> list[VideoInfo]:
        """热门视频列表。"""
        data = await self._get_data("/x/web-interface/popular", {"ps": ps})
        if data.get("code") != 0:
            raise BilibiliAPIError(f"popular 接口返回 code={data.get('code')}: {data.get('message')}")
        items = ((data.get("data") or {}).get("list")) or []
        return [v for v in (_parse_video(item) for item in items) if v is not None]

    async def search(self, keyword: str) -> list[VideoInfo]:
        """关键词搜索视频（web 搜索接口）。"""
        if not keyword.strip():
            return []
        data = await self._get_data(
            "/x/web-interface/search/type",
            {"search_type": "video", "keyword": keyword},
        )
        if data.get("code") != 0:
            raise BilibiliAPIError(f"search 接口返回 code={data.get('code')}: {data.get('message')}")
        items = ((data.get("data") or {}).get("result")) or []
        return [v for v in (_parse_video(item) for item in items) if v is not None]

    async def aclose(self) -> None:
        await self._client.aclose()
