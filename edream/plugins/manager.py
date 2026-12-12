"""插件管理器：发现 / 加载 / 启停 / 安装 / 卸载，以及插件能力的统一执行入口。

目录约定：
    <配置目录>/plugins/            用户插件（目录包或单文件 .py）
    <配置目录>/plugins/state.json  启用/禁用状态
    <配置目录>/plugins/.data/<名>/  插件私有数据目录
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import inspect
import io
import json
import logging
import shutil
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from edream.config import DEFAULT_CONFIG_FILENAME
from edream.plugins.context import HookResult, PluginContext, PluginHost
from edream.plugins.manifest import (
    PluginError,
    PluginManifest,
    _zip_plugin_root,
    load_manifest,
    parse_manifest,
    read_manifest_from_bytes,
)
from edream.plugins.registry import CommandEntry, PluginRegistry

logger = logging.getLogger("edream.plugins")

DEFAULT_TIMEOUT = 15.0
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
STATE_FILENAME = "state.json"
DATA_DIRNAME = ".data"


def default_plugins_dir(config_path: str | Path | None) -> Path:
    """插件目录与 edream.toml 同级；未指定配置时沿用 AppConfig.load 的探测顺序。"""
    if config_path:
        base = Path(config_path).expanduser().parent
    else:
        cwd_candidate = Path.cwd() / DEFAULT_CONFIG_FILENAME
        base = cwd_candidate.parent if cwd_candidate.is_file() else Path.home() / ".edream"
    return base / "plugins"


@dataclass
class PluginRecord:
    manifest: PluginManifest
    enabled: bool = True
    loaded: bool = False
    error: str = ""
    instance: Any = None
    module_name: str = ""
    setup: Any = None  # 内置插件直接给 setup，可省掉模块导入


class PluginManager:
    def __init__(
        self, host: PluginHost, plugins_dir: Path, *, timeout: float = DEFAULT_TIMEOUT
    ) -> None:
        self._host = host
        self._dir = Path(plugins_dir)
        self._registry = PluginRegistry()
        self._records: dict[str, PluginRecord] = {}
        self._builtins: dict[str, PluginRecord] = {}
        self._load_errors: dict[str, str] = {}
        self._ctxs: dict[str, PluginContext] = {}
        self._disabled: set[str] = set()
        self._tasks: list[asyncio.Task[None]] = []
        self._timeout = timeout
        self._started = False
        self._load_state()

    # ---------- 状态持久化 ----------

    @property
    def plugins_dir(self) -> Path:
        return self._dir

    @property
    def registry(self) -> PluginRegistry:
        return self._registry

    @property
    def state_path(self) -> Path:
        return self._dir / STATE_FILENAME

    def _load_state(self) -> None:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self._disabled = set()
            return
        self._disabled = {str(name) for name in data.get("disabled", [])}

    def _save_state(self) -> None:
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(
                json.dumps({"disabled": sorted(self._disabled)}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            logger.warning("插件状态落盘失败: %s", self.state_path, exc_info=True)

    # ---------- 内置插件 ----------

    def register_builtin(self, manifest_data: dict[str, Any], setup: Any) -> None:
        manifest = parse_manifest(manifest_data, source=Path("builtin"), builtin=True)
        self._builtins[manifest.name] = PluginRecord(manifest=manifest, setup=setup)

    # ---------- 发现与加载 ----------

    def discover(self) -> list[PluginManifest]:
        """扫描插件目录；清单不合法的条目记入 _load_errors 供 WebUI 展示。"""
        found: list[PluginManifest] = []
        self._load_errors.clear()
        if not self._dir.is_dir():
            return found
        for entry in sorted(self._dir.iterdir()):
            if entry.name.startswith((".", "_")) or entry.name == STATE_FILENAME:
                continue
            try:
                if entry.is_dir():
                    if not (entry / "plugin.toml").is_file():
                        continue
                    found.append(load_manifest(entry))
                elif entry.suffix == ".py":
                    found.append(load_manifest(entry))
            except PluginError as exc:
                logger.warning("跳过插件 %s: %s", entry.name, exc)
                self._load_errors[entry.stem if entry.is_file() else entry.name] = str(exc)
        return found

    async def load_all(self) -> None:
        """重新扫描并按启用状态加载全部插件（含内置）。"""
        await self.unload_all()
        self.scan()
        for record in [*self._builtins.values(), *self._records.values()]:
            if record.enabled:
                await self._load_record(record)

    def scan(self) -> None:
        """只扫描不加载（CLI 用）：填充记录，不执行任何插件代码。"""
        self._records.clear()
        for manifest in self.discover():
            self._records[manifest.name] = PluginRecord(
                manifest=manifest, enabled=manifest.name not in self._disabled
            )

    async def load(self, name: str) -> None:
        record = self._records.get(name) or self._builtins.get(name)
        if record is None:
            raise PluginError(f"插件 {name} 不存在")
        await self._load_record(record)

    async def unload(self, name: str) -> None:
        record = self._records.get(name) or self._builtins.get(name)
        if record is None:
            return
        if record.loaded:
            await self._call_stop_hooks(name)
            await self._close_instance(record)
        self._registry.remove_plugin(name)
        self._ctxs.pop(name, None)
        if record.module_name:
            for key in [k for k in sys.modules if k == record.module_name or k.startswith(record.module_name + ".")]:
                sys.modules.pop(key, None)
        record.loaded = False
        record.instance = None
        record.module_name = ""

    async def unload_all(self) -> None:
        for name in [*self._records, *self._builtins]:
            await self.unload(name)

    async def reload(self, name: str) -> None:
        await self.unload(name)
        record = self._records.get(name) or self._builtins.get(name)
        if record is None:
            raise PluginError(f"插件 {name} 不存在")
        if record.manifest.source is not None and not record.manifest.builtin:
            manifest = load_manifest(record.manifest.source)
            record.manifest = manifest
        if record.enabled:
            await self._load_record(record)

    def _import(self, manifest: PluginManifest) -> tuple[Any, str]:
        source = manifest.source
        if source is None:
            raise PluginError("插件缺少来源路径")
        module_name = f"edream_plugin_{manifest.name.replace('-', '_')}"
        if manifest.is_single_file:
            spec = importlib.util.spec_from_file_location(module_name, source)
            if spec is None or spec.loader is None:
                raise PluginError(f"无法加载 {source.name}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            try:
                spec.loader.exec_module(module)
            except Exception:
                sys.modules.pop(module_name, None)
                raise
            return module, module_name

        init_path = source / "__init__.py"
        if not init_path.is_file():
            raise PluginError(f"{source.name} 缺少 __init__.py")
        spec = importlib.util.spec_from_file_location(
            module_name, init_path, submodule_search_locations=[str(source)]
        )
        if spec is None or spec.loader is None:
            raise PluginError(f"无法加载 {source.name}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
            if manifest.entry not in ("__init__", "__init__.py"):
                module = importlib.import_module(f"{module_name}.{manifest.entry}")
        except Exception:
            for key in [k for k in sys.modules if k == module_name or k.startswith(module_name + ".")]:
                sys.modules.pop(key, None)
            raise
        return module, module_name

    async def _load_record(self, record: PluginRecord) -> None:
        name = record.manifest.name
        record.error = ""
        record.loaded = False
        record.instance = None
        try:
            setup = record.setup
            if setup is None:
                module, module_name = self._import(record.manifest)
                record.module_name = module_name
                setup = getattr(module, "setup", None)
            if setup is None:
                raise PluginError("插件缺少 setup(ctx) 入口函数")
            ctx = PluginContext(record.manifest, self._registry, self._host)
            self._ctxs[name] = ctx
            result = setup(ctx)
            if inspect.isawaitable(result):
                result = await result
            record.instance = result
            record.loaded = True
            logger.info("插件已加载: %s v%s", name, record.manifest.version)
        except Exception as exc:  # noqa: BLE001 — 单个插件失败不影响其余
            self._registry.remove_plugin(name)
            self._ctxs.pop(name, None)
            record.error = str(exc) or type(exc).__name__
            record.loaded = False
            logger.exception("插件 %s 加载失败", name)

    async def _close_instance(self, record: PluginRecord) -> None:
        close = getattr(record.instance, "aclose", None)
        if not callable(close):
            return
        try:
            result = close()
            if inspect.isawaitable(result):
                await result
        except Exception:  # noqa: BLE001 — 清理失败只记日志
            logger.exception("插件 %s 资源释放失败", record.manifest.name)

    async def _call_stop_hooks(self, plugin: str) -> None:
        ctx = self._ctxs.get(plugin)
        if ctx is None:
            return
        for entry in self._registry.hooks("stop"):
            if entry.plugin != plugin:
                continue
            try:
                await asyncio.wait_for(entry.handler(ctx), timeout=self._timeout)
            except Exception:  # noqa: BLE001
                logger.exception("插件 %s 的 stop 钩子异常", plugin)

    # ---------- 启停 ----------

    async def enable(self, name: str, *, load: bool = True) -> None:
        record = self._records.get(name) or self._builtins.get(name)
        if record is None:
            raise PluginError(f"插件 {name} 不存在")
        record.enabled = True
        self._disabled.discard(name)
        self._save_state()
        if load and not record.loaded:
            await self._load_record(record)

    async def disable(self, name: str, *, load: bool = True) -> None:
        record = self._records.get(name) or self._builtins.get(name)
        if record is None:
            raise PluginError(f"插件 {name} 不存在")
        record.enabled = False
        self._disabled.add(name)
        self._save_state()
        if load:
            await self.unload(name)

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        for entry in self._registry.hooks("start"):
            ctx = self._ctxs.get(entry.plugin)
            if ctx is None:
                continue
            try:
                await asyncio.wait_for(entry.handler(ctx), timeout=self._timeout)
            except Exception:  # noqa: BLE001
                logger.exception("插件 %s 的 start 钩子异常", entry.plugin)
        for entry in self._registry.schedules():
            self._tasks.append(asyncio.create_task(self._run_schedule(entry)))
        logger.info(
            "插件系统已启动：%d 个插件 / %d 个指令 / %d 个工具 / %d 个定时任务",
            len([r for r in self._all_records() if r.loaded]),
            len(self._registry.commands()),
            len(self._registry.tools()),
            len(self._registry.schedules()),
        )

    async def stop(self) -> None:
        self._started = False
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        for record in self._all_records():
            if record.loaded:
                await self._call_stop_hooks(record.manifest.name)
                await self._close_instance(record)

    async def _run_schedule(self, entry) -> None:
        while True:
            await asyncio.sleep(entry.interval)
            ctx = self._ctxs.get(entry.plugin)
            if ctx is None:
                return
            try:
                await asyncio.wait_for(
                    entry.handler(ctx), timeout=max(self._timeout, entry.interval)
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — 定时任务永不中断
                logger.exception("插件 %s 的定时任务 %s 异常", entry.plugin, entry.name)

    def _all_records(self) -> list[PluginRecord]:
        return [*self._builtins.values(), *self._records.values()]

    def _ctx(self, plugin: str) -> PluginContext | None:
        return self._ctxs.get(plugin)

    # ---------- 能力执行（指令 / 工具 / 钩子） ----------

    def tool_schemas(self) -> list[dict[str, Any]]:
        return self._registry.tool_schemas()

    async def run_tool_call(self, call: Any, event: Any) -> str:
        """执行一次工具调用；失败信息回喂给模型，让它自己决定怎么办。"""
        entry = self._registry.get_tool(call.name)
        if entry is None:
            return f"工具 {call.name} 不存在或已停用"
        try:
            result = await asyncio.wait_for(
                entry.handler(call.arguments, event), timeout=self._timeout
            )
        except asyncio.TimeoutError:
            logger.warning("插件 %s 的工具 %s 超时", entry.plugin, entry.name)
            return f"工具 {entry.name} 执行超时"
        except Exception as exc:  # noqa: BLE001
            logger.exception("插件 %s 的工具 %s 异常", entry.plugin, entry.name)
            return f"工具 {entry.name} 执行失败: {exc}"
        return "" if result is None else str(result)

    async def run_command(self, entry: CommandEntry, event: Any, args: str) -> str | None:
        ctx = self._ctx(entry.plugin)
        if ctx is None:
            return f"（插件 {entry.plugin} 已停用）"
        try:
            result = await asyncio.wait_for(
                entry.handler(ctx, event, args), timeout=self._timeout
            )
        except asyncio.TimeoutError:
            return f"（插件 {entry.plugin} 的 /{entry.name} 响应超时）"
        except Exception as exc:  # noqa: BLE001
            logger.exception("插件 %s 的指令 /%s 异常", entry.plugin, entry.name)
            return f"（插件 {entry.plugin} 的 /{entry.name} 执行失败：{exc}）"
        return str(result) if result else None

    async def filter_inbound(self, events: list[Any]) -> list[Any]:
        """跑指令与 on_message 钩子；直接回复的当场投递，返回仍需 LLM 处理的事件。"""
        remaining: list[Any] = []
        for event in events:
            matched = self._registry.match_command(event.content)
            if matched is not None:
                entry, args = matched
                reply = await self.run_command(entry, event, args)
                if reply:
                    await self._host.agent.deliver_reply(event, reply)
                continue
            result = await self._run_message_hooks(event)
            if result is not None and (result.stop or result.reply):
                if result.reply:
                    await self._host.agent.deliver_reply(event, result.reply)
                continue
            remaining.append(event)
        return remaining

    async def _run_message_hooks(self, event: Any) -> HookResult | None:
        final: HookResult | None = None
        for entry in self._registry.hooks("message"):
            ctx = self._ctx(entry.plugin)
            if ctx is None:
                continue
            try:
                result = await asyncio.wait_for(entry.handler(ctx, event), timeout=self._timeout)
            except Exception:  # noqa: BLE001 — 钩子异常不阻断消息
                logger.exception("插件 %s 的 message 钩子异常", entry.plugin)
                continue
            if not isinstance(result, HookResult):
                continue
            final = (
                result
                if final is None
                else HookResult(stop=final.stop or result.stop, reply=result.reply or final.reply)
            )
            if final.stop or final.reply:
                break
        return final

    async def apply_reply_hooks(self, event: Any, reply: str) -> str:
        for entry in self._registry.hooks("reply"):
            ctx = self._ctx(entry.plugin)
            if ctx is None:
                continue
            try:
                result = await asyncio.wait_for(
                    entry.handler(ctx, event, reply), timeout=self._timeout
                )
            except Exception:  # noqa: BLE001
                logger.exception("插件 %s 的 reply 钩子异常", entry.plugin)
                continue
            if isinstance(result, str) and result.strip():
                reply = result
        return reply

    # ---------- 安装 / 卸载 ----------

    def inspect_bytes(self, filename: str, data: bytes) -> dict[str, Any]:
        """安装前预览：只读清单（含权限），不落盘。"""
        return read_manifest_from_bytes(filename, data).to_dict()

    async def inspect_url(self, url: str) -> tuple[dict[str, Any], bytes, str]:
        filename, data = await self._download(url)
        return self.inspect_bytes(filename, data), data, filename

    async def install_bytes(self, filename: str, data: bytes, *, load: bool = True) -> dict[str, Any]:
        name = Path(filename).name
        manifest = read_manifest_from_bytes(name, data)
        await self.unload(manifest.name)
        self._dir.mkdir(parents=True, exist_ok=True)
        if name.endswith(".zip"):
            target = self._dir / manifest.name
            with tempfile.TemporaryDirectory() as tmp:
                with zipfile.ZipFile(io.BytesIO(data)) as zf:
                    root = _zip_plugin_root(zf, name)
                    zf.extractall(tmp)
                source = Path(tmp) / root if root else Path(tmp)
                if target.exists():
                    shutil.rmtree(target)
                shutil.copytree(source, target)
        else:
            target = self._dir / f"{manifest.name}.py"
            target.write_bytes(data)
        self._disabled.discard(manifest.name)
        self._save_state()
        self._records[manifest.name] = PluginRecord(manifest=load_manifest(target))
        if load:
            await self._load_record(self._records[manifest.name])
        return self.describe(manifest.name)

    async def install_url(self, url: str, *, load: bool = True) -> dict[str, Any]:
        filename, data = await self._download(url)
        return await self.install_bytes(filename, data, load=load)

    async def install_path(self, path: Path, *, load: bool = True) -> dict[str, Any]:
        path = Path(path)
        if not path.exists():
            raise PluginError(f"{path} 不存在")
        if path.is_dir():
            manifest = load_manifest(path)
            await self.unload(manifest.name)
            target = self._dir / manifest.name
            self._dir.mkdir(parents=True, exist_ok=True)
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(path, target)
            self._disabled.discard(manifest.name)
            self._save_state()
            self._records[manifest.name] = PluginRecord(manifest=load_manifest(target))
            if load:
                await self._load_record(self._records[manifest.name])
            return self.describe(manifest.name)
        return await self.install_bytes(path.name, path.read_bytes(), load=load)

    async def uninstall(self, name: str) -> None:
        if name in self._builtins:
            raise PluginError("内置插件不可卸载")
        record = self._records.get(name)
        if record is None:
            raise PluginError(f"插件 {name} 未安装")
        await self.unload(name)
        source = record.manifest.source
        if source is not None and source.exists():
            if source.is_dir():
                shutil.rmtree(source, ignore_errors=True)
            else:
                source.unlink(missing_ok=True)
        self._records.pop(name, None)
        self._disabled.discard(name)
        self._save_state()

    async def _download(self, url: str) -> tuple[str, bytes]:
        if not url.lower().startswith(("http://", "https://")):
            raise PluginError("只支持 http/https 链接")
        try:
            async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
                resp = await client.get(url)
                resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise PluginError(f"下载失败: {exc}") from exc
        data = resp.content
        if len(data) > MAX_DOWNLOAD_BYTES:
            raise PluginError(f"文件超过 {MAX_DOWNLOAD_BYTES // 1024 // 1024}MB 上限")
        filename = Path(url.split("?")[0]).name or "plugin.zip"
        if not filename.endswith((".zip", ".py")):
            filename = "plugin.zip"
        return filename, data

    # ---------- 展示 ----------

    def describe(self, name: str) -> dict[str, Any]:
        record = self._records.get(name) or self._builtins.get(name)
        if record is None:
            raise PluginError(f"插件 {name} 不存在")
        manifest = record.manifest
        return {
            **manifest.to_dict(),
            "enabled": record.enabled,
            "loaded": record.loaded,
            "error": record.error,
            "counts": self._registry.count_for(name) if record.loaded else _ZERO_COUNTS,
            "source": "builtin" if manifest.builtin else str(manifest.source or ""),
        }

    def list_plugins(self) -> list[dict[str, Any]]:
        items = [self.describe(record.manifest.name) for record in self._all_records()]
        for name, error in self._load_errors.items():
            items.append(
                {
                    "name": name,
                    "version": "",
                    "description": "",
                    "author": "",
                    "api_version": 0,
                    "permissions": [],
                    "builtin": False,
                    "enabled": False,
                    "loaded": False,
                    "error": error,
                    "counts": dict(_ZERO_COUNTS),
                    "source": "",
                }
            )
        return sorted(items, key=lambda item: (not item["builtin"], item["name"]))

    def legacy_plugins(self) -> list[Any]:
        """兼容旧 /api/plugins 契约：返回带 name/description/enabled 的实例。"""
        return [record.instance for record in self._all_records() if record.instance is not None]


_ZERO_COUNTS = {"commands": 0, "tools": 0, "hooks": 0, "schedules": 0}
