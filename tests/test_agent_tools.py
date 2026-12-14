"""Agent 文档助手：沙箱边界、内置工具执行、工具路由合并。"""

from __future__ import annotations

import inspect
import io
import json
import time
from pathlib import Path

import pytest

from edream.agent_tools import AgentToolset, DocumentError, Workspace, WorkspaceError
from edream.agent_tools import documents
from edream.config.loader import AgentConfig
from edream.core.tool_router import ToolRouter
from edream.llm.base import ToolCall


def make_toolset(tmp_path: Path, **overrides) -> AgentToolset:
    config = AgentConfig(enabled=True, workspace=str(tmp_path / "workspace"), **overrides)
    return AgentToolset(config)


async def call(toolset: AgentToolset, name: str, **arguments) -> str:
    return await toolset.run_tool_call(ToolCall(id="1", name=name, arguments=arguments))


# ---------- 沙箱边界 ----------

def test_workspace_created_and_rejects_escapes(tmp_path):
    workspace = Workspace.create(tmp_path / "ws")
    assert workspace.root.is_dir()

    for bad in ("../outside.txt", "/etc/passwd", "sub/../../x", "~/.ssh/id_rsa"):
        with pytest.raises(WorkspaceError):
            workspace.resolve(bad)


def test_workspace_rejects_symlink_pointing_outside(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("机密", encoding="utf-8")
    workspace = Workspace.create(tmp_path / "ws")
    (workspace.root / "link").symlink_to(outside, target_is_directory=True)

    with pytest.raises(WorkspaceError):
        workspace.read_text("link/secret.txt")


def test_search_and_list_dir_do_not_follow_symlinks(tmp_path):
    """search/list_dir 不能再顺着软链接读到工作区外的内容。"""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("root:x:0:0 机密", encoding="utf-8")
    workspace = Workspace.create(tmp_path / "ws")
    (workspace.root / "leak.txt").symlink_to(outside / "secret.txt")
    (workspace.root / "ok.txt").write_text("root: 工作区内", encoding="utf-8")

    hits = workspace.search("root:")
    assert [hit["path"] for hit in hits] == ["ok.txt"]
    assert all("机密" not in hit["text"] for hit in hits)

    listed = {item["path"]: item for item in workspace.list_dir(".")}
    assert listed["leak.txt"]["type"] == "symlink"
    # lstat：大小不是外部文件的大小（POSIX 上是链接目标路径的长度，Windows 上是 0）
    assert listed["leak.txt"]["size"] != (outside / "secret.txt").stat().st_size
    assert listed["ok.txt"]["type"] == "file"


def test_workspace_search_has_no_regex_parameter():
    assert "regex" not in inspect.signature(Workspace.search).parameters


async def test_tool_layer_cannot_trigger_regex(tmp_path):
    """模型就算传 regex=true 也只是按关键词搜，指数回溯的 pattern 不会卡死事件循环。"""
    toolset = make_toolset(tmp_path)
    toolset.workspace.write_text("a.txt", "a" * 40 + "!")
    schema = next(
        s for s in toolset.tool_schemas() if s["function"]["name"] == "workspace_search"
    )
    assert "regex" not in schema["function"]["parameters"]["properties"]
    assert "不解析正则" in schema["function"]["parameters"]["properties"]["query"]["description"]

    started = time.perf_counter()
    result = await call(toolset, "workspace_search", query="(a+)+$", regex=True)
    assert time.perf_counter() - started < 1.0
    assert "没有命中" in result


def test_workspace_write_read_list_and_search(tmp_path):
    workspace = Workspace.create(tmp_path / "ws")
    workspace.write_text("notes/a.md", "# 标题\n第一行\n第二行")
    workspace.write_text("notes/a.md", "\n追加行", append=True)
    workspace.write_text("b.txt", "关键词在这里")

    assert "追加行" in workspace.read_text("notes/a.md")
    listed = {item["path"] for item in workspace.list_dir(".")}
    assert listed == {"notes", "b.txt"}
    assert workspace.list_dir("notes")[0]["type"] == "file"

    hits = workspace.search("关键词")
    assert hits == [{"path": "b.txt", "line": 1, "text": "关键词在这里"}]
    # 关键词搜索：不再有 regex 能力，^ 只会被当成普通字符
    assert workspace.search("^第一", "notes") == []
    assert workspace.search("第一行", "notes")[0]["line"] == 2


def test_workspace_rejects_binary_and_oversized(tmp_path):
    workspace = Workspace.create(tmp_path / "ws", max_file_bytes=64)
    (workspace.root / "bin.dat").write_bytes(b"\x00\x01\x02")
    with pytest.raises(WorkspaceError, match="二进制"):
        workspace.read_text("bin.dat")
    with pytest.raises(WorkspaceError, match="上限"):
        workspace.write_text("big.txt", "x" * 128)


def test_append_respects_total_file_size(tmp_path):
    """追加按「追加后的总大小」校验：不能一小段一小段把文件顶到任意大。"""
    workspace = Workspace.create(tmp_path / "ws", max_file_bytes=64)
    workspace.write_text("a.txt", "x" * 60)
    with pytest.raises(WorkspaceError, match="上限"):
        workspace.write_text("a.txt", "y" * 10, append=True)
    assert (workspace.root / "a.txt").stat().st_size == 60
    assert workspace.write_text("a.txt", "y" * 4, append=True)["bytes"] == 64


# ---------- 文档往返 ----------

async def test_text_tools_roundtrip(tmp_path):
    toolset = make_toolset(tmp_path)
    written = await call(toolset, "workspace_write", path="notes/周报.md", content="本周完成：A、B")
    assert "notes/周报.md" in written
    assert await call(toolset, "workspace_read", path="notes/周报.md") == "本周完成：A、B"

    listing = json.loads(await call(toolset, "workspace_list", path="notes"))
    assert listing[0]["path"] == "notes/周报.md"
    assert "本周完成" in await call(toolset, "workspace_search", query="本周完成")


async def test_docx_roundtrip(tmp_path):
    toolset = make_toolset(tmp_path)
    created = await call(
        toolset,
        "doc_create_docx",
        path="报告.docx",
        title="季度报告",
        paragraphs=["# 概述", "营收增长 12%", "## 细节", "华东区领先"],
    )
    assert "报告.docx" in created
    text = await call(toolset, "doc_read_docx", path="报告.docx")
    assert "季度报告" in text and "营收增长 12%" in text and "华东区领先" in text


async def test_xlsx_roundtrip(tmp_path):
    toolset = make_toolset(tmp_path)
    await call(
        toolset,
        "doc_create_xlsx",
        path="数据.xlsx",
        rows=[["姓名", "分数"], ["张三", 95], ["李四", 88]],
        sheet="成绩",
    )
    text = await call(toolset, "doc_read_xlsx", path="数据.xlsx", sheet="成绩")
    assert "姓名 | 分数" in text
    assert "张三 | 95" in text
    missing = await call(toolset, "doc_read_xlsx", path="数据.xlsx", sheet="不存在")
    assert "错误" in missing and "成绩" in missing


def test_xlsx_formula_injection_is_written_as_text():
    """= + - @ 开头的字符串必须按文本写出，不能变成公式。"""
    openpyxl = pytest.importorskip("openpyxl")
    rows = [['=HYPERLINK("http://evil","点我")', "+1", "-2", "@SUM(1)", "正常"]]
    data = documents.create_xlsx(rows)
    workbook = openpyxl.load_workbook(io.BytesIO(data))
    cells = workbook.active[1]
    assert [cell.data_type for cell in cells] == ["s", "s", "s", "s", "s"]
    assert cells[0].value == '=HYPERLINK("http://evil","点我")'


async def test_doc_create_xlsx_tool_neutralizes_formula(tmp_path):
    toolset = make_toolset(tmp_path)
    await call(toolset, "doc_create_xlsx", path="f.xlsx", rows=[["=1+1", "正常"]])
    assert "=1+1" in await call(toolset, "doc_read_xlsx", path="f.xlsx")


async def test_pdf_roundtrip(tmp_path):
    toolset = make_toolset(tmp_path)
    await call(
        toolset,
        "doc_create_pdf",
        path="说明.pdf",
        title="使用说明",
        paragraphs=["第一段", "Second paragraph"],
    )
    text = await call(toolset, "doc_read_pdf", path="说明.pdf")
    assert "使用说明" in text and "Second paragraph" in text


# ---------- 读取上限：max_rows / max_pages 是模型自己传的，不设上限就能把内存拖爆 ----------

async def test_xlsx_read_caps_rows_and_characters(tmp_path, monkeypatch):
    monkeypatch.setattr(documents, "MAX_XLSX_ROWS", 3)
    toolset = make_toolset(tmp_path)
    await call(
        toolset,
        "doc_create_xlsx",
        path="big.xlsx",
        rows=[[f"r{index}", index] for index in range(10)],
    )
    text = await call(toolset, "doc_read_xlsx", path="big.xlsx", max_rows=10**9)
    assert text.splitlines() == ["r0 | 0", "r1 | 1", "r2 | 2", "…（只显示前 3 行）"]
    # 模型传非数字也不能抛：按默认值收进上限
    assert "r0 | 0" in await call(toolset, "doc_read_xlsx", path="big.xlsx", max_rows="abc")

    monkeypatch.setattr(documents, "MAX_READ_CHARS", 10)
    clipped = await call(toolset, "doc_read_xlsx", path="big.xlsx")
    assert clipped.endswith("已截断）")


async def test_docx_read_is_clipped(tmp_path, monkeypatch):
    monkeypatch.setattr(documents, "MAX_READ_CHARS", 20)
    toolset = make_toolset(tmp_path)
    await call(toolset, "doc_create_docx", path="长.docx", title="标题", paragraphs=["段落" * 50])
    text = await call(toolset, "doc_read_docx", path="长.docx")
    assert "已截断" in text and len(text) < 100


async def test_pdf_read_caps_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(documents, "MAX_PDF_PAGES", 1)
    toolset = make_toolset(tmp_path)
    await call(
        toolset,
        "doc_create_pdf",
        path="多页.pdf",
        title="说明",
        paragraphs=[f"第 {index} 段" for index in range(200)],
    )
    text = await call(toolset, "doc_read_pdf", path="多页.pdf", max_pages=10**9)
    assert "只读取前 1 页" in text


# ---------- 权限与错误 ----------

async def test_write_tools_hidden_and_refused_when_read_only(tmp_path):
    toolset = make_toolset(tmp_path, allow_write=False)
    names = {schema["function"]["name"] for schema in toolset.tool_schemas()}
    assert "workspace_write" not in names
    assert "workspace_read" in names
    refused = await call(toolset, "workspace_write", path="a.txt", content="x")
    assert "allow_write=false" in refused


async def test_errors_return_text_instead_of_raising(tmp_path):
    toolset = make_toolset(tmp_path)
    assert "错误" in await call(toolset, "workspace_read", path="不存在.txt")
    assert "超出工作区" in await call(toolset, "workspace_read", path="../../etc/passwd")
    assert "未知工具" in await call(toolset, "no_such_tool")


async def test_unknown_tool_reported_before_write_guard(tmp_path):
    """只读模式下未知工具要先报「未知工具」，而不是误导成写入权限问题。"""
    toolset = make_toolset(tmp_path, allow_write=False)
    assert "未知工具" in await call(toolset, "no_such_tool")
    assert "allow_write=false" in await call(toolset, "workspace_write", path="a.txt", content="x")


async def test_missing_optional_dependency_reports_install_hint(tmp_path, monkeypatch):
    real_import = documents.importlib.import_module

    def fake_import(name, *args, **kwargs):
        if name == "docx":
            raise ImportError("No module named 'docx'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(documents.importlib, "import_module", fake_import)
    with pytest.raises(DocumentError, match=r"edream\[agent\]"):
        documents.create_docx("标题", ["正文"])


async def test_agent_disabled_by_default():
    assert AgentConfig().enabled is False
    assert AgentConfig().allow_write is True


# ---------- 工具路由 ----------

class FakeSource:
    def __init__(self, name: str, tools: dict[str, str]) -> None:
        self.name = name
        self._tools = tools

    def tool_schemas(self) -> list[dict]:
        return [
            {"type": "function", "function": {"name": key, "description": "", "parameters": {}}}
            for key in self._tools
        ]

    async def run_tool_call(self, call, event=None) -> str:
        return self._tools[call.name]


async def test_router_merges_sources_and_dedups_names():
    first = FakeSource("first", {"alpha": "from-first", "shared": "first-wins"})
    second = FakeSource("second", {"shared": "from-second", "beta": "from-second"})
    router = ToolRouter([first, second])

    names = [schema["function"]["name"] for schema in router.tool_schemas()]
    assert names == ["alpha", "shared", "beta"]

    assert await router.run_tool_call(ToolCall("1", "beta", {}), None) == "from-second"
    assert await router.run_tool_call(ToolCall("2", "shared", {}), None) == "first-wins"
    assert "不存在" in await router.run_tool_call(ToolCall("3", "gamma", {}), None)


async def test_router_isolates_broken_source():
    class Broken:
        name = "broken"

        def tool_schemas(self):
            raise RuntimeError("boom")

    router = ToolRouter([Broken(), FakeSource("ok", {"alpha": "ok"})])
    assert [schema["function"]["name"] for schema in router.tool_schemas()] == ["alpha"]
    assert await router.run_tool_call(ToolCall("1", "alpha", {}), None) == "ok"


# ---------- 端到端：模型调内置工具完成文档任务 ----------

async def test_agent_core_runs_document_task_end_to_end(tmp_path):
    from edream.config import AppConfig, MemoryConfig
    from edream.core import AgentCore, MessageEvent
    from edream.llm import ChatResult, LLMProvider, ToolCall as LlmToolCall

    class DocProvider(LLMProvider):
        name = "doc"

        def __init__(self) -> None:
            self.calls = 0
            self.system = ""
            self.tools: list[str] = []
            self.tool_output = ""

        async def chat(self, messages, **kwargs) -> str:
            return "（不该走纯文本分支）"

        async def chat_with_tools(self, messages, tools, **kwargs) -> ChatResult:
            self.calls += 1
            self.system = messages[0]["content"]
            self.tools = [schema["function"]["name"] for schema in tools]
            if self.calls == 1:
                return ChatResult(
                    content="",
                    tool_calls=(
                        LlmToolCall(
                            id="c1",
                            name="doc_create_docx",
                            arguments={
                                "path": "纪要.docx",
                                "title": "会议纪要",
                                "paragraphs": ["结论：下周上线"],
                            },
                        ),
                    ),
                )
            self.tool_output = [m for m in messages if m.get("role") == "tool"][-1]["content"]
            return ChatResult(content="纪要已生成")

    config = AppConfig(
        memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "mem.db")),
        agent=AgentConfig(enabled=True, workspace=str(tmp_path / "workspace")),
    )
    provider = DocProvider()
    agent = AgentCore(config=config, llm=provider)
    toolset = AgentToolset(config.agent)
    agent.attach_agent_toolset(toolset)
    agent.attach_tool_router(ToolRouter([toolset]))
    agent.register_reply_handler("console", lambda event, reply: _noop())

    agent.submit(MessageEvent(platform="console", user_id="u1", content="帮我写份会议纪要"))
    decision = await agent.run_once()

    assert decision is not None and decision.action == "reply"
    assert provider.system.count(str(toolset.workspace.root)) == 1  # 工作区说明进了 system prompt
    assert "doc_create_docx" in provider.tools
    assert "已生成 纪要.docx" in provider.tool_output
    assert (tmp_path / "workspace" / "纪要.docx").is_file()
    assert "会议纪要" in documents.read_docx(
        (tmp_path / "workspace" / "纪要.docx").read_bytes()
    )


async def _noop() -> None:
    return None
