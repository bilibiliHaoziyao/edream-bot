"""下载器：多镜像测速选最快、失败自动换下一个；只用标准库，不给空壳启动器加依赖。

流程：候选地址（直连 + 各镜像前缀）并发探测首字节延迟 → 按延迟排序 →
逐个尝试流式下载，任何一个失败就换下一个，全部失败才抛 DownloadError。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Iterable, Sequence

USER_AGENT = "edream-launcher"
PROBE_TIMEOUT = 6.0
DOWNLOAD_TIMEOUT = 60.0
CHUNK_SIZE = 256 * 1024
PROBE_BYTES = 1024

ProgressCallback = Callable[[int, int], None]  # (已下载字节, 总字节；总字节未知时为 0)


class DownloadError(Exception):
    """所有候选地址都下载失败。"""


def apply_mirror(url: str, prefix: str) -> str:
    """镜像前缀 + 原始链接。"""
    return prefix.rstrip("/") + "/" + url


def candidate_urls(
    asset_url: str, mirrors: Sequence[str], *, direct_first: bool = False
) -> list[str]:
    """候选下载地址；直连排最前或最后，镜像保持配置顺序。"""
    mirrored = [apply_mirror(asset_url, prefix) for prefix in mirrors]
    urls = [asset_url, *mirrored] if direct_first else [*mirrored, asset_url]
    unique: list[str] = []
    for url in urls:
        if url not in unique:
            unique.append(url)
    return unique


def _request(url: str, *, headers: dict[str, str] | None = None) -> urllib.request.Request:
    merged = {"User-Agent": USER_AGENT}
    merged.update(headers or {})
    return urllib.request.Request(url, headers=merged)


def probe(url: str, timeout: float = PROBE_TIMEOUT) -> float | None:
    """探测首字节延迟（秒）；不可达返回 None。只取前 1KB，不下载整个文件。"""
    started = time.monotonic()
    try:
        with urllib.request.urlopen(
            _request(url, headers={"Range": f"bytes=0-{PROBE_BYTES - 1}"}), timeout=timeout
        ) as response:
            response.read(PROBE_BYTES)
    except Exception:  # noqa: BLE001 — 探测失败只代表这个地址不可用
        return None
    return time.monotonic() - started


def rank_urls(urls: Iterable[str], timeout: float = PROBE_TIMEOUT) -> list[str]:
    """并发测速；可达的按延迟升序在前，不可达的按原顺序垫底（留作兜底）。"""
    items = list(urls)
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(items))) as pool:
        latencies = list(pool.map(lambda url: probe(url, timeout), items))
    reachable = sorted(
        (pair for pair in zip(items, latencies) if pair[1] is not None), key=lambda p: p[1]
    )
    unreachable = [url for url, latency in zip(items, latencies) if latency is None]
    return [url for url, _ in reachable] + unreachable


def download(
    url: str,
    dest: Path,
    *,
    progress: ProgressCallback | None = None,
    timeout: float = DOWNLOAD_TIMEOUT,
) -> int:
    """流式下载到 ``dest``（先写 .part 再原子改名）；返回字节数。"""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_suffix(dest.suffix + ".part")
    downloaded = 0
    try:
        with urllib.request.urlopen(_request(url), timeout=timeout) as response:
            total = int(response.headers.get("Content-Length") or 0)
            with open(partial, "wb") as fh:
                while True:
                    chunk = response.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    fh.write(chunk)
                    downloaded += len(chunk)
                    if progress is not None:
                        progress(downloaded, total)
        partial.replace(dest)
    except Exception as exc:  # noqa: BLE001 — 统一转成 DownloadError，由调用方换下一个地址
        partial.unlink(missing_ok=True)
        raise DownloadError(f"{url} 下载失败: {exc}") from exc
    return downloaded


def download_with_fallback(
    urls: Sequence[str],
    dest: Path,
    *,
    progress: ProgressCallback | None = None,
    timeout: float = DOWNLOAD_TIMEOUT,
) -> tuple[str, int]:
    """按顺序尝试候选地址；返回（成功的地址, 字节数）。"""
    if not urls:
        raise DownloadError("没有可用的下载地址")
    errors: list[str] = []
    for url in urls:
        try:
            return url, download(url, dest, progress=progress, timeout=timeout)
        except DownloadError as exc:
            errors.append(str(exc))
    raise DownloadError("；".join(errors))


def fetch_json(url: str, timeout: float = 10.0) -> dict:
    try:
        with urllib.request.urlopen(_request(url), timeout=timeout) as response:
            payload = response.read().decode("utf-8")
    except Exception as exc:  # noqa: BLE001 — 网络异常统一成 DownloadError
        raise DownloadError(f"{url} 请求失败: {exc}") from exc
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise DownloadError(f"{url} 返回的不是 JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise DownloadError(f"{url} 返回的不是 JSON 对象")
    return data


def fetch_text(url: str, timeout: float = 10.0) -> str:
    """取纯文本响应（Atom 订阅等）；失败统一抛 DownloadError。"""
    try:
        with urllib.request.urlopen(_request(url), timeout=timeout) as response:
            return response.read().decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001 — 网络异常统一成 DownloadError
        raise DownloadError(f"{url} 请求失败: {exc}") from exc


def fetch_final_url(url: str, timeout: float = 10.0) -> str:
    """跟随重定向并返回最终地址（`/releases/latest` 会跳到具体 tag）。"""
    try:
        with urllib.request.urlopen(_request(url), timeout=timeout) as response:
            return str(response.geturl() or url)
    except Exception as exc:  # noqa: BLE001 — 网络异常统一成 DownloadError
        raise DownloadError(f"{url} 请求失败: {exc}") from exc
