"""Agent 内置工具集：工作区读写 + 文档生成与读取。

与插件工具同一份契约：``tool_schemas()`` 给模型看，``run_tool_call(call, event)``
执行。文件 IO 一律放线程池，避免拖住心跳。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from edream.agent_tools import documents
from edream.agent_tools.documents import DocumentError
from edream.agent_tools.workspace import Workspace, WorkspaceError
from edream.config.loader import AgentConfig

TOOL_TIMEOUT = 60.0


def _schema(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


_PATH = {"type": "string", "description": "工作区内的相对路径，如 notes/周报.docx"}
_PARAGRAPHS = {
    "type": "array",
    "items": {"type": "string"},
    "description": "正文段落；以 # 或 ## 开头的段落会作为标题",
}
_WRITE_TOOL_NAMES = frozenset(
    {"workspace_write", "doc_create_docx", "doc_create_xlsx", "doc_create_pdf"}
)


def _write_schemas() -> list[dict[str, Any]]:
    return [
        _schema(
            "workspace_write",
            "把文本写入工作区文件（覆盖写；append=true 为追加）。用于 md / txt 等纯文本。",
            {
                "path": _PATH,
                "content": {"type": "string", "description": "要写入的文本内容"},
                "append": {"type": "boolean", "description": "是否追加到文件末尾，默认 false"},
            },
            ["path", "content"],
        ),
        _schema(
            "doc_create_docx",
            "生成 Word 文档（.docx）并保存到工作区。",
            {
                "path": _PATH,
                "title": {"type": "string", "description": "文档标题"},
                "paragraphs": _PARAGRAPHS,
            },
            ["path", "paragraphs"],
        ),
        _schema(
            "doc_create_xlsx",
            "生成 Excel 表格（.xlsx）并保存到工作区；第一行会加粗作为表头。",
            {
                "path": _PATH,
                "rows": {
                    "type": "array",
                    "items": {"type": "array", "items": {}},
                    "description": "二维数组，第一行是表头",
                },
                "sheet": {"type": "string", "description": "工作表名，默认 Sheet1"},
            },
            ["path", "rows"],
        ),
        _schema(
            "doc_create_pdf",
            "生成 PDF 文档并保存到工作区。",
            {"path": _PATH, "title": {"type": "string", "description": "文档标题"}, "paragraphs": _PARAGRAPHS},
            ["path", "paragraphs"],
        ),
    ]


def _read_schemas() -> list[dict[str, Any]]:
    return [
        _schema(
            "workspace_list",
            "列出工作区目录下的文件与子目录。",
            {"path": {"type": "string", "description": "相对目录，留空为工作区根目录"}},
            [],
        ),
        _schema(
            "workspace_read",
            "读取工作区内的纯文本文件（md / txt / 代码等）。",
            {"path": _PATH},
            ["path"],
        ),
        _schema(
            "workspace_search",
            "在工作区文本文件里搜索关键词，返回命中的文件、行号与内容。",
            {
                "query": {"type": "string", "description": "关键词（不解析正则）"},
                "path": {"type": "string", "description": "限定目录或文件，留空为整个工作区"},
            },
            ["query"],
        ),
        _schema(
            "doc_read_docx",
            "读取 Word 文档（.docx）的文字内容。",
            {"path": _PATH},
            ["path"],
        ),
        _schema(
            "doc_read_xlsx",
            "读取 Excel 表格（.xlsx）的内容，按「|」分隔各列。",
            {
                "path": _PATH,
                "sheet": {"type": "string", "description": "工作表名，留空读第一张"},
                "max_rows": {
                    "type": "integer",
                    "description": f"最多返回多少行，默认 200（上限 {documents.MAX_XLSX_ROWS}）",
                },
            },
            ["path"],
        ),
        _schema(
            "doc_read_pdf",
            "读取 PDF 文档的文字内容。",
            {
                "path": _PATH,
                "max_pages": {
                    "type": "integer",
                    "description": f"最多读取多少页，默认 20（上限 {documents.MAX_PDF_PAGES}）",
                },
            },
            ["path"],
        ),
    ]


class AgentToolset:
    """内置工具集；``agent.enabled=false`` 时 cli 不会装配它。"""

    name = "agent"
    tool_timeout = TOOL_TIMEOUT

    def __init__(self, config: AgentConfig, workspace: Workspace | None = None) -> None:
        self._config = config
        self._workspace = workspace or Workspace.create(
            config.workspace,
            max_read_chars=config.max_read_chars,
            max_file_bytes=config.max_file_bytes,
            max_list_entries=config.max_list_entries,
        )

    @property
    def workspace(self) -> Workspace:
        return self._workspace

    def tool_schemas(self) -> list[dict[str, Any]]:
        schemas = _read_schemas()
        if self._config.allow_write:
            schemas += _write_schemas()
        return schemas

    async def run_tool_call(self, call: Any, event: Any = None) -> str:
        """执行一次工具调用；失败信息原样回喂模型，让它自己决定怎么办。"""
        arguments = call.arguments if isinstance(call.arguments, dict) else {}
        try:
            return await asyncio.to_thread(self._dispatch, call.name, arguments)
        except (WorkspaceError, DocumentError) as exc:
            return f"错误：{exc}"
        except Exception as exc:  # noqa: BLE001 — 工具异常不能让心跳中断
            # 异常原文可能带宿主机路径：只回喂类型
            return f"错误：工具 {call.name} 执行失败（{type(exc).__name__}）"

    # ---------- 分发 ----------

    def _dispatch(self, name: str, args: dict[str, Any]) -> str:
        path = str(args.get("path") or "")
        if name == "workspace_list":
            return self._dump(self._workspace.list_dir(path or "."))
        if name == "workspace_read":
            return self._workspace.read_text(path) or "（文件为空）"
        if name == "workspace_search":
            # 工具层不提供正则：模型传的 regex 一律忽略，避免 ReDoS 卡死事件循环
            hits = self._workspace.search(str(args.get("query") or ""), path or ".")
            return self._dump(hits) if hits else "（没有命中）"
        if name == "doc_read_docx":
            return documents.read_docx(self._workspace.read_bytes(path)) or "（文档为空）"
        if name == "doc_read_xlsx":
            # 行数 / 页数原样交给 documents：非数字、超范围都由它收进合法区间
            return documents.read_xlsx(
                self._workspace.read_bytes(path),
                str(args.get("sheet") or ""),
                args.get("max_rows") or 200,
            )
        if name == "doc_read_pdf":
            return documents.read_pdf(
                self._workspace.read_bytes(path), args.get("max_pages") or 20
            )
        if name not in _WRITE_TOOL_NAMES:
            return f"错误：未知工具 {name}"
        if not self._config.allow_write:
            return f"错误：当前配置 agent.allow_write=false，禁止调用写入工具 {name}"
        if name == "workspace_write":
            result = self._workspace.write_text(
                path, str(args.get("content") or ""), append=bool(args.get("append"))
            )
            return f"已写入 {result['path']}（{result['bytes']} 字节）"
        if name == "doc_create_docx":
            data = documents.create_docx(str(args.get("title") or ""), args.get("paragraphs"))
        elif name == "doc_create_xlsx":
            data = documents.create_xlsx(args.get("rows"), str(args.get("sheet") or "Sheet1"))
        elif name == "doc_create_pdf":
            data = documents.create_pdf(str(args.get("title") or ""), args.get("paragraphs"))
        else:
            return f"错误：未知工具 {name}"
        result = self._workspace.write_bytes(path, data)
        return f"已生成 {result['path']}（{result['bytes']} 字节）"

    @staticmethod
    def _dump(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, indent=2)
