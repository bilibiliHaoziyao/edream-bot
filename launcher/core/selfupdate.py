"""启动器自更新检查：查 GitHub 上最新的 ``launcher-v*`` Release。

启动器与核心从 0.5.0 起各自独立编号、各自发布（核心 ``v*``、启动器 ``launcher-v*``）。
这里只负责「查」并给出安装程序的下载地址：替换正在运行的自己交给用户——下载安装
程序后重新运行即可，启动器不自己动文件。
"""

from __future__ import annotations

import dataclasses
import re
from typing import Callable

from launcher import __version__ as LAUNCHER_VERSION
from launcher.core import downloader, releases
from launcher.core.bootstrap import version_tuple

# 启动器版本 tag：launcher-v 后面紧跟数字（launcher-v1.0.0.1）
_LAUNCHER_TAG_RE = re.compile(r"^launcher-v\d")
_TAG_PREFIX = "launcher-v"
_INSTALLER_RE = re.compile(r"^edream-launcher-setup-.*\.exe$", re.IGNORECASE)


def is_launcher_tag(tag: str) -> bool:
    """是否是启动器自己的 Release tag（核心的 ``v*`` 不算）。"""
    return bool(_LAUNCHER_TAG_RE.match(str(tag).strip()))


def tag_version(tag: str) -> str:
    """``launcher-v1.0.0.1`` → ``1.0.0.1``；前缀不在时原样返回。"""
    text = str(tag).strip()
    return text[len(_TAG_PREFIX) :] if text.startswith(_TAG_PREFIX) else text


@dataclasses.dataclass(frozen=True)
class LauncherStatus:
    """启动器自更新检查的结果。"""

    version: str = LAUNCHER_VERSION
    latest: str = ""
    tag: str = ""
    url: str = ""  # 安装程序下载地址；取不到直链时是 Release 页面
    size: int = 0
    error: str = ""

    @property
    def needs_update(self) -> bool:
        return bool(self.latest and version_tuple(self.latest) > version_tuple(self.version))


def _installer_url(tag: str, timeout: float) -> tuple[str, int]:
    """Release 里的安装程序资产；取不到（或没有）就退回 Release 页面。"""
    try:
        assets = releases.assets(tag, timeout=timeout)
    except downloader.DownloadError:
        return releases.page_url(tag), 0
    for asset in assets:
        if _INSTALLER_RE.match(asset.name):
            return asset.url, asset.size
    return releases.page_url(tag), 0


def check(timeout: float = 8.0, *, cancel: Callable[[], bool] | None = None) -> LauncherStatus:
    """查启动器自己的新版本；查不到时 error 里带原因，不当成「已是最新」。"""
    tag, error = releases.latest_tag(
        accept=is_launcher_tag, what="启动器", timeout=timeout, cancel=cancel
    )
    if not tag:
        return LauncherStatus(error=error)
    status = LauncherStatus(latest=tag_version(tag), tag=tag)
    if not status.needs_update:
        return status
    url, size = _installer_url(tag, timeout)
    return dataclasses.replace(status, url=url, size=size)
