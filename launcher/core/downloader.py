"""下载器：多镜像测速选最快、失败自动换下一个；只用标准库，不给空壳启动器加依赖。

流程：候选地址（直连 + 各镜像前缀）并发探测首字节延迟 → 按延迟排序 →
逐个尝试流式下载，任何一个失败就换下一个，全部失败才抛 DownloadError。

所有读取都有上限：单次下载按 ``max_bytes`` 与 ``Content-Length`` 预检，JSON / 文本
响应体按 ``MAX_TEXT_BYTES`` 截断，避免被恶意（或出错）响应撑爆内存与磁盘。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

USER_AGENT = "edream-launcher"
PROBE_TIMEOUT = 6.0
DOWNLOAD_TIMEOUT = 60.0
CHUNK_SIZE = 256 * 1024
PROBE_BYTES = 1024
MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024 * 1024  # 单个下载文件上限 2GB
MAX_TEXT_BYTES = 1024 * 1024  # JSON / 文本响应体上限 1MB

ProgressCallback = Callable[[int, int], None]  # (已下载字节, 总字节；总字节未知时为 0)
CancelCallback = Callable[[], bool]  # 返回 True 表示调用方要求中止


class DownloadError(Exception):
    """所有候选地址都下载失败。"""


class DownloadCancelled(Exception):
    """调用方主动取消；不触发换源回退。"""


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
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    cancel: CancelCallback | None = None,
) -> int:
    """流式下载到 ``dest``（先写 .part 再原子改名）；返回字节数。

    超过 ``max_bytes``（``Content-Length`` 声明超限直接拒绝，不再写盘）抛
    DownloadError；``cancel()`` 返回 True 时抛 DownloadCancelled 并清掉 .part。
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_suffix(dest.suffix + ".part")
    downloaded = 0
    try:
        with urllib.request.urlopen(_request(url), timeout=timeout) as response:
            total = int(response.headers.get("Content-Length") or 0)
            if total > max_bytes:
                raise DownloadError(f"{url} 声明大小 {total} 字节超过上限 {max_bytes} 字节")
            with open(partial, "wb") as fh:
                while True:
                    if cancel is not None and cancel():
                        raise DownloadCancelled(f"{url} 下载已取消")
                    chunk = response.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if downloaded > max_bytes:
                        raise DownloadError(f"{url} 实际大小超过上限 {max_bytes} 字节")
                    fh.write(chunk)
                    if progress is not None:
                        progress(downloaded, total)
        partial.replace(dest)
    except DownloadCancelled:
        partial.unlink(missing_ok=True)
        raise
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
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    cancel: CancelCallback | None = None,
) -> tuple[str, int]:
    """按顺序尝试候选地址；返回（成功的地址, 字节数）。"""
    if not urls:
        raise DownloadError("没有可用的下载地址")
    errors: list[str] = []
    for url in urls:
        try:
            return url, download(
                url, dest, progress=progress, timeout=timeout, max_bytes=max_bytes, cancel=cancel
            )
        except DownloadCancelled:
            raise
        except DownloadError as exc:
            errors.append(str(exc))
    raise DownloadError("；".join(errors))


def _read_limited(response: object, url: str, limit: int = MAX_TEXT_BYTES) -> bytes:
    """读响应体并限制大小；超限直接报错，不把整个响应拉进内存。"""
    payload = response.read(limit + 1)  # type: ignore[attr-defined]
    if len(payload) > limit:
        raise DownloadError(f"{url} 响应体超过上限 {limit} 字节")
    return payload


def fetch_json(url: str, timeout: float = 10.0) -> Any:
    """取 JSON 响应（对象或数组，如 Release 列表）；失败统一抛 DownloadError。"""
    try:
        with urllib.request.urlopen(_request(url), timeout=timeout) as response:
            payload = _read_limited(response, url).decode("utf-8")
    except Exception as exc:  # noqa: BLE001 — 网络异常统一成 DownloadError
        raise DownloadError(f"{url} 请求失败: {exc}") from exc
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise DownloadError(f"{url} 返回的不是 JSON: {exc}") from exc
    if not isinstance(data, (dict, list)):
        raise DownloadError(f"{url} 返回的不是 JSON 对象或数组")
    return data


def fetch_text(url: str, timeout: float = 10.0) -> str:
    """取纯文本响应（Atom 订阅、sha256 清单等）；失败统一抛 DownloadError。"""
    try:
        with urllib.request.urlopen(_request(url), timeout=timeout) as response:
            return _read_limited(response, url).decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001 — 网络异常统一成 DownloadError
        raise DownloadError(f"{url} 请求失败: {exc}") from exc


def fetch_final_url(url: str, timeout: float = 10.0) -> str:
    """跟随重定向并返回最终地址（`/releases/latest` 会跳到具体 tag）。"""
    try:
        with urllib.request.urlopen(_request(url), timeout=timeout) as response:
            _read_limited(response, url)  # 有界读完再关闭，不让响应体无限流进来
            return str(response.geturl() or url)
    except Exception as exc:  # noqa: BLE001 — 网络异常统一成 DownloadError
        raise DownloadError(f"{url} 请求失败: {exc}") from exc
