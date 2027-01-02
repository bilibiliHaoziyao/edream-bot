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
import os
import shutil
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from functools import cmp_to_key
from pathlib import Path
from typing import Any

import httpx

from edream.async_utils import run_with_timeout
from edream.config import DEFAULT_CONFIG_FILENAME
from edream.core.admin import is_admin
from edream.core.wake import evaluate, strip_wake_word
from edream.net_safety import UnsafeURLError, ensure_public_url
from edream.plugins.context import HookResult, PluginContext, PluginHost
from edream.plugins.manifest import (
    ASTRBOT_METADATA_FILENAMES,
    PluginError,
    PluginManifest,
    _guard_zip,
    _zip_plugin_root,
    is_valid_plugin_name,
    load_manifest,
    parse_manifest,
    read_manifest_from_bytes,
)
from edream.plugins.registry import FALL_THROUGH, CommandEntry, PluginRegistry
from edream.plugins.version import compare_versions, is_newer

logger = logging.getLogger("edream.plugins")

DEFAULT_TIMEOUT = 15.0
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
# 定时任务间隔下限（秒）：防止插件用过小的间隔把事件循环占满
MIN_SCHEDULE_INTERVAL = 0.05
MAX_REDIRECTS = 5
_REDIRECT_STATUS = (301, 302, 303, 307, 308)
STATE_FILENAME = "state.json"
DATA_DIRNAME = ".data"
BACKUP_DIRNAME = ".backup"
# reply 钩子执行期间在事件对象上打的标记：防止钩子里再投递时重入钩子链
_REPLY_HOOK_FLAG = "_edream_in_reply_hook"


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
    unsupported: list[str] = field(default_factory=list)  # 转译层没接的 AstrBot 处理器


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
        self._sources: dict[str, str] = {}  # 插件名 -> 安装来源 URL（用于检查更新）
        self._tasks: dict[str, list[asyncio.Task[None]]] = {}  # 插件名 -> 定时任务
        self._module_owners: dict[str, str] = {}  # 模块名 -> 占用它的插件名
        self._install_lock = asyncio.Lock()  # 安装/更新/回滚/卸载互斥
        self._timeout = timeout
        self._started = False
        self._config_fields: dict[str, list[Any]] = {}  # 插件名 -> ConfigField 列表
        if self._host.plugin_configs is None:
            self._host.plugin_configs = {}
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
        """读 state.json；任何异常形态都只告警并退到空状态，不让服务起不来。"""
        self._disabled = set()
        self._sources = {}
        try:
            raw = self.state_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError as exc:
            logger.warning("读取插件状态失败（%s），按空状态处理", exc)
            return
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            logger.warning("插件状态 %s 不是合法 JSON（%s），禁用列表与来源已重置为空", self.state_path, exc)
            return
        if not isinstance(data, dict):
            logger.warning("插件状态 %s 顶层不是对象，禁用列表与来源已重置为空", self.state_path)
            return
        disabled = data.get("disabled")
        if isinstance(disabled, list):
            self._disabled = {
                item for item in disabled if isinstance(item, str) and item.strip()
            }
        elif disabled is not None:
            logger.warning("插件状态里的 disabled 不是数组，已忽略")
        sources = data.get("sources")
        if isinstance(sources, dict):
            self._sources = {
                key: value.strip()
                for key, value in sources.items()
                if isinstance(key, str) and isinstance(value, str) and value.strip()
            }
        elif sources is not None:
            logger.warning("插件状态里的 sources 不是对象，已忽略")

    def _save_state(self) -> None:
        """原子落盘：先写临时文件再 os.replace，避免写一半被读到。"""
        payload = json.dumps(
            {
                "disabled": sorted(self._disabled),
                "sources": dict(sorted(self._sources.items())),
            },
            ensure_ascii=False,
            indent=2,
        )
        tmp_path = ""
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(dir=self._dir, prefix=".state-", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp_path, self.state_path)
        except OSError:
            if tmp_path:
                Path(tmp_path).unlink(missing_ok=True)
            logger.warning("插件状态落盘失败: %s", self.state_path, exc_info=True)

    # ---------- 内置插件 ----------

    def register_builtin(
        self, manifest_data: dict[str, Any], setup: Any, *, yield_commands: bool = False
    ) -> None:
        """登记内置插件；yield_commands=True 时它的指令名可以被其它插件抢占。

        系统指令这类「可能和用户插件撞名」的内置插件用它：用户插件无论先加载还是
        后加载、重载、启用，都能拿到 help / status 这类常见指令名，升级不会弄坏现有插件。
        """
        manifest = parse_manifest(manifest_data, source=Path("builtin"), builtin=True)
        if yield_commands:
            self._registry.set_yielding(manifest.name)
        # 内置插件的禁用状态同样从 state.json 读：否则面板里禁用后一重启就又活了
        self._builtins[manifest.name] = PluginRecord(
            manifest=manifest, setup=setup, enabled=manifest.name not in self._disabled
        )

    # ---------- 发现与加载 ----------

    def discover(self) -> list[PluginManifest]:
        """扫描插件目录；清单不合法的条目记入 _load_errors 供 WebUI 展示。"""
        found: list[PluginManifest] = []
        self._load_errors.clear()
        if not self._dir.is_dir():
            return found
        seen: dict[str, Path] = {}
        for entry in sorted(self._dir.iterdir()):
            if entry.name.startswith((".", "_")) or entry.name == STATE_FILENAME:
                continue
            try:
                if entry.is_dir():
                    has_manifest = (entry / "plugin.toml").is_file() or any(
                        (entry / filename).is_file() for filename in ASTRBOT_METADATA_FILENAMES
                    )
                    if not has_manifest:
                        continue
                    manifest = load_manifest(entry)
                elif entry.suffix == ".py":
                    manifest = load_manifest(entry)
                else:
                    continue
            except PluginError as exc:
                logger.warning("跳过插件 %s: %s", entry.name, exc)
                self._load_errors[entry.stem if entry.is_file() else entry.name] = str(exc)
                continue
            other = seen.get(manifest.name)
            if other is not None:
                # 两个不同文件声明同一个 name：只留先扫到的，另一个记成错误而不是静默覆盖
                message = f"与 {other.name} 声明了同名插件 {manifest.name}，已忽略"
                logger.warning("跳过插件 %s: %s", entry.name, message)
                self._load_errors[entry.stem if entry.is_file() else entry.name] = message
                continue
            seen[manifest.name] = entry
            found.append(manifest)
        return found

    async def load_all(self) -> None:
        """重新扫描并按启用状态加载全部插件（内置在前）。"""
        await self.unload_all()
        self.scan()
        for record in [*self._builtins.values(), *self._records.values()]:
            if record.enabled:
                await self._load_record(record)

    def scan(self) -> None:
        """只扫描不加载（CLI 用）：填充记录，不执行任何插件代码。"""
        self._records.clear()
        for manifest in self.discover():
            if manifest.name in self._builtins:
                # 与内置插件同名：用户版本不登记，避免共用注册表命名空间互相摘除
                message = f"与内置插件 {manifest.name} 同名，已忽略用户版本"
                logger.warning("跳过插件 %s: %s", manifest.source, message)
                self._load_errors[manifest.name] = message
                continue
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
        await self._cancel_tasks(name)
        if record.loaded:
            await self._call_stop_hooks(name)
            await self._close_instance(record)
        self._registry.remove_plugin(name)
        adapter_registry = getattr(self._host, "adapter_registry", None)
        if adapter_registry is not None:
            # 插件注册的平台类型一并摘掉：正在跑的实例由托管器停掉
            adapter_registry.unregister_plugin(name)
        self._ctxs.pop(name, None)
        if record.module_name:
            for key in [k for k in sys.modules if k == record.module_name or k.startswith(record.module_name + ".")]:
                sys.modules.pop(key, None)
            if self._module_owners.get(record.module_name) == name:
                self._module_owners.pop(record.module_name, None)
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
        # 模块名用 hex 编码：my-plugin 与 my_plugin 不会撞进同一个模块命名空间
        module_name = f"edream_plugin_{manifest.name.encode().hex()}"
        owner = self._module_owners.get(module_name)
        if module_name in sys.modules and owner not in (None, manifest.name):
            raise PluginError(f"模块名 {module_name} 已被插件 {owner} 占用")
        if manifest.is_single_file:
            spec = importlib.util.spec_from_file_location(module_name, source)
            if spec is None or spec.loader is None:
                raise PluginError(f"无法加载 {source.name}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            self._module_owners[module_name] = manifest.name
            try:
                spec.loader.exec_module(module)
            except Exception:
                sys.modules.pop(module_name, None)
                self._module_owners.pop(module_name, None)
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
        self._module_owners[module_name] = manifest.name
        try:
            spec.loader.exec_module(module)
            if manifest.entry not in ("__init__", "__init__.py"):
                module = importlib.import_module(f"{module_name}.{manifest.entry}")
        except Exception:
            for key in [k for k in sys.modules if k == module_name or k.startswith(module_name + ".")]:
                sys.modules.pop(key, None)
            self._module_owners.pop(module_name, None)
            raise
        return module, module_name

    async def _load_record(self, record: PluginRecord) -> None:
        name = record.manifest.name
        record.error = ""
        record.loaded = False
        # 不走 unload 直接重载时，先清掉上一轮的注册项/定时任务/实例，避免重复注册
        self._registry.remove_plugin(name)
        await self._cancel_tasks(name)
        if record.instance is not None:
            await self._close_instance(record)
        record.instance = None
        self._discover_config_schema(record)
        try:
            if record.manifest.kind == "astrbot":
                # AstrBot 生态插件：交给转译层（桩模块 + Star 子类 + 装饰器适配）
                from edream.plugins.astrbot import load_astrbot_plugin

                # 注册表按「有 ctx」判断插件是否在跑，钩子与指令执行都要用到它
                self._ctxs[name] = PluginContext(
                    record.manifest, self._registry, self._host, manager=self
                )
                loaded = await load_astrbot_plugin(
                    record.manifest,
                    self._host,
                    self._registry,
                    manager=self,
                    timeout=self._timeout,
                )
                record.instance = loaded.instance
                record.module_name = loaded.module_name
                record.unsupported = loaded.unsupported
                record.loaded = True
                logger.info(
                    "AstrBot 插件已加载: %s v%s", name, record.manifest.version
                )
            else:
                setup = record.setup
                if setup is None:
                    module, module_name = self._import(record.manifest)
                    record.module_name = module_name
                    setup = getattr(module, "setup", None)
                if setup is None:
                    raise PluginError("插件缺少 setup(ctx) 入口函数")
                ctx = PluginContext(record.manifest, self._registry, self._host, manager=self)
                self._ctxs[name] = ctx
                result = setup(ctx)
                if inspect.isawaitable(result):
                    result = await result
                record.instance = result
                record.loaded = True
                logger.info("插件已加载: %s v%s", name, record.manifest.version)
        except Exception as exc:  # noqa: BLE001 — 单个插件失败不影响其余
            if record.instance is not None:
                await self._close_instance(record)
            self._registry.remove_plugin(name)
            adapter_registry = getattr(self._host, "adapter_registry", None)
            if adapter_registry is not None:
                # 加载到一半失败：已经注册的平台类型要摘干净
                adapter_registry.unregister_plugin(name)
            self._ctxs.pop(name, None)
            record.instance = None
            record.error = str(exc) or type(exc).__name__
            record.loaded = False
            logger.exception("插件 %s 加载失败", name)
            return
        self._start_schedules_for(name)
        if self._started:
            # 运行期才加载（安装 / 启用 / 重载）的插件要补触发 start 钩子：
            # 否则 AstrBot 的 on_plugin_loaded 永远等不到
            await self._run_start_hooks(name)

    async def _close_instance(self, record: PluginRecord) -> None:
        if record.manifest.kind == "astrbot":
            terminate = getattr(record.instance, "terminate", None)
            if not callable(terminate):
                return
            try:
                result = terminate()
                if inspect.isawaitable(result):
                    await run_with_timeout(result, timeout=self._timeout)
            except Exception:  # noqa: BLE001 — 清理失败只记日志
                logger.exception("AstrBot 插件 %s 的 terminate 异常", record.manifest.name)
            return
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
                await run_with_timeout(entry.handler(ctx), timeout=self._timeout)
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
        for plugin in dict.fromkeys(entry.plugin for entry in self._registry.hooks("start")):
            await self._run_start_hooks(plugin)
        for entry in self._registry.schedules():
            self._spawn_schedule(entry)
        logger.info(
            "插件系统已启动：%d 个插件 / %d 个指令 / %d 个工具 / %d 个定时任务",
            len([r for r in self._all_records() if r.loaded]),
            len(self._registry.commands()),
            len(self._registry.tools()),
            len(self._registry.schedules()),
        )

    async def _run_start_hooks(self, plugin: str) -> None:
        ctx = self._ctxs.get(plugin)
        if ctx is None:
            return
        for entry in self._registry.hooks("start"):
            if entry.plugin != plugin:
                continue
            try:
                await run_with_timeout(entry.handler(ctx), timeout=self._timeout)
            except Exception:  # noqa: BLE001
                logger.exception("插件 %s 的 start 钩子异常", plugin)

    def track_task(self, plugin: str, task: "asyncio.Task[Any]") -> None:
        """登记插件自己起的后台任务（AstrBot 的 ``context.register_task``）：
        卸载 / 禁用 / 停止时随插件一起取消，否则任务会一直跑在已经关掉的插件上。"""
        self._tasks.setdefault(plugin, []).append(task)

    def _spawn_schedule(self, entry: Any) -> None:
        self._tasks.setdefault(entry.plugin, []).append(
            asyncio.create_task(self._run_schedule(entry))
        )

    def _start_schedules_for(self, plugin: str) -> None:
        """start() 之后才注册（安装 / 启用 / 重载）的定时任务补建任务，避免永不执行。"""
        if not self._started:
            return
        for entry in self._registry.schedules():
            if entry.plugin == plugin:
                self._spawn_schedule(entry)

    async def _cancel_tasks(self, plugin: str) -> None:
        tasks = self._tasks.pop(plugin, [])
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def stop(self) -> None:
        self._started = False
        for plugin in list(self._tasks):
            await self._cancel_tasks(plugin)
        for record in self._all_records():
            if record.loaded:
                await self._call_stop_hooks(record.manifest.name)
                await self._close_instance(record)
                # 标记为未加载：之后再 load_all() 不会重复触发 stop 钩子 / aclose
                record.loaded = False
                record.instance = None

    async def _run_schedule(self, entry) -> None:
        # 间隔下限：插件写 0.001 秒也不会把事件循环跑满（循环占用 CPU、心跳被饿死）
        interval = max(float(entry.interval), MIN_SCHEDULE_INTERVAL)
        while True:
            await asyncio.sleep(interval)
            ctx = self._ctxs.get(entry.plugin)
            if ctx is None:
                return
            try:
                await run_with_timeout(
                    entry.handler(ctx), timeout=max(self._timeout, interval)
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
            result = await run_with_timeout(
                entry.handler(call.arguments, event), timeout=self._timeout
            )
        except asyncio.TimeoutError:
            logger.warning("插件 %s 的工具 %s 超时", entry.plugin, entry.name)
            return f"工具 {entry.name} 执行超时"
        except Exception as exc:  # noqa: BLE001
            logger.exception("插件 %s 的工具 %s 异常", entry.plugin, entry.name)
            # 异常原文可能带路径 / 凭证：只回喂类型，细节留日志
            return f"工具 {entry.name} 执行失败（{type(exc).__name__}）"
        return "" if result is None else str(result)

    def match_command(self, event: Any) -> tuple[CommandEntry, str] | None:
        """按唤醒方式匹配指令：点名（@ / 唤醒词）之后可以省略 ``/``，唤醒词本身先剥掉。"""
        wake = getattr(getattr(self._host, "config", None), "wake", None)
        decision = evaluate(event, wake)
        text = event.content
        if decision.reason == "word":
            text = strip_wake_word(text, getattr(wake, "words", ()) or ())
        return self._registry.match_command(text, allow_bare=decision.addressed)

    async def run_command(self, entry: CommandEntry, event: Any, args: str) -> Any:
        """执行指令；返回回复文本、None（处理过但不回复）或 FALL_THROUGH（这条不归它管）。"""
        ctx = self._ctx(entry.plugin)
        if ctx is None:
            return f"（插件 {entry.plugin} 已停用）"
        if entry.admin_only and not is_admin(self._host.config, event):
            logger.info("非管理员尝试执行敏感指令: plugin=%s command=%s", entry.plugin, entry.name)
            return f"（/{entry.name} 仅管理员可用）"
        try:
            result = await run_with_timeout(
                entry.handler(ctx, event, args), timeout=self._timeout
            )
        except asyncio.TimeoutError:
            return f"（插件 {entry.plugin} 的 /{entry.name} 响应超时）"
        except Exception as exc:  # noqa: BLE001
            logger.exception("插件 %s 的指令 /%s 异常", entry.plugin, entry.name)
            # 异常原文可能带路径 / 凭证：用户侧只保留类型
            return f"（插件 {entry.plugin} 的 /{entry.name} 执行失败：{type(exc).__name__}）"
        if result is FALL_THROUGH:
            return FALL_THROUGH
        return str(result) if result else None

    async def filter_inbound(self, events: list[Any]) -> list[Any]:
        """跑指令与 on_message 钩子；直接回复的当场投递，返回仍需 LLM 处理的事件。"""
        remaining: list[Any] = []
        for event in events:
            matched = self.match_command(event)
            if matched is not None:
                entry, args = matched
                reply = await self.run_command(entry, event, args)
                if reply is not FALL_THROUGH:
                    if reply:
                        await self._host.agent.deliver_reply(event, reply)
                    continue
                # 处理器明确表示这条不归它管（AstrBot 指令的平台 / 权限过滤器不匹配）：
                # 按普通消息继续，否则消息既不进 LLM 也没有任何提示，等于被静默吞掉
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
                result = await run_with_timeout(entry.handler(ctx, event), timeout=self._timeout)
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
        # 钩子里再触发一次投递（AstrBot 的 on_decorating_result 里 event.send() 很常见）
        # 会重入钩子链：钩子 → 投递 → 钩子 → … 无限任务，一条都发不出去。
        # 同一事件重入时直接放行原文。事件是 frozen dataclass，走 __dict__ 读写私有标记。
        try:
            if event.__dict__.get(_REPLY_HOOK_FLAG):
                return reply
            event.__dict__[_REPLY_HOOK_FLAG] = True
        except AttributeError:  # 没有 __dict__ 的事件对象：退化成不防重入
            pass
        try:
            for entry in self._registry.hooks("reply"):
                ctx = self._ctx(entry.plugin)
                if ctx is None:
                    continue
                try:
                    result = await run_with_timeout(
                        entry.handler(ctx, event, reply), timeout=self._timeout
                    )
                except Exception:  # noqa: BLE001
                    logger.exception("插件 %s 的 reply 钩子异常", entry.plugin)
                    continue
                if isinstance(result, str) and result.strip():
                    reply = result
        finally:
            try:
                event.__dict__[_REPLY_HOOK_FLAG] = False
            except AttributeError:
                pass
        return reply

    # ---------- 安装 / 卸载 ----------

    def inspect_bytes(self, filename: str, data: bytes) -> dict[str, Any]:
        """安装前预览：只读清单（含权限），不落盘。"""
        return read_manifest_from_bytes(filename, data).to_dict()

    async def inspect_url(self, url: str) -> tuple[dict[str, Any], bytes, str]:
        """下载并预览插件包，返回（清单, 包字节, 包文件名）。

        链接指向发布清单 JSON 时先解析清单、再下载清单里的插件包；返回的始终是
        **插件包**，这样安装接口拿到 data 就能直接装，不会二次下载（预览与安装同一份数据）。
        """
        filename, data = await self._fetch_package(url)
        return self.inspect_bytes(filename, data), data, filename

    async def _package_from_manifest(self, url: str, data: bytes) -> tuple[str, bytes]:
        meta = self._parse_update_manifest(url, data)
        package_url = str(meta.get("url") or "").strip()
        if not package_url.lower().startswith(("http://", "https://")):
            raise PluginError(f"更新清单 {url} 缺少可下载的 url")
        return await self._download(package_url)

    async def _fetch_package(self, url: str) -> tuple[str, bytes]:
        """下载 url 指向的插件包；url 是发布清单 JSON 时按清单里的 url 取包。"""
        filename, data = await self._download(url)
        if filename.lower().endswith(".json"):
            return await self._package_from_manifest(url, data)
        return filename, data

    async def install_bytes(
        self, filename: str, data: bytes, *, load: bool = True, source_url: str = ""
    ) -> dict[str, Any]:
        async with self._install_lock:
            return await self._install_bytes(filename, data, load=load, source_url=source_url)

    async def _install_bytes(
        self, filename: str, data: bytes, *, load: bool = True, source_url: str = ""
    ) -> dict[str, Any]:
        if len(data) > MAX_DOWNLOAD_BYTES:
            raise PluginError(f"文件超过 {MAX_DOWNLOAD_BYTES // 1024 // 1024}MB 上限")
        name = Path(filename).name
        manifest = read_manifest_from_bytes(name, data)
        if manifest.name in self._builtins:
            raise PluginError(f"插件 {manifest.name} 与内置插件同名，不能安装")
        await self.unload(manifest.name)
        self._dir.mkdir(parents=True, exist_ok=True)
        if name.endswith(".zip"):
            target = self._dir / manifest.name
            with tempfile.TemporaryDirectory() as tmp:
                with zipfile.ZipFile(io.BytesIO(data)) as zf:
                    _guard_zip(zf, name)
                    if manifest.kind == "astrbot":
                        root = ""
                        for metadata_filename in ASTRBOT_METADATA_FILENAMES:
                            try:
                                root = _zip_plugin_root(zf, name, metadata_filename)
                                break
                            except PluginError:
                                continue
                        if not root and not any(
                            info.filename in ASTRBOT_METADATA_FILENAMES for info in zf.infolist()
                        ):
                            raise PluginError(f"{name} 内找不到 metadata.yaml")
                    else:
                        root = _zip_plugin_root(zf, name)
                    zf.extractall(tmp)
                source = Path(tmp) / root if root else Path(tmp)
                self._drop_stale_form(manifest.name, keep="dir")
                if target.exists():
                    shutil.rmtree(target)
                shutil.copytree(source, target)
        else:
            target = self._dir / f"{manifest.name}.py"
            self._drop_stale_form(manifest.name, keep="file")
            target.write_bytes(data)
        was_disabled = manifest.name in self._disabled
        self._disabled.discard(manifest.name)
        if source_url:
            self._sources[manifest.name] = source_url
        self._save_state()
        self._records[manifest.name] = PluginRecord(manifest=load_manifest(target))
        if load:
            await self._load_record(self._records[manifest.name])
        return {**self.describe(manifest.name), "auto_enabled": was_disabled}

    def _drop_stale_form(self, name: str, *, keep: str) -> None:
        """清理同名异形态残留：目录包与单文件 .py 不能并存，否则 scan() 会互相覆盖。"""
        if keep == "dir":
            stale = self._dir / f"{name}.py"
            if stale.is_file():
                stale.unlink(missing_ok=True)
        else:
            stale = self._dir / name
            if stale.is_dir():
                shutil.rmtree(stale, ignore_errors=True)

    async def install_url(
        self,
        url: str,
        *,
        load: bool = True,
        data: bytes | None = None,
        filename: str | None = None,
    ) -> dict[str, Any]:
        """从链接安装；链接指向发布清单 JSON 时按清单里的 url 取插件包。

        安装来源统一记为传入的 ``url``，这样后续检查更新能回到同一份清单。
        传入 ``data`` / ``filename``（预览阶段已下载的同一份包）时直接安装，不再下载。
        """
        if data is None or filename is None:
            filename, data = await self._fetch_package(url)
        elif str(filename).lower().endswith(".json"):
            filename, data = await self._package_from_manifest(url, data)
        async with self._install_lock:
            return await self._install_bytes(filename, data, load=load, source_url=url)

    async def install_path(self, path: Path, *, load: bool = True) -> dict[str, Any]:
        async with self._install_lock:
            return await self._install_path(path, load=load)

    async def _install_path(self, path: Path, *, load: bool = True) -> dict[str, Any]:
        path = Path(path)
        if not path.exists():
            raise PluginError(f"{path} 不存在")
        if path.is_dir():
            manifest = load_manifest(path)
            if manifest.name in self._builtins:
                raise PluginError(f"插件 {manifest.name} 与内置插件同名，不能安装")
            await self.unload(manifest.name)
            target = self._dir / manifest.name
            self._dir.mkdir(parents=True, exist_ok=True)
            self._drop_stale_form(manifest.name, keep="dir")
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(path, target)
            was_disabled = manifest.name in self._disabled
            self._disabled.discard(manifest.name)
            self._save_state()
            self._records[manifest.name] = PluginRecord(manifest=load_manifest(target))
            if load:
                await self._load_record(self._records[manifest.name])
            return {**self.describe(manifest.name), "auto_enabled": was_disabled}
        return await self._install_bytes(path.name, path.read_bytes(), load=load)

    async def uninstall(self, name: str) -> None:
        async with self._install_lock:
            record = self._records.get(name)
            if record is None:
                if name in self._builtins:
                    raise PluginError("内置插件不可卸载")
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
            self._sources.pop(name, None)
            self._save_state()

    async def _download(self, url: str) -> tuple[str, bytes]:
        """流式下载并逐跳校验地址；体积超限立刻中断，不把整个响应体读进内存。"""
        if not url.lower().startswith(("http://", "https://")):
            raise PluginError("只支持 http/https 链接")
        current = url
        data = b""
        try:
            async with httpx.AsyncClient(timeout=60.0, follow_redirects=False) as client:
                for _ in range(MAX_REDIRECTS + 1):
                    try:
                        await ensure_public_url(current)
                    except UnsafeURLError as exc:
                        raise PluginError(str(exc)) from exc
                    async with client.stream("GET", current) as resp:
                        location = resp.headers.get("location")
                        if resp.status_code in _REDIRECT_STATUS and location:
                            current = str(resp.url.join(location))
                            continue
                        resp.raise_for_status()
                        chunks: list[bytes] = []
                        size = 0
                        async for chunk in resp.aiter_bytes():
                            size += len(chunk)
                            if size > MAX_DOWNLOAD_BYTES:
                                raise PluginError(
                                    f"文件超过 {MAX_DOWNLOAD_BYTES // 1024 // 1024}MB 上限"
                                )
                            chunks.append(chunk)
                        data = b"".join(chunks)
                    break
                else:
                    raise PluginError(f"重定向次数过多: {url}")
        except httpx.HTTPError as exc:
            raise PluginError(f"下载失败: {exc}") from exc
        filename = Path(url.split("?")[0]).name or "plugin.zip"
        if not filename.endswith((".zip", ".py", ".json")):
            filename = "plugin.zip"
        return filename, data

    # ---------- 更新 / 回滚 ----------

    def update_source(self, name: str) -> str:
        """更新地址：清单里的 update_url 优先，其次是安装时记下的来源 URL。"""
        record = self._records.get(name) or self._builtins.get(name)
        if record is None:
            raise PluginError(f"插件 {name} 不存在")
        if record.manifest.builtin:
            raise PluginError("内置插件随主程序更新，不支持单独更新")
        if record.manifest.kind == "astrbot":
            # AstrBot 的 repo 是仓库主页而不是发布清单：只用安装时记下的包直链
            return self._sources.get(name, "")
        return record.manifest.update_url or self._sources.get(name, "")

    @staticmethod
    def _parse_update_manifest(url: str, data: bytes) -> dict[str, Any]:
        try:
            meta = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PluginError(f"更新清单 {url} 不是合法 JSON: {exc}") from exc
        if not isinstance(meta, dict) or not str(meta.get("version") or "").strip():
            raise PluginError(f"更新清单 {url} 缺少 version 字段")
        return meta

    async def _fetch_remote(self, url: str) -> tuple[dict[str, Any], bytes | None, str]:
        """拉取更新来源，只读清单不执行任何代码。

        地址指向 ``.json`` 时视为发布清单（``{name, version, url, notes}``），只下载
        这份小清单；指向 ``.zip`` / ``.py`` 时下载插件包并用 AST/tomllib 读清单。
        """
        filename, data = await self._download(url)
        if filename.lower().endswith(".json"):
            return self._parse_update_manifest(url, data), None, filename
        manifest = read_manifest_from_bytes(filename, data)
        return manifest.to_dict(), data, filename

    async def _resolve_update(self, name: str) -> tuple[dict[str, Any], bytes | None, str, str]:
        """返回（远端清单, 插件包字节或 None, 文件名, 下载地址）；不下载清单外的包。"""
        url = self.update_source(name)
        if not url:
            raise PluginError(
                f"插件 {name} 没有更新地址：在 plugin.toml 写 update_url，或从 URL 安装"
            )
        meta, data, filename = await self._fetch_remote(url)
        remote_name = str(meta.get("name") or "").strip()
        if remote_name and remote_name != name:
            raise PluginError(f"更新来源里的插件名 {remote_name} 与 {name} 不一致")
        return meta, data, filename, str(meta.get("url") or url).strip()

    async def check_update(self, name: str) -> dict[str, Any]:
        """检查更新：只拉清单比版本，不安装、不执行代码。"""
        record = self._records.get(name) or self._builtins.get(name)
        if record is None:
            raise PluginError(f"插件 {name} 不存在")
        current = record.manifest.version
        meta, _data, _filename, download_url = await self._resolve_update(name)
        latest = str(meta.get("version") or "0.0.0")
        return {
            "name": name,
            "current": current,
            "latest": latest,
            "has_update": is_newer(latest, current),
            "download_url": download_url,
            "notes": str(meta.get("notes") or ""),
            "permissions": list(meta.get("permissions") or []),
        }

    async def update(
        self, name: str, *, force: bool = False, backup: bool = True, load: bool = True
    ) -> dict[str, Any]:
        """更新到远端最新版；默认先把旧版备份到 ``.backup/<名>/<版本>`` 以便回滚。"""
        record = self._records.get(name)
        if record is None:
            raise PluginError(f"插件 {name} 未安装")
        current = record.manifest.version
        meta, data, filename, download_url = await self._resolve_update(name)
        latest = str(meta.get("version") or "0.0.0")
        if not force and not is_newer(latest, current):
            raise PluginError(f"插件 {name} 已是最新（本地 {current}，远端 {latest}）")
        if data is None:
            if not download_url.lower().startswith(("http://", "https://")):
                raise PluginError(f"更新清单缺少可下载的 url: {download_url!r}")
            filename, data = await self._download(download_url)
            package = read_manifest_from_bytes(filename, data)
            if package.name != name:
                raise PluginError(f"更新包里的插件名 {package.name} 与 {name} 不一致")
            if not force and not is_newer(package.version, current):
                raise PluginError(
                    f"更新包版本 {package.version} 不比本地 {current} 新"
                )
        source_url = self.update_source(name)
        async with self._install_lock:
            backup_path = self._backup(name, current) if backup else ""
            installed = await self._install_bytes(
                filename, data, load=load, source_url=source_url
            )
        logger.info("插件 %s 已更新: %s -> %s", name, current, installed["version"])
        return {
            "previous": current,
            "backup": backup_path,
            "plugin": installed,
        }

    def _backup_root(self) -> Path:
        return (self._dir / BACKUP_DIRNAME).resolve()

    def _backup_base(self, name: str) -> Path:
        """校验插件名并返回它的备份目录；名字非法或解析后越界一律拒绝。"""
        record = self._records.get(name)
        kind = record.manifest.kind if record is not None else "native"
        if not is_valid_plugin_name(name or "", kind):
            raise PluginError(f"插件名 {name!r} 不合法")
        base = (self._dir / BACKUP_DIRNAME / name).resolve()
        if not base.is_relative_to(self._backup_root()):
            raise PluginError(f"备份路径越界: {name!r}")
        return base

    def _backup(self, name: str, version: str) -> str:
        base = self._backup_base(name)  # 名字非法或越界直接拒绝
        record = self._records.get(name)
        source = record.manifest.source if record is not None else None
        if source is None or not source.exists():
            return ""
        target = (base / (version or "0.0.0")).resolve()
        # 版本号会被拼进路径：解析后的目标必须仍落在 .backup 内，否则拒绝（防目录穿越删除）
        if target == self._backup_root() or not target.is_relative_to(self._backup_root()):
            raise PluginError(f"备份路径越界: {name} {version!r}")
        try:
            if target.exists():
                shutil.rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.is_dir():
                shutil.copytree(source, target)
            else:
                target.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target / source.name)
        except OSError as exc:
            raise PluginError(f"备份插件 {name} 失败: {exc}") from exc
        # 半截备份不算成功：目录包必须有 plugin.toml，单文件必须真的拷过来了
        if source.is_dir():
            if not (target / "plugin.toml").is_file():
                raise PluginError(f"备份插件 {name} 失败：备份内容缺少 plugin.toml")
        elif not (target / source.name).is_file():
            raise PluginError(f"备份插件 {name} 失败：备份内容不完整")
        return str(target)

    def backups(self, name: str) -> list[str]:
        """可回滚的版本列表，新的在前（按语义化版本比较，正式版优先于预发布）。"""
        base = self._backup_base(name)
        if not base.is_dir():
            return []
        versions = [item.name for item in base.iterdir() if item.is_dir()]
        return sorted(versions, key=cmp_to_key(compare_versions), reverse=True)

    async def rollback(self, name: str, version: str = "", *, load: bool = True) -> dict[str, Any]:
        """回滚到备份版本（默认最近一次备份）；插件必须仍然安装着。"""
        if name not in self._records:
            raise PluginError(f"插件 {name} 未安装，不能回滚")
        available = self.backups(name)
        if not available:
            raise PluginError(f"插件 {name} 没有可回滚的备份")
        target_version = version or available[0]
        if target_version not in available:
            raise PluginError(f"插件 {name} 没有 {target_version} 的备份")
        base = self._backup_base(name) / target_version
        entries = [item for item in base.iterdir() if not item.name.startswith(".")]
        if len(entries) == 1 and entries[0].is_file():
            source: Path = entries[0]
        elif (base / "plugin.toml").is_file():
            source = base
        else:
            raise PluginError(f"备份 {target_version} 已损坏")
        async with self._install_lock:
            installed = await self._install_path(source, load=load)
        logger.info("插件 %s 已回滚到 %s", name, installed["version"])
        return {"restored": target_version, "plugin": installed}

    # ---------- 展示 ----------

    def describe(self, name: str) -> dict[str, Any]:
        record = self._builtins.get(name) or self._records.get(name)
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
            "source_url": self._sources.get(name, ""),
            "backups": self.backups(name) if not manifest.builtin else [],
            "unsupported": list(record.unsupported),
            "config": self.config_schema(name),
        }

    def list_plugins(self) -> list[dict[str, Any]]:
        items = [self.describe(name) for name in self._builtins]
        # 内置优先：与内置同名的用户记录不重复展示
        items += [
            self.describe(record.manifest.name)
            for record in self._records.values()
            if record.manifest.name not in self._builtins
        ]
        for name, error in self._load_errors.items():
            items.append(
                {
                    "name": name,
                    "version": "",
                    "description": "",
                    "author": "",
                    "api_version": 0,
                    "permissions": [],
                    "update_url": "",
                    "builtin": False,
                    "enabled": False,
                    "loaded": False,
                    "error": error,
                    "counts": dict(_ZERO_COUNTS),
                    "source": "",
                    "source_url": "",
                    "backups": [],
                    "kind": "native",
                    "unsupported": [],
                    "config": {},
                }
            )
        return sorted(items, key=lambda item: (not item["builtin"], item["name"]))

    # ---------- 插件配置（声明式 schema） ----------

    def has_plugin(self, name: str) -> bool:
        return name in self._builtins or name in self._records

    def config_schema(self, name: str) -> dict[str, Any]:
        """插件的配置 schema（字段列表 + 当前值）；未声明配置的插件返回空 dict。"""
        fields = self._config_fields.get(name) or []
        if not fields:
            return {}
        current = (self._host.plugin_configs or {}).get(name) or {}
        return {
            "fields": [field.to_dict() for field in fields],
            "values": dict(current),
        }

    def plugin_config(self, name: str) -> dict[str, Any]:
        """插件当前配置（默认值已补齐）。"""
        return dict((self._host.plugin_configs or {}).get(name) or {})

    def set_plugin_config(self, name: str, values: dict[str, Any]) -> dict[str, Any]:
        """校验并保存插件配置；返回保存后的完整值。未知插件 / 无 schema / 非法值抛 PluginError。"""
        from edream.plugins.plugin_config import merge_values, save_config

        record = self._builtins.get(name) or self._records.get(name)
        if record is None:
            raise PluginError(f"插件 {name} 不存在")
        fields = self._config_fields.get(name) or []
        if not fields:
            raise PluginError(f"插件 {name} 没有声明配置项")
        if not isinstance(values, dict):
            raise PluginError("插件配置必须是对象")
        try:
            merged = merge_values(fields, values)
        except ValueError as exc:
            raise PluginError(str(exc)) from exc
        # 只接受 schema 里声明过的键，并校验类型
        cleaned: dict[str, Any] = {}
        by_key = {field.key: field for field in fields}
        for key, raw in values.items():
            field = by_key.get(key)
            if field is None:
                continue
            try:
                from edream.plugins.plugin_config import coerce_value

                cleaned[key] = coerce_value(field, raw)
            except ValueError as exc:
                raise PluginError(str(exc)) from exc
        result = {**merged, **cleaned}
        save_config(self._dir, name, result)
        if self._host.plugin_configs is None:
            self._host.plugin_configs = {}
        self._host.plugin_configs[name] = result
        return result

    def _load_config(self, name: str) -> None:
        """加载插件配置：按 schema 合并默认值，写进 host.plugin_configs。"""
        from edream.plugins.plugin_config import load_config, merge_values

        fields = self._config_fields.get(name) or []
        if not fields:
            return
        stored = load_config(self._dir, name)
        values = merge_values(fields, stored)
        if self._host.plugin_configs is None:
            self._host.plugin_configs = {}
        self._host.plugin_configs[name] = values

    def _discover_config_schema(self, record: PluginRecord) -> None:
        """读取插件声明的配置 schema（原生清单 / AstrBot _conf_schema.json）。"""
        from edream.plugins.plugin_config import (
            normalize_astrbot_schema,
            normalize_native_schema,
        )

        name = record.manifest.name
        source = record.manifest.source
        fields: list[Any] = []
        try:
            if record.manifest.kind == "astrbot" and source is not None and Path(source).is_dir():
                schema_path = Path(source) / "_conf_schema.json"
                if schema_path.is_file():
                    import json as _json

                    fields = normalize_astrbot_schema(
                        _json.loads(schema_path.read_text(encoding="utf-8"))
                    )
            elif source is not None and Path(source).is_dir():
                toml_path = Path(source) / "plugin.toml"
                if toml_path.is_file():
                    import tomllib

                    with open(toml_path, "rb") as fh:
                        fields = normalize_native_schema(tomllib.load(fh).get("config"))
            elif source is not None and Path(source).suffix == ".py":
                from edream.plugins.manifest import _meta_from_py

                fields = normalize_native_schema(_meta_from_py(Path(source)).get("config"))
        except Exception:  # noqa: BLE001 — 配置 schema 解析失败不影响插件加载
            logger.warning("插件 %s 的配置 schema 解析失败，已忽略", name)
            fields = []
        if fields:
            self._config_fields[name] = fields
            self._load_config(name)

    async def run_llm_request_hooks(self, request: Any) -> None:
        """调用 LLM 前让插件改写请求（``llm_request`` 钩子；AstrBot 同名钩子经转译层接入）。"""
        for entry in self._registry.hooks("llm_request"):
            ctx = self._ctx(entry.plugin)
            if ctx is None:
                continue
            try:
                await run_with_timeout(
                    entry.handler(ctx, request), timeout=self._timeout
                )
            except Exception:  # noqa: BLE001 — 单个钩子失败不影响本轮决策
                logger.exception("插件 %s 的 llm_request 钩子异常", entry.plugin)

    def legacy_plugins(self) -> list[Any]:
        """兼容旧 /api/plugins 契约：返回带 name/description/enabled 的实例。

        AstrBot 插件的实例是 Star 对象，不满足这个旧契约，由 /api/plugins/manage 展示。
        """
        return [
            record.instance
            for record in self._all_records()
            if record.instance is not None and record.manifest.kind != "astrbot"
        ]


_ZERO_COUNTS = {"commands": 0, "tools": 0, "hooks": 0, "schedules": 0}
