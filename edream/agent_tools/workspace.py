"""Agent 沙箱工作区：所有文件操作都被限制在根目录内，越界一律拒绝。

越界判定用 ``Path.resolve()``（同时解析符号链接）后再比较父子关系，
因此 ``../``、绝对路径、以及指向外部的软链接都拿不到工作区外的文件。
"""

from __future__ import annotations

import os
import re
import stat as stat_module
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# search 最多扫描的文件数：避免把整个工作区的路径一次性物化
MAX_SEARCH_FILES = 2000


class WorkspaceError(Exception):
    """路径越界或读写失败。"""


@dataclass(frozen=True)
class Workspace:
    root: Path
    max_read_chars: int = 8000
    max_file_bytes: int = 8 * 1024 * 1024
    max_list_entries: int = 200

    @classmethod
    def create(
        cls,
        root: str | Path,
        *,
        max_read_chars: int = 8000,
        max_file_bytes: int = 8 * 1024 * 1024,
        max_list_entries: int = 200,
    ) -> "Workspace":
        target = Path(root).expanduser()
        target.mkdir(parents=True, exist_ok=True)
        return cls(
            root=target.resolve(),
            max_read_chars=max_read_chars,
            max_file_bytes=max_file_bytes,
            max_list_entries=max_list_entries,
        )

    # ---------- 路径 ----------

    def resolve(self, relative: str | None, *, allow_root: bool = True) -> Path:
        text = (relative or ".").strip() or "."
        candidate = Path(text)
        if candidate.is_absolute() or candidate.drive or text.startswith("~"):
            raise WorkspaceError(f"只接受工作区内的相对路径：{text!r}")
        resolved = (self.root / candidate).resolve()
        inside = resolved == self.root or self.root in resolved.parents
        if not inside:
            raise WorkspaceError(f"路径 {text!r} 超出工作区范围")
        if resolved == self.root and not allow_root:
            raise WorkspaceError("需要一个文件路径，不能是工作区根目录")
        return resolved

    def display(self, path: Path) -> str:
        try:
            return path.relative_to(self.root).as_posix() or "."
        except ValueError:  # pragma: no cover — resolve 已保证不会发生
            return path.name

    # ---------- 读 ----------

    def list_dir(self, relative: str = ".") -> list[dict[str, Any]]:
        target = self.resolve(relative)
        if not target.is_dir():
            raise WorkspaceError(f"{self.display(target)} 不是目录")
        items: list[tuple[Path, os.stat_result]] = []
        for item in target.iterdir():
            try:
                # lstat：不跟随软链接，外部文件的大小/时间不会被统计进来
                items.append((item, item.lstat()))
            except OSError:
                continue
        items.sort(key=lambda pair: (not stat_module.S_ISDIR(pair[1].st_mode), pair[0].name.lower()))
        entries: list[dict[str, Any]] = []
        for item, stat in items:
            if len(entries) >= self.max_list_entries:
                break
            if stat_module.S_ISLNK(stat.st_mode):
                kind = "symlink"
            elif stat_module.S_ISDIR(stat.st_mode):
                kind = "dir"
            else:
                kind = "file"
            entries.append(
                {
                    "path": self.display(item),
                    "type": kind,
                    "size": stat.st_size,
                    "modified": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime)),
                }
            )
        return entries

    def read_bytes(self, relative: str) -> bytes:
        return self._read_resolved(self.resolve(relative, allow_root=False))

    def _read_resolved(self, target: Path) -> bytes:
        if not target.is_file():
            raise WorkspaceError(f"{self.display(target)} 不存在")
        size = target.stat().st_size
        if size > self.max_file_bytes:
            raise WorkspaceError(
                f"{self.display(target)} 超过 {self.max_file_bytes // 1024 // 1024}MB 上限"
            )
        return target.read_bytes()

    def read_text(self, relative: str) -> str:
        target = self.resolve(relative, allow_root=False)
        data = self._read_resolved(target)
        if b"\x00" in data[:4096]:
            raise WorkspaceError(
                f"{self.display(target)} 看起来是二进制文件；"
                "请用 doc_read_docx / doc_read_xlsx / doc_read_pdf 读取"
            )
        text = data.decode("utf-8", errors="replace")
        if len(text) > self.max_read_chars:
            return text[: self.max_read_chars] + f"\n…（内容超过 {self.max_read_chars} 字，已截断）"
        return text

    # ---------- 写 ----------

    def write_text(self, relative: str, content: str, *, append: bool = False) -> dict[str, Any]:
        target = self.resolve(relative, allow_root=False)
        payload = content if isinstance(content, str) else str(content)
        incoming = len(payload.encode("utf-8"))
        if incoming > self.max_file_bytes:
            raise WorkspaceError(f"内容超过 {self.max_file_bytes // 1024 // 1024}MB 上限")
        if append and target.exists():
            # 追加也要按「追加后的总大小」校验：否则可以一小段一小段把文件顶到任意大
            existing = target.stat().st_size
            if existing + incoming > self.max_file_bytes:
                raise WorkspaceError(
                    f"追加后 {self.display(target)} 会超过 "
                    f"{self.max_file_bytes // 1024 // 1024}MB 上限"
                    f"（现有 {existing} 字节，本次 {incoming} 字节）"
                )
        target.parent.mkdir(parents=True, exist_ok=True)
        if append and target.exists():
            with open(target, "a", encoding="utf-8") as fh:
                fh.write(payload)
        else:
            target.write_text(payload, encoding="utf-8")
        return {"path": self.display(target), "bytes": target.stat().st_size}

    def write_bytes(self, relative: str, data: bytes) -> dict[str, Any]:
        target = self.resolve(relative, allow_root=False)
        if len(data) > self.max_file_bytes:
            raise WorkspaceError(f"内容超过 {self.max_file_bytes // 1024 // 1024}MB 上限")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return {"path": self.display(target), "bytes": len(data)}

    # ---------- 搜索 ----------

    def search(
        self, query: str, relative: str = ".", *, max_results: int = 50
    ) -> list[dict[str, Any]]:
        """按关键词（大小写不敏感的纯文本）搜索；不支持正则，避免 ReDoS 卡死事件循环。"""
        if not query:
            raise WorkspaceError("搜索词不能为空")
        pattern = re.compile(re.escape(query), re.IGNORECASE)
        base = self.resolve(relative)
        hits: list[dict[str, Any]] = []
        scanned = 0
        candidates = iter([base]) if base.is_file() else base.rglob("*")
        for path in candidates:
            if len(hits) >= max_results or scanned >= MAX_SEARCH_FILES:
                break
            try:
                # rglob 扫出的路径不再经过 resolve：软链一律跳过，解析后的真实路径也要在根内
                if path.is_symlink() or not path.is_file():
                    continue
                resolved = path.resolve()
                if resolved != self.root and self.root not in resolved.parents:
                    continue
                if resolved.stat().st_size > self.max_file_bytes:
                    continue
                text = resolved.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            scanned += 1
            for number, line in enumerate(text.splitlines(), start=1):
                if pattern.search(line):
                    hits.append(
                        {"path": self.display(resolved), "line": number, "text": line.strip()[:200]}
                    )
                    if len(hits) >= max_results:
                        break
        return hits
