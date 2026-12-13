"""Agent 沙箱工作区：所有文件操作都被限制在根目录内，越界一律拒绝。

越界判定用 ``Path.resolve()``（同时解析符号链接）后再比较父子关系，
因此 ``../``、绝对路径、以及指向外部的软链接都拿不到工作区外的文件。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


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
        entries: list[dict[str, Any]] = []
        for item in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
            if len(entries) >= self.max_list_entries:
                break
            try:
                stat = item.stat()
            except OSError:
                continue
            entries.append(
                {
                    "path": self.display(item),
                    "type": "dir" if item.is_dir() else "file",
                    "size": stat.st_size,
                    "modified": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime)),
                }
            )
        return entries

    def read_bytes(self, relative: str) -> bytes:
        target = self.resolve(relative, allow_root=False)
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
        data = self.read_bytes(relative)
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
        if len(payload.encode("utf-8")) > self.max_file_bytes:
            raise WorkspaceError(f"内容超过 {self.max_file_bytes // 1024 // 1024}MB 上限")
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
        self, query: str, relative: str = ".", *, regex: bool = False, max_results: int = 50
    ) -> list[dict[str, Any]]:
        if not query:
            raise WorkspaceError("搜索词不能为空")
        pattern = re.compile(query if regex else re.escape(query), re.IGNORECASE)
        base = self.resolve(relative)
        files = [base] if base.is_file() else sorted(p for p in base.rglob("*") if p.is_file())
        hits: list[dict[str, Any]] = []
        for path in files:
            if len(hits) >= max_results:
                break
            try:
                if path.stat().st_size > self.max_file_bytes:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for number, line in enumerate(text.splitlines(), start=1):
                if pattern.search(line):
                    hits.append(
                        {"path": self.display(path), "line": number, "text": line.strip()[:200]}
                    )
                    if len(hits) >= max_results:
                        break
        return hits
