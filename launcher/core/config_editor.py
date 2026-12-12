"""GUI 配置视图读写：只暴露 10 个字段，其余配置深合并保留。"""

from __future__ import annotations

import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from edream.config import AppConfig, dump_config_toml


@dataclass
class ConfigView:
    """启动器配置表单对应的最小视图（字段与 Spec §2.2 逐字一致）。"""

    provider: str
    base_url: str
    api_key: str
    model: str
    persona_name: str
    webui_host: str
    webui_port: int
    webui_token: str
    qq_official_enabled: bool
    qq_onebot_enabled: bool


def load_config(path: Path) -> ConfigView:
    """用 AppConfig.load 读盘；缺失字段由 dataclass 默认值补齐。"""
    cfg = AppConfig.load(path)
    return ConfigView(
        provider=cfg.llm.provider,
        base_url=cfg.llm.base_url,
        api_key=cfg.llm.api_key,
        model=cfg.llm.model,
        persona_name=cfg.persona.name,
        webui_host=cfg.webui.host,
        webui_port=cfg.webui.port,
        webui_token=cfg.webui.token,
        qq_official_enabled=cfg.adapters.qq_official.enabled,
        qq_onebot_enabled=cfg.adapters.qq_onebot.enabled,
    )


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """递归合并；嵌套表逐层合并，标量以 override 为准。"""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def save_config(path: Path, view: ConfigView) -> None:
    """序列化配置：全量默认打底 → 叠加磁盘现有内容（含未知字段）→ 覆盖展示字段。

    webui.enabled 由启动器托管恒为 true：管理面板是启动器的核心功能，关掉它
    只会让「打开管理面板」永远连不上（服务照跑、端口不监听）。
    """
    data: dict[str, Any] = asdict(AppConfig())
    if path.is_file():
        with open(path, "rb") as fh:
            data = _deep_merge(data, tomllib.load(fh))
    data = _deep_merge(
        data,
        {
            "llm": {
                "provider": view.provider,
                "base_url": view.base_url,
                "api_key": view.api_key,
                "model": view.model,
            },
            "persona": {"name": view.persona_name},
            "webui": {
                "enabled": True,
                "host": view.webui_host,
                "port": view.webui_port,
                "token": view.webui_token,
            },
            "adapters": {
                "qq_official": {"enabled": view.qq_official_enabled},
                "qq_onebot": {"enabled": view.qq_onebot_enabled},
            },
        },
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_config_toml(data), encoding="utf-8")


def ensure_webui_enabled(path: Path) -> bool:
    """启动器托管配置：确保 webui.enabled 为 true，返回是否发生写盘。

    配置缺失时按全量默认自举生成；已存在时只翻这一个开关，其余字段（含未知
    字段）原样保留。已为 true 时不写盘，避免无谓改动用户文件。
    """
    data: dict[str, Any] = asdict(AppConfig())
    if path.is_file():
        with open(path, "rb") as fh:
            data = _deep_merge(data, tomllib.load(fh))

    webui = data.get("webui")
    if not isinstance(webui, dict):
        webui = {}
        data["webui"] = webui
    if webui.get("enabled") is True:
        return False

    webui["enabled"] = True
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_config_toml(data), encoding="utf-8")
    return True


def webui_url(view: ConfigView) -> str:
    """管理面板地址；监听 0.0.0.0 时用回环地址供浏览器访问。"""
    host = "127.0.0.1" if view.webui_host == "0.0.0.0" else view.webui_host
    return f"http://{host}:{view.webui_port}/webui/"
