"""公共网络地址校验：下载插件包、抓取网页前挡住内网 / 回环 / 链路本地地址（SSRF 防护）。"""

from __future__ import annotations

import asyncio
import ipaddress
from urllib.parse import urlsplit


class UnsafeURLError(ValueError):
    """目标地址不合法或指向内网 / 回环 / 保留地址。"""


async def ensure_public_url(url: str) -> None:
    """校验 host：目标地址不能是内网 / 回环 / 链路本地 / 保留地址。"""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").strip().strip("[]")
        port = parts.port
    except ValueError as exc:
        raise UnsafeURLError(f"地址不合法: {url!r}（{exc}）") from exc
    if not host:
        raise UnsafeURLError(f"地址缺少主机名: {url!r}")
    addresses: list[str] = []
    try:
        addresses.append(str(ipaddress.ip_address(host)))
    except ValueError:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(
                host, port or (443 if parts.scheme == "https" else 80)
            )
        except OSError as exc:
            raise UnsafeURLError(f"无法解析主机 {host!r}: {exc}") from exc
        addresses = [str(info[4][0]) for info in infos]
    for raw in addresses:
        try:
            ip = ipaddress.ip_address(raw.split("%", 1)[0])
        except ValueError:
            raise UnsafeURLError(f"地址 {url!r} 解析出非法 IP: {raw!r}") from None
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise UnsafeURLError(f"插件下载地址不能是内网/回环地址: {url}（解析到 {ip}）")
