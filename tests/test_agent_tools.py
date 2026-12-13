"""Agent 文档助手：沙箱边界、内置工具执行、工具路由合并。"""

from __future__ import annotations

import json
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
    assert workspace.search("^第一", "notes", regex=True)[0]["line"] == 2


def test_workspace_rejects_binary_and_oversized(tmp_path):
    workspace = Workspace.create(tmp_path / "ws", max_file_bytes=64)
    (workspace.root / "bin.dat").write_bytes(b"\x00\x01\x02")
    with pytest.raises(WorkspaceError, match="二进制"):
        workspace.read_text("bin.dat")
    with pytest.raises(WorkspaceError, match="上限"):
        workspace.write_text("big.txt", "x" * 128)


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
