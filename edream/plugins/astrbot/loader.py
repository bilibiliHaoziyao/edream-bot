"""AstrBot 插件加载器：metadata.yaml → 导入 main.py → 找到 Star 子类 → 适配注册。

适配后的处理器遵守忆梦的注册表契约：
- 指令 ``async def h(ctx, event, args) -> str | None``（结果由适配器自己投递）
- 工具 ``async def h(args: dict, event) -> str``
- 钩子 ``message`` / ``reply`` / ``start`` / ``stop`` / ``llm_request``

没转译的装饰器（``command_group`` / ``custom_filter`` / ``after_message_sent`` 等）
不会让插件加载失败，而是记进 ``unsupported``，由插件页展示给用户。
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
import re
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from edream.async_utils import run_with_timeout
from edream.core.admin import is_admin
from edream.plugins.astrbot import shim
from edream.plugins.context import HookResult
from edream.plugins.manifest import PluginError
from edream.plugins.registry import FALL_THROUGH

logger = logging.getLogger("edream.plugins.astrbot")

METADATA_FILENAMES = ("metadata.yaml", "metadata.yml")

# AstrBot 钩子 → 忆梦钩子
_HOOK_MAP = {
    "on_astrbot_loaded": "start",
    "on_plugin_loaded": "start",
    "on_plugin_unloaded": "stop",
    "on_decorating_result": "reply",
    "on_llm_request": "llm_request",
}
_UNSUPPORTED_NAMES = (
    "on_platform_loaded",
    "on_plugin_error",
    "on_waiting_llm_request",
    "on_llm_response",
    "on_agent_begin",
    "on_agent_done",
    "on_using_llm_tool",
    "on_llm_tool_respond",
    "after_message_sent",
    "button_action",
    "ui_action",
    "command_group",
    "custom_filter",
    "agent",
)

_TYPE_MAP = {
    "string": "string",
    "str": "string",
    "number": "number",
    "int": "integer",
    "integer": "integer",
    "float": "number",
    "bool": "boolean",
    "boolean": "boolean",
    "object": "object",
    "dict": "object",
    "array": "array",
    "list": "array",
}
_ARGS_HEADER = ("args", "arguments", "参数")


# ---------------------------------------------------------------- metadata.yaml


def _strip_comment(line: str) -> str:
    for index, char in enumerate(line):
        if char == "#" and (index == 0 or line[index - 1] in " \t"):
            return line[:index]
    return line


def _scalar(value: str) -> Any:
    text = value.strip()
    if not text:
        return ""
    if len(text) >= 2 and text[0] in "\"'" and text[-1] == text[0]:
        return text[1:-1]
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        return [_scalar(part) for part in inner.split(",")] if inner else []
    lowered = text.lower()
    if lowered in ("true", "yes"):
        return True
    if lowered in ("false", "no"):
        return False
    if lowered in ("null", "~", "none"):
        return None
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    return text


def parse_metadata_yaml(text: str) -> dict[str, Any]:
    """解析 metadata.yaml（最小 YAML 子集）。

    支持：``key: value``、引号、行内列表、块列表（``- item``，缩进或与键同列）、
    一层嵌套映射、``#`` 注释。遇到不支持的写法直接抛 PluginError，不猜。
    """
    root: dict[str, Any] = {}
    # (缩进, 容器, 是否与所属键同列)：同列的块列表结束时，下一个同缩进的键要回到父层
    stack: list[tuple[int, Any, bool]] = [(-1, root, False)]
    pending: tuple[int, dict[str, Any], str] | None = None
    for raw in text.splitlines():
        line = _strip_comment(raw).rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        content = line.strip()
        is_item = content.startswith("- ") or content == "-"
        if pending is not None:
            pending_indent, parent, key = pending
            if indent > pending_indent or (indent == pending_indent and is_item):
                child: Any = [] if is_item else {}
                parent[key] = child
                stack.append((indent, child, indent == pending_indent))
            else:
                parent[key] = None
            pending = None
        while len(stack) > 1 and indent < stack[-1][0]:
            stack.pop()
        if (
            len(stack) > 1
            and indent == stack[-1][0]
            and stack[-1][2]
            and isinstance(stack[-1][1], list)
            and not is_item
        ):
            stack.pop()
        container = stack[-1][1]
        if is_item:
            if not isinstance(container, list):
                raise PluginError(f"metadata.yaml 的列表项没有对应的键：{content!r}")
            container.append(_scalar(content[2:]))
            continue
        if ":" not in content:
            raise PluginError(f"metadata.yaml 无法解析的行：{content!r}")
        key, _, value = content.partition(":")
        key = key.strip()
        if not key:
            raise PluginError(f"metadata.yaml 的键为空：{content!r}")
        if not isinstance(container, dict):
            raise PluginError(f"metadata.yaml 的层级不对：{content!r}")
        if value.strip():
            container[key] = _scalar(value)
        else:
            pending = (indent, container, key)
    if pending is not None:
        pending[1][pending[2]] = None
    return root


# ---------------------------------------------------------------- 加载


@dataclass
class LoadedAstrBotPlugin:
    instance: Any
    module_name: str
    unsupported: list[str] = field(default_factory=list)


def _drop_modules(module_name: str) -> None:
    for key in [
        name for name in sys.modules if name == module_name or name.startswith(module_name + ".")
    ]:
        sys.modules.pop(key, None)


def _import_entry(source: Path, module_name: str) -> Any:
    """把插件目录装成包再导入入口模块，支持 ``from .utils import x``。"""
    entry = "main" if (source / "main.py").is_file() else source.name
    if not (source / f"{entry}.py").is_file():
        raise PluginError(f"{source.name} 里既没有 main.py 也没有 {source.name}.py")
    package = types.ModuleType(module_name)
    package.__path__ = [str(source)]
    package.__package__ = module_name
    sys.modules[module_name] = package
    try:
        return importlib.import_module(f"{module_name}.{entry}")
    except Exception:
        _drop_modules(module_name)
        raise


def _find_star_class(module: Any, module_name: str) -> type:
    candidates = list(
        dict.fromkeys(
            obj
            for obj in vars(module).values()
            if inspect.isclass(obj)
            and obj is not shim.Star
            and issubclass(obj, shim.Star)
            and getattr(obj, "__module__", "").startswith(module_name)
        )
    )
    if not candidates:
        raise PluginError("入口模块里没有找到继承自 Star 的插件类")
    # 插件自己的基类（``from .base import BaseStar``）也是 Star 子类：只留最派生的那个，
    # 否则实例是空基类、0 个处理器，却会被标成「已加载」
    leaves = [
        cls
        for cls in candidates
        if not any(other is not cls and issubclass(other, cls) for other in candidates)
    ]
    if len(leaves) > 1:
        logger.warning(
            "入口模块里有 %d 个互不继承的 Star 子类（%s），只实例化第一个",
            len(leaves),
            "、".join(cls.__name__ for cls in leaves),
        )
    return leaves[0]


def _is_admin(host: Any, raw: Any) -> bool:
    """AstrBot 的「管理员」与忆梦全局管理员同一套名单（控制台始终算管理员）。"""
    return is_admin(getattr(host, "config", None), raw)


def _needs_bot_admin(specs: list[dict[str, Any]]) -> bool:
    """处理器是否只给机器人管理员用（注册表里标成 admin_only）。

    与消息到达时的 ``_permission_ok`` 保持一致：带 MEMBER 位就是「人人可执行」；
    只标 ADMIN / GROUP_ADMIN / SHARED_GROUP_ADMIN 都算敏感——群管理员信息拿不到，
    运行时保守地按全局管理员判定，注册表也必须标成仅管理员，否则普通用户执行时
    谓词不匹配，消息会被静默吞掉。
    """
    permission = shim.PermissionType
    for spec in specs:
        if spec["type"] != "permission":
            continue
        try:
            if spec["permission"] & permission.MEMBER:
                return False
            if spec["permission"] & (
                permission.ADMIN | permission.GROUP_ADMIN | permission.SHARED_GROUP_ADMIN
            ):
                return True
        except TypeError:
            # 不是 Flag 值：谓词本来就处理不了，交给消息到达时的错误兜底，别让插件加载失败
            return False
    return False


# ---------------------------------------------------------------- 调用与结果


async def _invoke(member: Any, *args: Any, **kwargs: Any) -> list[Any]:
    """调用处理器并收集结果：协程 / 异步生成器 / 同步函数 / 同步生成器都支持。"""
    if inspect.isasyncgenfunction(member):
        return [item async for item in member(*args, **kwargs)]
    if inspect.iscoroutinefunction(member):
        value = await member(*args, **kwargs)
        return [value] if value is not None else []
    if inspect.isgeneratorfunction(member):
        return await asyncio.to_thread(lambda: list(member(*args, **kwargs)))
    value = await asyncio.to_thread(member, *args, **kwargs)
    return [value] if value is not None else []


async def _collect_texts(
    results: list[Any], event: shim.AstrMessageEvent, host: Any, timeout: float
) -> list[str]:
    texts: list[str] = []
    for item in results:
        if isinstance(item, shim.MessageEventResult) and item.is_stopped():
            event.stop_event()
        text = shim.chain_to_text(item)
        if text.strip():
            texts.append(text)
    if not texts and event.get_result() is not None:
        text = shim.chain_to_text(event.get_result().chain)
        if text.strip():
            texts.append(text)
    request = event.llm_request
    if request is not None and request.prompt.strip():
        # event.request_llm(...)：用给定 prompt 调一次主模型，结果并入回复
        system = request.system_prompt.strip() or str(
            getattr(getattr(host, "agent", None), "persona_prompt", "") or ""
        )
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        for item in request.contexts:  # 插件自己带进来的历史上下文
            if isinstance(item, dict) and item.get("role") and item.get("content") is not None:
                messages.append({"role": str(item["role"]), "content": str(item["content"])})
        messages.append({"role": "user", "content": request.prompt})
        if request.image_urls or request.func_tool is not None:
            logger.warning(
                "AstrBot 插件的 request_llm 带了图片 / 工具，忆梦的这次简单调用不支持，已忽略"
            )
        try:
            reply = await run_with_timeout(
                host.agent._llm.chat(messages), timeout=timeout
            )
        except Exception:  # noqa: BLE001 — LLM 失败不影响插件本身的结果
            reply = ""
        if reply.strip():
            texts.append(reply)
    return texts


def _predicates_ok(specs: list[dict[str, Any]], event: shim.AstrMessageEvent) -> bool:
    for spec in specs:
        kind = spec["type"]
        if kind == "permission" and not _permission_ok(spec["permission"], event):
            return False
        if kind == "platform" and not _platform_ok(spec["platform"], event):
            return False
        if kind == "message":
            if "message_type" in spec and not _message_type_ok(spec["message_type"], event):
                return False
            if "regex" in spec:
                pattern = spec["regex"]
                if not re.search(pattern, event.get_message_str()):
                    return False
    return True


def _permission_ok(flag: Any, event: shim.AstrMessageEvent) -> bool:
    permission = shim.PermissionType
    if flag & permission.MEMBER:
        return True
    if flag & (permission.ADMIN | permission.GROUP_ADMIN | permission.SHARED_GROUP_ADMIN):
        # 群管理员信息拿不到：保守按「是管理员」判定，宁可少执行
        return event.is_admin()
    return False


_PLATFORM_MAP = {
    "qq_official": shim.PlatformAdapterType.QQOFFICIAL
    | shim.PlatformAdapterType.QQOFFICIAL_WEBHOOK,
    "qq_onebot": shim.PlatformAdapterType.AIOCQHTTP,
    "console": shim.PlatformAdapterType.WEBCHAT,
}


def _platform_ok(flag: Any, event: shim.AstrMessageEvent) -> bool:
    if flag & shim.PlatformAdapterType.ALL:
        return True
    ours = _PLATFORM_MAP.get(event.get_platform_name())
    return bool(ours and (flag & ours))


def _message_type_ok(flag: Any, event: shim.AstrMessageEvent) -> bool:
    all_types = shim.EventMessageType.ALL
    # ALL 是三个位的并集：必须「全包含」才算不挑类型（单类型与它的交集非空，不能当通过）
    if (flag & all_types) == all_types:
        return True
    ours = (
        shim.EventMessageType.GROUP_MESSAGE
        if event.get_group_id()
        else shim.EventMessageType.PRIVATE_MESSAGE
    )
    return bool(flag & ours)


# ---------------------------------------------------------------- 参数与 schema


def _cast(token: str, annotation: Any, name: str) -> Any:
    text = annotation if isinstance(annotation, str) else getattr(annotation, "__name__", "")
    text = str(text).lower()
    try:
        if text in ("int", "integer"):
            return int(token)
        if text in ("float", "number"):
            return float(token)
        if text in ("bool", "boolean"):
            return token.lower() in ("1", "true", "yes", "是")
    except ValueError as exc:
        raise ValueError(f"参数 {name} 需要 {text}，实际 {token!r}") from exc
    return token


def _command_params(member: Any, args: str) -> dict[str, Any]:
    """按处理器签名把指令参数串解析成关键字参数（AstrBot 的指令参数就是这么来的）。"""
    signature = inspect.signature(member)
    params = [
        item
        for name, item in signature.parameters.items()
        if name not in ("self", "event")
        and item.kind in (item.POSITIONAL_OR_KEYWORD, item.KEYWORD_ONLY)
    ]
    if not params:
        return {}
    tokens = args.split()
    values: dict[str, Any] = {}
    index = 0
    for item in params:
        if index < len(tokens):
            values[item.name] = _cast(tokens[index], item.annotation, item.name)
            index += 1
        elif item.default is not inspect.Parameter.empty:
            values[item.name] = item.default
        else:
            needed = "、".join(param.name for param in params)
            raise ValueError(f"缺少参数 {item.name}（需要：{needed}）")
    return values


def _tool_schema(member: Any) -> tuple[str, dict[str, Any]]:
    """从函数注释解析工具说明与参数：``Args:`` 段里每行 ``名字(类型): 说明``。"""
    doc = inspect.getdoc(member) or ""
    description_lines: list[str] = []
    properties: dict[str, Any] = {}
    required: list[str] = []
    in_args = False
    for line in doc.splitlines():
        stripped = line.strip()
        if stripped.lower().rstrip(":") in _ARGS_HEADER:
            in_args = True
            continue
        if not in_args:
            description_lines.append(stripped)
            continue
        match = re.match(r"([A-Za-z_]\w*)\s*\(([^)]*)\)\s*:\s*(.*)", stripped)
        if not match:
            continue
        name, type_name, desc = match.group(1), match.group(2).strip(), match.group(3).strip()
        sub_type = None
        nested = re.match(r"(\w+)\[(\w+)\]", type_name)
        if nested:
            type_name, sub_type = nested.group(1), nested.group(2)
        json_type = _TYPE_MAP.get(type_name.lower(), "string")
        prop: dict[str, Any] = {"type": json_type, "description": desc}
        if json_type == "array":
            prop["items"] = {"type": _TYPE_MAP.get((sub_type or "string").lower(), "string")}
        properties[name] = prop
        required.append(name)
    description = " ".join(part for part in description_lines if part).strip()
    return description, {"type": "object", "properties": properties, "required": required}


def _member_params(member: Any) -> set[str]:
    try:
        signature = inspect.signature(member)
    except (TypeError, ValueError):
        return set()
    return {
        name
        for name, item in signature.parameters.items()
        if name not in ("self", "event")
        and item.kind in (item.POSITIONAL_OR_KEYWORD, item.KEYWORD_ONLY)
    }


# ---------------------------------------------------------------- 适配器工厂


def _make_command(
    name: str,
    member: Any,
    specs: list[dict[str, Any]],
    host: Any,
    timeout: float,
    sub_command: str = "",
) -> Any:
    async def handler(_ctx: Any, raw_event: Any, args: str) -> Any:
        event = shim.AstrMessageEvent(raw_event, host, admin=_is_admin(host, raw_event))
        if not _predicates_ok(specs, event):
            # 过滤器不匹配：AstrBot 里这条消息会继续交给别的处理器 / LLM，
            # 不能当成「已处理、无回复」吞掉
            return FALL_THROUGH
        if sub_command:
            tokens = args.split(None, 1)
            if not tokens or tokens[0].lower() != sub_command.lower():
                return FALL_THROUGH
            args = tokens[1] if len(tokens) > 1 else ""
        try:
            params = _command_params(member, args)
        except ValueError as exc:
            return f"（/{name} {exc}）"
        results = await _invoke(member, event, **params)
        for text in await _collect_texts(results, event, host, timeout):
            await host.agent.deliver_reply(raw_event, text)
        return None

    return handler


def _make_tool(member: Any, host: Any, timeout: float) -> Any:
    accepted = _member_params(member)

    async def handler(args: dict[str, Any], raw_event: Any) -> str:
        event = shim.AstrMessageEvent(raw_event, host, admin=_is_admin(host, raw_event))
        params = {key: value for key, value in (args or {}).items() if key in accepted}
        results = await _invoke(member, event, **params)
        texts = await _collect_texts(results, event, host, timeout)
        return "\n".join(texts)

    return handler


def _make_message_hook(member: Any, specs: list[dict[str, Any]], host: Any, timeout: float) -> Any:
    async def handler(_ctx: Any, raw_event: Any) -> HookResult | None:
        event = shim.AstrMessageEvent(raw_event, host, admin=_is_admin(host, raw_event))
        if not _predicates_ok(specs, event):
            return None
        results = await _invoke(member, event)
        texts = await _collect_texts(results, event, host, timeout)
        reply = "\n".join(texts) or None
        stop = event.is_stopped() or not event.needs_llm()
        if not stop and reply is None:
            return None
        return HookResult(stop=stop, reply=reply)

    return handler


def _make_reply_hook(member: Any, host: Any, timeout: float) -> Any:
    async def handler(_ctx: Any, raw_event: Any, reply: str) -> str | None:
        event = shim.AstrMessageEvent(raw_event, host, admin=_is_admin(host, raw_event))
        event.set_result(event.chain_result([shim.Plain(reply)]))
        results = await _invoke(member, event)
        texts = await _collect_texts(results, event, host, timeout)
        if texts:
            return "\n".join(texts)
        result = event.get_result()
        return shim.chain_to_text(result.chain) if result is not None else None

    return handler


def _make_llm_request_hook(member: Any, host: Any, timeout: float) -> Any:
    async def handler(_ctx: Any, request: Any) -> None:
        raw = getattr(request, "event", None)
        if raw is None:
            return
        event = shim.AstrMessageEvent(raw, host, admin=_is_admin(host, raw))
        await _invoke(member, event, request)

    return handler


def _make_lifecycle_hook(member: Any) -> Any:
    async def handler(_ctx: Any) -> None:
        await _invoke(member)

    return handler


def make_context_tool(
    registry: Any,
    plugin: str,
    host: Any,
    name: str,
    func: Any,
    desc: str = "",
    params: dict[str, Any] | None = None,
) -> None:
    """``context.register_llm_tool`` 的落地点：把任意函数登记成模型可调用的工具。"""
    accepted = _member_params(func)

    async def handler(args: dict[str, Any], raw_event: Any) -> str:
        event = shim.AstrMessageEvent(raw_event, host, admin=_is_admin(host, raw_event))
        kwargs = {key: value for key, value in (args or {}).items() if key in accepted}
        results = await _invoke(func, event, **kwargs)
        texts = await _collect_texts(results, event, host, 30.0)
        return "\n".join(texts)

    registry.add_tool(
        plugin,
        name,
        handler,
        description=desc or (inspect.getdoc(func) or "").strip(),
        parameters=params or {"type": "object", "properties": {}},
    )


def _classify(specs: list[dict[str, Any]]) -> str | None:
    kinds = {spec["type"] for spec in specs}
    if "command" in kinds:
        return "command"
    if "llm_tool" in kinds:
        return "tool"
    if "message" in kinds:
        return "message"
    for spec in specs:
        mapped = _HOOK_MAP.get(spec["type"])
        if mapped:
            return mapped
    return None


def _register_handlers(
    instance: Any, manifest: Any, host: Any, registry: Any, timeout: float
) -> tuple[list[str], int]:
    """把实例上的处理器按装饰器登记进注册表；返回（未转译项, 已登记数）。"""
    unsupported: list[str] = []
    registered = 0
    for attr in dir(instance):
        if attr.startswith("__"):
            continue
        try:
            member = getattr(instance, attr)
        except Exception:  # noqa: BLE001 — 属性读取失败不该掀掉整个插件
            continue
        if not callable(member):
            continue
        specs = shim.get_filters(member)
        if not specs:
            continue
        kind = _classify(specs)
        if kind is None:
            name = next(
                (spec.get("name") for spec in specs if spec["type"] == "unsupported"),
                next((spec["type"] for spec in specs), attr),
            )
            unsupported.append(f"{attr}（{name}）")
            continue
        if kind == "command":
            doc = (inspect.getdoc(member) or "").strip()
            description = doc.splitlines()[0] if doc else ""
            # 一个方法可以叠多个 @filter.command：每个指令名都要登记，不能只留第一个
            for spec in (item for item in specs if item["type"] == "command"):
                name = str(spec["name"])
                registry.add_command(
                    manifest.name,
                    name,
                    _make_command(
                        name,
                        member,
                        specs,
                        host,
                        timeout,
                        str(spec.get("sub_command") or ""),
                    ),
                    description=description,
                    aliases=tuple(spec.get("alias") or ()),
                    admin_only=_needs_bot_admin(specs),
                )
        elif kind == "tool":
            spec = next(item for item in specs if item["type"] == "llm_tool")
            description, schema = _tool_schema(member)
            registry.add_tool(
                manifest.name,
                str(spec["name"]),
                _make_tool(member, host, timeout),
                description=description,
                parameters=schema,
            )
        elif kind == "message":
            registry.add_hook(
                manifest.name, "message", _make_message_hook(member, specs, host, timeout)
            )
        elif kind == "reply":
            registry.add_hook(
                manifest.name, "reply", _make_reply_hook(member, host, timeout)
            )
        elif kind == "llm_request":
            registry.add_hook(
                manifest.name, "llm_request", _make_llm_request_hook(member, host, timeout)
            )
        else:
            registry.add_hook(manifest.name, kind, _make_lifecycle_hook(member))
        registered += 1
    return unsupported, registered


async def load_astrbot_plugin(
    manifest: Any,
    host: Any,
    registry: Any,
    *,
    manager: Any = None,
    timeout: float = 15.0,
) -> LoadedAstrBotPlugin:
    """加载一个 AstrBot 插件并把它的处理器登记进忆梦注册表。"""
    source = manifest.source
    if source is None or not Path(source).is_dir():
        raise PluginError("AstrBot 插件需要目录包（含 metadata.yaml 与 main.py）")
    source = Path(source)
    shim.install()
    module_name = f"edream_plugin_{manifest.name.encode().hex()}"
    try:
        module = _import_entry(source, module_name)
        star_cls = _find_star_class(module, module_name)
        context = shim.Context(host, registry, manifest.name, manager=manager)
        plugin_config = {}
        configs = getattr(host, "plugin_configs", None)
        if isinstance(configs, dict):
            plugin_config = dict(configs.get(manifest.name) or {})
        try:
            instance = star_cls(context, plugin_config)
        except TypeError:
            instance = star_cls(context)
        unsupported, registered = _register_handlers(
            instance, manifest, host, registry, timeout
        )
        initialize = getattr(instance, "initialize", None)
        if callable(initialize):
            if inspect.iscoroutinefunction(initialize):
                await run_with_timeout(initialize(), timeout=timeout)
            else:
                # 同步 initialize 直接跑会卡住事件循环：运行期重载时心跳和所有适配器一起停摆
                await run_with_timeout(asyncio.to_thread(initialize), timeout=timeout)
    except BaseException:
        # 加载到一半失败（或被取消）：模块必须清掉，否则改完代码再重载仍然跑旧代码
        _drop_modules(module_name)
        raise

    logger.info(
        "AstrBot 插件已加载: %s（处理器 %d 个，未转译 %d 个）",
        manifest.name,
        registered,
        len(unsupported),
    )
    return LoadedAstrBotPlugin(instance=instance, module_name=module_name, unsupported=unsupported)
