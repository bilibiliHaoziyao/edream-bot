"""B 站公开 API 客户端：WBI 签名 + 热门列表 + 关键词搜索，失败抛 BilibiliAPIError。

风控对策（-352 拦截）：
- 所有 web-interface 读接口带 WBI 签名（wts + w_rid），密钥经 nav 接口获取并缓存 12h；
- 可选账号 Cookie（游客模式下 B 站风控更严格）；
- nav 失败或密钥缺失时降级为不带签名请求，仍被拦则按原语义抛错/返回空列表，不崩插件。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from edream.bilibili_wbi import USER_AGENT, get_mixin_key, sign_wbi_params, wbi_keys_from_nav

BASE_URL = "https://api.bilibili.com"
_NAV_PATH = "/x/web-interface/nav"
_DEFAULT_TIMEOUT = 10.0
_WBI_TTL_SECONDS = 12 * 3600.0
_TAG_RE = re.compile(r"</?em[^>]*>")

logger = logging.getLogger("edream.plugins.feed_video")


class BilibiliAPIError(RuntimeError):
    """B 站接口返回 code != 0 或响应结构异常。"""


@dataclass(frozen=True)
class VideoInfo:
    """一条候选视频。"""

    title: str
    bvid: str
    author: str
    desc: str = ""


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
    # 热门列表用 desc，搜索结果用 description；字段可能是 null，不能直接 str() 成 "None"
    raw_desc = item.get("desc") or item.get("description") or ""
    return VideoInfo(
        title=title,
        bvid=bvid,
        author=author,
        desc=raw_desc.strip() if isinstance(raw_desc, str) else "",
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
                img_key, sub_key = wbi_keys_from_nav(wbi_img)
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
