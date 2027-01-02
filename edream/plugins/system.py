"""内置系统指令插件：指令帮助、运行状态、管理员名单与运行维护。

注册时标成「指令名可让位」（PluginManager.register_builtin(..., yield_commands=True)）：
help / status 这类常见指令名如果被用户插件占了，系统这边让出那一条，
保证升级不会让现有插件加载失败——不论谁先加载。
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable, Iterable
from typing import Any

from edream import __version__
from edream.core.admin import admin_ids, is_admin
from edream.plugins.manifest import PluginError
from edream.plugins.registry import CommandEntry

MANIFEST: dict[str, Any] = {
    "name": "system",
    "version": "0.7.5",
    "description": "系统指令：指令帮助、运行状态、管理员名单与运行维护",
    "author": "MuHan Studio",
    "api_version": 1,
    "permissions": ["commands"],
}

# 重启 / 关闭前留给回复投递的时间：先让「正在重启…」发出去，再触发停机清理
_CONTROL_DELAY_SECONDS = 0.8
# 全服好感度最多列出的用户数
_MAX_RELATION_ROWS = 30

# 帮助里最多列出的指令条数：超出只提示数量，避免一条消息刷爆屏幕
_MAX_HELP_LINES = 40
_PLATFORM_LABELS = {
    "qq_onebot": "OneBot 接入，填 QQ 号",
    "qq_official": "QQ 官方机器人，填 openid",
    "console": "控制台",
}


def _command_line(entry: CommandEntry) -> str:
    """一行指令说明：``🔒 /admin list | add <用户id> — 管理管理员名单``。"""
    lock = "🔒 " if entry.admin_only else ""
    usage = entry.usage.strip()
    if usage and usage != f"/{entry.name}":
        head = f"{lock}{usage}"
    else:
        head = f"{lock}/{entry.name}"
    if entry.aliases:
        head += f"（别名 {' / '.join(entry.aliases)}）"
    return f"  {head} — {entry.description or '（无说明）'}"


def _log_reload_result(task: asyncio.Task[Any]) -> None:
    """后台重载（指令超时后）跑完时把异常取走并记一行，不留「never retrieved」。"""
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logging.getLogger("edream.plugins.system").warning("后台重载失败: %s", error)


def render_help(entries: Iterable[CommandEntry], persona_name: str) -> str:
    """把全部已注册指令按插件分组渲染成帮助文本（system 自己的指令排在最后）。"""
    grouped: dict[str, list[CommandEntry]] = {}
    for entry in entries:
        grouped.setdefault(entry.plugin, []).append(entry)
    lines = [
        f"{persona_name} · 指令帮助",
        "发送「/指令 参数」即可；点名之后（@ 他 / 唤醒词）可以省略斜杠。",
        "带 🔒 的指令仅管理员可用。",
    ]
    shown = 0
    hidden = 0
    for plugin in sorted(grouped, key=lambda name: (name == "system", name)):
        rows = []
        for entry in sorted(grouped[plugin], key=lambda item: item.name):
            if shown >= _MAX_HELP_LINES:
                hidden += 1
                continue
            rows.append(_command_line(entry))
            shown += 1
        if rows:
            lines.append(f"【{plugin}】")
            lines.extend(rows)
    if hidden:
        lines.append(f"……另有 {hidden} 条指令未列出（可在插件页查看各插件）")
    return "\n".join(lines)


def setup(ctx: Any) -> Any:
    """注册系统指令；与用户插件撞名的指令只告警跳过，不影响其余指令。"""

    def command(
        name: str,
        handler: Callable[..., Any],
        *,
        description: str,
        usage: str,
        aliases: tuple[str, ...] = (),
        admin_only: bool = False,
    ) -> None:
        try:
            ctx.register_command(
                name,
                handler,
                description=description,
                usage=usage,
                aliases=aliases,
                admin_only=admin_only,
            )
        except PluginError as exc:
            ctx.logger.warning("系统指令 /%s 未注册：%s", name, exc)

    # ---------- 公开指令 ----------

    async def _help(_c: Any, _event: Any, _args: str) -> str:
        return render_help(ctx.commands(), ctx.config.persona.name)

    async def _status(_c: Any, event: Any, _args: str) -> str:
        config = ctx.config
        manager = ctx.manager
        loaded = (
            len([item for item in manager.list_plugins() if item["loaded"]])
            if manager is not None
            else 0
        )
        platform = str(getattr(event, "platform", "") or "")
        user_id = str(getattr(event, "user_id", "") or "")
        id_hint = _PLATFORM_LABELS.get(platform, platform)
        current = config.llm.active_provider()
        wake = "开启（未唤醒的消息只进上下文）" if config.wake.enabled else "关闭（每条消息都判断）"
        return "\n".join(
            [
                f"{config.persona.name} v{__version__}",
                f"模型：{current.model or '（未选）'}（{current.type}）",
                f"插件：已加载 {loaded} 个，指令 {len(ctx.commands())} 条",
                f"唤醒门控：{wake}",
                f"你的用户 id：{user_id or '（未知）'}（{id_hint}）",
                f"管理员：{'是' if is_admin(config, event) else '否'}",
            ]
        )

    # ---------- 管理员指令 ----------

    def _save(result: Any) -> bool:
        """把补丁结果同步进运行时并落盘；返回是否写进配置文件。"""
        from edream.webui_api import resolve_config_path, save_config_file

        if result.reloaded:
            ctx.agent.sync_runtime_config(result.reloaded)
        return save_config_file(result.saved_config, resolve_config_path(ctx.config_path))

    async def _admin(_c: Any, _event: Any, args: str) -> str:
        parts = args.split()
        action = parts[0].lower() if parts else "list"
        users = list(ctx.config.admin.users)
        if action == "list":
            listed = "、".join(users) if users else "（未设置）"
            extra = sorted(admin_ids(ctx.config) - set(users))
            tail = f"\nAstrBot 管理员：{'、'.join(extra)}" if extra else ""
            return f"管理员名单：{listed}{tail}"
        if action not in ("add", "remove"):
            return "用法：/admin list | add <用户id> | remove <用户id>"
        if len(parts) < 2:
            return f"用法：/admin {action} <用户id>"
        target = parts[1].strip()
        if action == "add":
            if target in users:
                return f"{target} 已经是管理员"
            users.append(target)
        elif target not in users:
            return f"{target} 不在管理员名单里"
        else:
            users.remove(target)
        try:
            saved = _save(ctx.config.apply_runtime_patch({"admin": {"users": users}}))
        except (ValueError, TypeError) as exc:
            return f"（管理员名单更新失败：{exc}）"
        verb = "已添加" if action == "add" else "已移除"
        note = "" if saved else "（配置文件落盘失败，重启后失效）"
        return f"{verb}管理员 {target}{note}"

    async def _reload(_c: Any, _event: Any, args: str) -> str:
        manager = ctx.manager
        if manager is None:
            return "（插件系统未接入）"
        name = args.strip()
        # 指令有执行超时：重载一旦被取消会停在「卸了一半」的中间态，这里用 shield
        # 让它在后台跑完（用户看到的是超时提示，插件系统本身保持一致）
        task = asyncio.ensure_future(manager.reload(name) if name else manager.load_all())
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            task.add_done_callback(_log_reload_result)
            raise
        except PluginError as exc:
            return f"（重载失败：{exc}）"
        items = manager.list_plugins()
        loaded = [item["name"] for item in items if item["loaded"]]
        failed = [f"{item['name']}：{item['error']}" for item in items if item["error"]]
        scope = f"插件 {name}" if name else "全部插件"
        lines = [f"已重载{scope}：成功 {len(loaded)} 个"]
        lines.extend(f"  失败 {item}" for item in failed)
        return "\n".join(lines)

    async def _preset(_c: Any, _event: Any, args: str) -> str:
        from edream.config.presets import PRESETS, apply_preset

        mode = args.strip().lower()
        options = " | ".join(PRESETS)
        if not mode:
            current = ctx.config.preset.mode
            label = PRESETS[current].label if current in PRESETS else current
            return f"当前预设：{label}（{current}）\n切换：/preset {options}"
        if mode not in PRESETS:
            return f"未知预设 {mode}；可选：/preset {options}"
        try:
            result, changed = apply_preset(ctx.config, mode)
        except (ValueError, TypeError) as exc:
            return f"（预设切换失败：{exc}）"
        saved = _save(result)
        note = "" if saved else "（配置文件落盘失败，重启后失效）"
        restart = "；部分设置需重启后生效" if result.restart_required else ""
        return f"已切换到 {PRESETS[mode].label}（改动 {len(changed)} 项{restart}）{note}"

    async def _reset(_c: Any, event: Any, _args: str) -> str:
        ctx.agent.reset_conversation(ctx.agent._key_for(event))
        return "（当前会话的短期上下文已清空，长期记忆保留）"

    async def _share(_c: Any, event: Any, args: str) -> str:
        """本人私聊管理记忆分享授权；WebUI / 控制台 token 不能代替用户本人确认。"""
        if getattr(event, "platform", "") == "console":
            return "（分享授权请通过已接入的聊天平台私聊使用 /share）"
        if getattr(event, "chat_type", "") != "private" or getattr(event, "group_id", ""):
            return "（分享授权只能在私聊中使用，不能在群里操作）"
        sharing = getattr(ctx.agent, "sharing", None)
        memory = getattr(ctx.agent, "memory", None)
        if sharing is None or memory is None:
            return "（长期记忆未启用，无法管理分享授权）"
        actor = ctx.agent._owner_of(event)
        if not actor:
            return "（无法确认你的用户主体，已拒绝操作）"
        parts = (args or "").split()
        action = parts[0].lower() if parts else "list"
        usage = (
            "用法：/share list | grant <记忆id> <接收人principal_id> "
            "<reply|proactive> <有效期小时> | confirm <确认码> | revoke <授权id>"
        )
        if action == "list":
            rows = sharing.list_for_grantor(actor)
            if not rows:
                return "（你还没有分享授权）"
            lines = ["你的分享授权："]
            for row in rows[:20]:
                expires = time.strftime(
                    "%Y-%m-%d %H:%M", time.localtime(float(row["expires_at"]))
                )
                lines.append(
                    f"  {row['grant_id']} · 记忆 {row['memory_id']} → "
                    f"{row['recipient_principal_id']} · {row['purpose']} · "
                    f"{row['status']} · 到期 {expires}"
                )
            if len(rows) > 20:
                lines.append(f"  ……另有 {len(rows) - 20} 条未列出")
            return "\n".join(lines)
        if action == "grant":
            if len(parts) != 5:
                return usage
            _, memory_id, recipient, purpose, hours_text = parts
            try:
                hours = float(hours_text)
                if not math.isfinite(hours) or hours <= 0:
                    raise ValueError
            except ValueError:
                return "（有效期必须是大于 0 的小时数）"
            try:
                code = sharing.prepare(
                    grantor_principal_id=actor,
                    recipient_principal_id=recipient,
                    memory_id=memory_id,
                    purpose=purpose,
                    expires_at=time.time() + hours * 3600,
                )
            except ValueError as exc:
                return f"（无法准备分享授权：{exc}）"
            return (
                f"已生成一次性确认码：{code}（5 分钟内有效）\n"
                f"确认请发送：/share confirm {code}"
            )
        if action == "confirm":
            if len(parts) != 2:
                return usage
            try:
                grant_id = sharing.confirm(parts[1], grantor_principal_id=actor)
            except ValueError as exc:
                return f"（分享授权确认失败：{exc}）"
            return f"已创建分享授权：{grant_id}"
        if action == "revoke":
            if len(parts) != 2:
                return usage
            grant_id = parts[1]
            if not sharing.revoke(grant_id, actor):
                return "（没有找到可撤销的本人授权）"
            return f"已撤销分享授权：{grant_id}"
        return usage

    async def _observe(_c: Any, event: Any, args: str) -> str:
        """群被动观察开关：/observe off | on（0.7.3 先按观察白名单近似管理员）。"""
        if getattr(event, "chat_type", "") != "group" or not event.group_id:
            return "（观察开关只能在群里用）"
        observer = getattr(ctx.agent, "_observer", None)
        if observer is None:
            return "（本群还没有开启被动观察；请先在配置里打开 observe_enabled）"
        action = (args or "").strip().lower()
        if action not in ("on", "off"):
            return "用法：/observe off 或 /observe on"
        owner = ctx.agent._owner_of(event)
        if not ctx.agent.set_group_observe(
            event.group_id,
            owner,
            action == "on",
            platform=event.platform,
            platform_type=event.platform_type,
        ):
            return "（只有观察白名单里的管理员能开关观察）"
        return "（本群被动观察已关闭）" if action == "off" else "（本群被动观察已开启）"

    def _schedule_control(action: str) -> bool:
        """延迟触发运行控制（重启 / 关闭）：先返回回复，等投递完再走停机清理。"""
        runtime = ctx.runtime
        if runtime is None:
            return False
        loop = asyncio.get_running_loop()
        method = runtime.request_restart if action == "restart" else runtime.request_shutdown
        loop.call_later(_CONTROL_DELAY_SECONDS, method)
        return True

    async def _restart(_c: Any, _event: Any, _args: str) -> str:
        if not _schedule_control("restart"):
            return "（当前不是服务模式，无法重启；请在启动器里重启服务）"
        return "正在重启忆梦，稍等几秒就回来…"

    async def _shutdown(_c: Any, _event: Any, _args: str) -> str:
        if not _schedule_control("shutdown"):
            return "（当前不是服务模式，无法关闭；请在启动器里停止服务）"
        return "正在关闭忆梦…（需要时在启动器里重新启动服务）"

    async def _relations(_c: Any, _event: Any, args: str) -> str:
        engine = getattr(ctx.agent, "relation_engine", None)
        profiles = getattr(ctx.agent, "profiles", None)
        if engine is None or profiles is None:
            return "（关系系统未启用，或没有用户画像存储）"
        limit = _MAX_RELATION_ROWS
        parts = args.split()
        if parts and parts[0].isdigit():
            limit = max(1, min(int(parts[0]), 100))
        user_ids = profiles.all_user_ids(limit)
        if not user_ids:
            return "还没有任何好感度记录。"
        lines = [f"全服好感度（共 {len(user_ids)} 位用户，按综合分排序）："]
        rows = []
        for user_id in user_ids:
            state = engine.get(user_id)
            rows.append((state.score, user_id, state))
        rows.sort(key=lambda item: item[0], reverse=True)
        for rank, (_score, user_id, state) in enumerate(rows, 1):
            label = engine.tier_spec(user_id).label
            name = ""
            try:
                name = str(profiles.get(user_id).get("nickname") or "")
            except Exception:  # noqa: BLE001 — 昵称只是锦上添花
                name = ""
            who = f"{name}（{user_id}）" if name else user_id
            lines.append(
                f"{rank}. {who} 综合 {state.score:.1f}｜好感 {state.affinity:.1f}｜信任 {state.trust:.1f}｜{label}"
            )
        return "\n".join(lines)

    async def _new(_c: Any, event: Any, _args: str) -> str:
        """开启新对话：清空当前会话的短期上下文（任何用户可用，长期记忆保留）。"""
        ctx.agent.reset_conversation(ctx.agent._key_for(event))
        return "（好，开个新话题吧；上一段对话的短期上下文已清空）"

    async def _model(_c: Any, _event: Any, args: str) -> str:
        """查看或切换当前模型服务 / 模型：/model、/model <服务id>、/model <服务id> <模型>。"""
        import dataclasses

        config = ctx.config
        providers = list(config.llm.providers)
        active = config.llm.active_provider()
        parts = args.split()
        if not parts:
            if not providers:
                return f"当前使用旧配置：{active.model or '（未选）'}（{active.type}）\n添加模型服务后可用 /model 切换"
            lines = [f"当前模型服务：{active.id}（{active.model or '未选模型'}）", "可选服务："]
            for item in providers:
                mark = " ← 当前" if item.id == active.id else ""
                models = "、".join(item.models[:8]) if item.models else item.model or "未选"
                lines.append(f"  {item.id}（{item.name or item.id}）：{models}{mark}")
            lines.append("切换：/model <服务id> [模型名]")
            return "\n".join(lines)
        if not providers:
            return "（当前使用旧配置，暂不支持 /model 切换；请在面板「模型服务」里添加服务）"
        target = parts[0]
        provider = next((item for item in providers if item.id == target), None)
        model = parts[1] if len(parts) > 1 else ""
        if provider is None:
            # 只给模型名：改当前服务的模型
            current = active
            if not model and current.type == "openai_compat":
                provider, model = current, target
            else:
                return f"没有叫 {target} 的模型服务；可用 /model 查看列表"
        updated = dataclasses.replace(provider, model=model or provider.model)
        patch = {
            "llm": {
                "providers": [
                    dataclasses.asdict(updated if item.id == updated.id else item)
                    for item in providers
                ],
                "active": updated.id,
            }
        }
        try:
            result = config.apply_runtime_patch(patch)
        except (ValueError, TypeError) as exc:
            return f"（切换失败：{exc}）"
        saved = _save(result)
        note = "" if saved else "（配置文件落盘失败，重启后失效）"
        return f"已切换到模型服务 {updated.id}（{updated.model or '未选模型'}）{note}"

    command(
        "new",
        _new,
        description="开启新对话：清空当前会话的短期上下文",
        usage="/new",
        aliases=("新对话",),
    )
    command(
        "restart",
        _restart,
        description="重启忆梦服务（稍后自动回来）",
        usage="/restart",
        admin_only=True,
    )
    command(
        "shutdown",
        _shutdown,
        description="关闭忆梦服务（需要手动重新启动）",
        usage="/shutdown",
        admin_only=True,
    )
    command(
        "relations",
        _relations,
        description="查看全服好感度排行",
        usage="/relations [数量]",
        aliases=("好感", "好感度"),
        admin_only=True,
    )
    command(
        "model",
        _model,
        description="查看或切换模型服务 / 模型",
        usage="/model [服务id] [模型名]",
        aliases=("模型",),
        admin_only=True,
    )

    command(
        "help",
        _help,
        description="列出全部指令与用法",
        usage="/help",
        aliases=("h", "帮助"),
    )
    command(
        "status",
        _status,
        description="查看运行状态与自己的用户 id",
        usage="/status",
        aliases=("状态",),
    )
    command(
        "admin",
        _admin,
        description="管理管理员名单（用户 id）",
        usage="/admin list | add <用户id> | remove <用户id>",
        aliases=("管理员",),
        admin_only=True,
    )
    command(
        "reload",
        _reload,
        description="重载全部插件，或重载指定插件",
        usage="/reload [插件名]",
        admin_only=True,
    )
    command(
        "preset",
        _preset,
        description="查看或切换预设（激进 / 均衡 / 经济）",
        usage="/preset [aggressive | balanced | economy]",
        admin_only=True,
    )
    command(
        "reset",
        _reset,
        description="清空当前会话的短期上下文",
        usage="/reset",
        admin_only=True,
    )
    command(
        "observe",
        _observe,
        description="开启或关闭本群被动观察（观察不发言、不调模型）",
        usage="/observe off | on",
        aliases=("观察",),
    )
    command(
        "share",
        _share,
        description="管理本人的记忆分享授权（仅私聊）",
        usage=(
            "/share list | grant <记忆id> <接收人principal_id> "
            "<reply|proactive> <有效期小时> | confirm <确认码> | revoke <授权id>"
        ),
        aliases=("分享",),
    )
    return None
