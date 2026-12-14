"""插件清单：目录包 plugin.toml 与单文件 .py 两种形态的解析与校验。

目录包：
    my_plugin/
        plugin.toml      # 必填，含 name
        __init__.py      # 入口，暴露 setup(ctx)

单文件：
    my_plugin.py         # 顶层 PLUGIN_META = {...}（可选，缺省按文件名与 docstring 推导）
"""

from __future__ import annotations

import ast
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PLUGIN_API_VERSION = 1
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
# AstrBot 插件名要求是合法的 Python 标识符（它被当作模块名用），允许大写与下划线开头
_ASTRBOT_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_ENTRY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$")
ASTRBOT_METADATA_FILENAMES = ("metadata.yaml", "metadata.yml")
# 版本号会被拼进备份目录路径，必须是「不可能变成路径」的白名单字符
_VERSION_RE = re.compile(r"^[0-9A-Za-z.+-]{1,64}$")

# 权限声明是「告知」而非强制沙箱：插件与主服务同进程执行，装了什么就拥有什么。
KNOWN_PERMISSIONS = (
    "commands",  # 注册 /指令
    "tools",  # 注册 AI 可调用工具
    "hooks",  # 监听消息/回复/启停事件
    "schedule",  # 定时任务
    "network",  # 访问网络
    "storage",  # 读写插件私有目录
    "messages",  # 主动向用户发消息
    "adapters",  # 注册平台接入适配器（0.4.6）
)


class PluginError(Exception):
    """插件加载/校验/安装失败。"""


def is_valid_plugin_name(name: str, kind: str = "native") -> bool:
    """按插件形态校验名字（原生只收小写，AstrBot 收合法标识符）。"""
    pattern = _ASTRBOT_NAME_RE if kind == "astrbot" else _NAME_RE
    return bool(pattern.match(name))


@dataclass(frozen=True)
class PluginManifest:
    name: str
    version: str = "0.0.0"
    description: str = ""
    author: str = ""
    api_version: int = PLUGIN_API_VERSION
    entry: str = "__init__"
    permissions: tuple[str, ...] = ()
    update_url: str = ""
    source: Path | None = None
    builtin: bool = False
    kind: str = "native"  # native（忆梦原生）/ astrbot（AstrBot 生态，经转译层加载）

    @property
    def is_single_file(self) -> bool:
        return self.source is not None and self.source.is_file()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "author": self.author,
            "api_version": self.api_version,
            "permissions": list(self.permissions),
            "update_url": self.update_url,
            "builtin": self.builtin,
            "kind": self.kind,
        }


def parse_astrbot_manifest(meta: dict[str, Any], *, source: Path) -> PluginManifest:
    """用 metadata.yaml 的内容构造清单（AstrBot 插件没有 api_version / 权限声明）。"""
    name = str(meta.get("name") or "").strip()
    if not _ASTRBOT_NAME_RE.match(name):
        raise PluginError(
            f"AstrBot 插件名 {name!r} 不合法：metadata.yaml 的 name 必须是合法的 Python 标识符"
        )
    version = str(meta.get("version") or "0.0.0").strip()
    if not _VERSION_RE.match(version) or ".." in version:
        version = "0.0.0"
    repo = str(meta.get("repo") or "").strip()
    update_url = repo if repo.lower().startswith(("http://", "https://")) else ""
    return PluginManifest(
        name=name,
        version=version,
        description=str(meta.get("desc") or meta.get("description") or ""),
        author=str(meta.get("author") or ""),
        entry="main",
        # AstrBot 插件没有权限声明：按「全能力」告知用户
        permissions=KNOWN_PERMISSIONS,
        update_url=update_url,
        source=source,
        kind="astrbot",
    )


def parse_manifest(
    data: dict[str, Any], *, source: Path, builtin: bool = False
) -> PluginManifest:
    """校验并构造清单；任何不合法字段都抛 PluginError。"""
    name = str(data.get("name") or "").strip()
    if not _NAME_RE.match(name):
        raise PluginError(
            f"插件名 {name!r} 不合法：只允许小写字母、数字、下划线、连字符，且以字母或数字开头"
        )
    try:
        api_version = int(data.get("api_version", PLUGIN_API_VERSION))
    except (TypeError, ValueError) as exc:
        raise PluginError(f"api_version 必须是整数: {data.get('api_version')!r}") from exc
    if api_version != PLUGIN_API_VERSION:
        raise PluginError(
            f"插件 api_version={api_version} 不受支持（当前仅支持 {PLUGIN_API_VERSION}）"
        )

    raw_permissions = data.get("permissions") or []
    if not isinstance(raw_permissions, (list, tuple)):
        raise PluginError("permissions 必须是字符串数组")
    permissions = tuple(str(item) for item in raw_permissions)
    unknown = [item for item in permissions if item not in KNOWN_PERMISSIONS]
    if unknown:
        raise PluginError(
            f"未知权限 {unknown}；可用权限：{', '.join(KNOWN_PERMISSIONS)}"
        )

    entry = str(data.get("entry") or "__init__").strip()
    if not _ENTRY_RE.match(entry):
        raise PluginError(f"entry 不合法: {entry!r}（应为模块名，如 __init__ 或 tools.weather）")

    update_url = str(data.get("update_url") or "").strip()
    if update_url and not update_url.lower().startswith(("http://", "https://")):
        raise PluginError(f"update_url 只支持 http/https 链接: {update_url!r}")

    version = str(data.get("version") or "0.0.0").strip()
    if not _VERSION_RE.match(version) or ".." in version:
        raise PluginError(
            f"版本号 {version!r} 不合法：只允许字母、数字与 . + -，最长 64 位，且不能包含路径分隔符"
        )

    return PluginManifest(
        name=name,
        version=version,
        description=str(data.get("description") or ""),
        author=str(data.get("author") or ""),
        api_version=api_version,
        entry=entry,
        permissions=permissions,
        update_url=update_url,
        source=source,
        builtin=builtin,
    )


def _meta_from_py(path: Path) -> dict[str, Any]:
    """不导入模块，直接用 AST 读单文件插件的 PLUGIN_META / docstring。"""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        raise PluginError(f"{path.name} 语法错误: {exc}") from exc
    except OSError as exc:
        raise PluginError(f"{path.name} 读取失败: {exc}") from exc

    doc = ast.get_docstring(tree) or ""
    data: dict[str, Any] = {
        "name": path.stem,
        "description": doc.strip().splitlines()[0] if doc.strip() else "",
    }
    for node in tree.body:
        target = None
        value = None
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "PLUGIN_META" for t in node.targets
        ):
            target, value = "PLUGIN_META", node.value
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "PLUGIN_META"
        ):
            target, value = "PLUGIN_META", node.value
        if target is None or value is None:
            continue
        try:
            meta = ast.literal_eval(value)
        except (ValueError, SyntaxError) as exc:
            raise PluginError(f"{path.name} 的 PLUGIN_META 必须是字面量字典: {exc}") from exc
        if not isinstance(meta, dict):
            raise PluginError(f"{path.name} 的 PLUGIN_META 必须是字典")
        data.update(meta)
    return data


def load_manifest(path: Path) -> PluginManifest:
    """path 为目录（含 plugin.toml 或 metadata.yaml）或单文件 .py。"""
    path = Path(path)
    if path.is_dir():
        for filename in ASTRBOT_METADATA_FILENAMES:
            meta_path = path / filename
            if not meta_path.is_file():
                continue
            from edream.plugins.astrbot.loader import parse_metadata_yaml

            try:
                meta = parse_metadata_yaml(meta_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError) as exc:
                raise PluginError(f"{meta_path.name} 读取失败: {exc}") from exc
            return parse_astrbot_manifest(meta, source=path)
        toml_path = path / "plugin.toml"
        if not toml_path.is_file():
            raise PluginError(f"{path.name} 缺少 plugin.toml")
        try:
            with open(toml_path, "rb") as fh:
                data = tomllib.load(fh)
        except tomllib.TOMLDecodeError as exc:
            raise PluginError(f"{toml_path} 解析失败: {exc}") from exc
        return parse_manifest(data, source=path)
    if path.suffix == ".py":
        return parse_manifest(_meta_from_py(path), source=path)
    raise PluginError(f"不支持的插件形态: {path.name}（需要目录包或 .py 文件）")


def read_manifest_from_bytes(filename: str, data: bytes) -> PluginManifest:
    """从上传的字节读取清单（只用于安装前预览，不落盘到插件目录）。"""
    import io
    import zipfile

    name = Path(filename).name
    if name.endswith(".zip"):
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as exc:
            raise PluginError(f"{name} 不是合法的 zip: {exc}") from exc
        with zf:
            _guard_zip(zf, name)
            for filename in ASTRBOT_METADATA_FILENAMES:
                try:
                    root = _zip_plugin_root(zf, name, filename)
                except PluginError:
                    continue
                with zf.open(root + filename) as fh:
                    try:
                        text = fh.read().decode("utf-8")
                    except UnicodeDecodeError as exc:
                        raise PluginError(f"{name} 内 {filename} 不是 UTF-8") from exc
                from edream.plugins.astrbot.loader import parse_metadata_yaml

                return parse_astrbot_manifest(parse_metadata_yaml(text), source=Path(name))
            root = _zip_plugin_root(zf, name)
            with zf.open(root + "plugin.toml") as fh:
                try:
                    meta = tomllib.loads(fh.read().decode("utf-8"))
                except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
                    raise PluginError(f"{name} 内 plugin.toml 解析失败: {exc}") from exc
            return parse_manifest(meta, source=Path(name))
    if name.endswith(".py"):
        try:
            source = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise PluginError(f"{name} 不是 UTF-8 文本: {exc}") from exc
        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            raise PluginError(f"{name} 语法错误: {exc}") from exc
        doc = ast.get_docstring(tree) or ""
        meta: dict[str, Any] = {
            "name": Path(name).stem,
            "description": doc.strip().splitlines()[0] if doc.strip() else "",
        }
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "PLUGIN_META" for t in node.targets
            ):
                try:
                    value = ast.literal_eval(node.value)
                except (ValueError, SyntaxError) as exc:
                    raise PluginError(f"PLUGIN_META 必须是字面量字典: {exc}") from exc
                if not isinstance(value, dict):
                    raise PluginError("PLUGIN_META 必须是字典")
                meta.update(value)
        return parse_manifest(meta, source=Path(name))
    raise PluginError(f"不支持的插件文件 {name}（支持 .zip 目录包与 .py 单文件）")


# ---------- zip 安全与根目录定位（安装与预览共用） ----------

MAX_ZIP_ENTRIES = 2000
MAX_ZIP_TOTAL_BYTES = 64 * 1024 * 1024


def _guard_zip(zf, name: str) -> None:
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        raise PluginError(f"{name} 条目过多（{len(infos)} > {MAX_ZIP_ENTRIES}）")
    total = 0
    for info in infos:
        target = info.filename
        # 纵深防御：除 ../ 与绝对路径外，Windows 分隔符与盘符在 Linux 上也要显式拒绝
        if (
            target.startswith("/")
            or ".." in Path(target).parts
            or "\\" in target
            or (len(target) > 1 and target[1] == ":")
        ):
            raise PluginError(f"{name} 含非法路径 {target!r}（拒绝解压）")
        total += info.file_size
        if total > MAX_ZIP_TOTAL_BYTES:
            raise PluginError(f"{name} 解压后超过 {MAX_ZIP_TOTAL_BYTES // 1024 // 1024}MB")


def _zip_plugin_root(zf, name: str, marker: str = "plugin.toml") -> str:
    """定位清单文件（plugin.toml / metadata.yaml）所在目录（相对路径，末尾带 /）；找不到则报错。"""
    suffix = marker
    candidates = [
        info.filename[: -len(suffix)]
        for info in zf.infolist()
        if info.filename.endswith(suffix)
        and not info.is_dir()
        # 只认「正好叫 marker」或「某个目录下的 marker」，避免 xplugin.toml 这类怪名字
        and (len(info.filename) == len(suffix) or info.filename[-len(suffix) - 1] == "/")
    ]
    if not candidates:
        raise PluginError(f"{name} 内找不到 {marker}")
    return min(candidates, key=len)
