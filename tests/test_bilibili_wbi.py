"""B 站 WBI 签名与 Cookie（M4）：官方向量硬断言、签名确定性、注入与降级，全部 mock httpx。

测试向量全部来自 bilibili-API-collect 官方文档（docs/misc/sign/wbi.md）：
- img_key=7cd084941338484aae1ad9425b84077c, sub_key=4932caff0ff746eab6f01bf08b70ac45
  -> mixin_key=ea1db124af3c7062474693fa704f4ff8
- {foo:114, bar:514, zab:1919810}, wts=1702204169 -> w_rid=8f6f2b5b3d485fe1886cec6a0be8c5d4
期望值硬编码于本文件，不从实现导入任何被测常量（防镜像测试）。
"""

import ast
import hashlib
from pathlib import Path
from urllib.parse import urlencode

import httpx
import pytest

from edream.plugins.feed_video import BilibiliAPIError, BilibiliClient
from edream.plugins.feed_video.bilibili import get_mixin_key, sign_wbi_params

# 官方文档示例向量（硬编码）
IMG_KEY = "7cd084941338484aae1ad9425b84077c"
SUB_KEY = "4932caff0ff746eab6f01bf08b70ac45"
MIXIN_KEY_OFFICIAL = "ea1db124af3c7062474693fa704f4ff8"
DOC_PARAMS = {"foo": "114", "bar": "514", "zab": 1919810}
DOC_WTS = 1702204169
DOC_W_RID = "8f6f2b5b3d485fe1886cec6a0be8c5d4"

_POPULAR_BODY = {
    "code": 0,
    "data": {"list": [{"bvid": "BV1x", "title": "测试视频", "owner": {"name": "UP"}, "desc": ""}]},
}

_BILIBILI_SRC = Path(__file__).resolve().parents[1] / "edream" / "plugins" / "feed_video" / "bilibili.py"


def _read_enc_tab_literal() -> list[int]:
    """从源码 AST 提取 MIXIN_KEY_ENC_TAB 字面量（不导入实现常量，防镜像断言失效）。"""
    tree = ast.parse(_BILIBILI_SRC.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        for target in targets:
            if isinstance(target, ast.Name) and target.id == "MIXIN_KEY_ENC_TAB":
                return list(ast.literal_eval(node.value))
    raise AssertionError("源码中找不到 MIXIN_KEY_ENC_TAB 定义")


def _nav_handler(img_key: str = IMG_KEY, sub_key: str = SUB_KEY):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return httpx.Response(
                200,
                json={"code": 0, "data": {"wbi_img": {"img_key": img_key, "sub_key": sub_key}}},
            )
        return httpx.Response(200, json=dict(_POPULAR_BODY))

    return handler


# ---------- 官方向量硬断言（变异杀手） ----------


def test_mixin_key_matches_official_doc_vector():
    assert get_mixin_key(IMG_KEY, SUB_KEY) == MIXIN_KEY_OFFICIAL


def test_enc_tab_hard_assertions():
    tab = _read_enc_tab_literal()
    assert len(tab) == 64  # 官方表长 64
    assert tab[0] == 46 and tab[-1] == 52  # 官方首尾项
    assert sorted(tab) == list(range(64))  # 0..63 的完整置换：无越界、无重复


def test_sign_wbi_params_official_doc_vector():
    signed = sign_wbi_params(DOC_PARAMS, MIXIN_KEY_OFFICIAL, DOC_WTS)
    assert signed["wts"] == str(DOC_WTS)
    assert signed["w_rid"] == DOC_W_RID  # 官方文档发布的 w_rid 原样命中
    # 官方文档示例的最终 query 形态（原始参数在前，w_rid/wts 追加在后）
    raw_query = urlencode(DOC_PARAMS)
    assert raw_query == "foo=114&bar=514&zab=1919810"


# ---------- 签名行为（期望值用官方语义独立推导并硬编码） ----------


def test_sign_wbi_params_deterministic_and_filters_special_chars():
    a = sign_wbi_params({"keyword": "天文! (笔记)*"}, MIXIN_KEY_OFFICIAL, wts=1)
    b = sign_wbi_params({"keyword": "天文! (笔记)*"}, MIXIN_KEY_OFFICIAL, wts=1)
    assert a == b  # 确定性：同输入同输出
    assert a["keyword"] == "天文 笔记"  # 官方规定剔除 !'()*（空格保留）


def test_query_encoding_follows_doc_semantics():
    """文档示例 2：空格编为 %20、中文十六进制大写。期望 query 取自官方文档并硬编码。"""
    mixin = MIXIN_KEY_OFFICIAL
    params = {"foo": "one one four", "bar": "五一四", "baz": 1919810}
    signed = sign_wbi_params(params, mixin, DOC_WTS)
    doc_query = "bar=%E4%BA%94%E4%B8%80%E5%9B%9B&baz=1919810&foo=one%20one%20four&wts=1702204169"
    assert signed["w_rid"] == hashlib.md5((doc_query + mixin).encode("utf-8")).hexdigest()
    # 入参不被修改
    assert "wts" not in params


# ---------- 客户端注入与缓存 ----------


async def test_client_injects_wts_and_w_rid_into_query():
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/popular":
            seen["wts"] = request.url.params["wts"]
            seen["w_rid"] = request.url.params["w_rid"]
        return _nav_handler()(request)

    client = BilibiliClient(transport=httpx.MockTransport(handler))
    videos = await client.popular()
    assert videos[0].bvid == "BV1x"
    assert seen["wts"] and len(seen["w_rid"]) == 32
    await client.aclose()


async def test_wbi_keys_cached_across_requests():
    nav_hits = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            nav_hits["count"] += 1
        return _nav_handler()(request)

    client = BilibiliClient(transport=httpx.MockTransport(handler))
    await client.popular()
    await client.popular()
    await client.search("天文")
    assert nav_hits["count"] == 1  # 密钥缓存，nav 只打一次
    await client.aclose()


async def test_cookie_header_injected_when_configured():
    captured: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/popular":
            captured["cookie"] = request.headers.get("cookie")
        return _nav_handler()(request)

    client = BilibiliClient(
        transport=httpx.MockTransport(handler), cookie="SESSDATA=abc123; buvid=xyz"
    )
    await client.popular()
    assert "SESSDATA=abc123" in (captured["cookie"] or "")
    await client.aclose()

    # 游客模式：无 Cookie 头
    client = BilibiliClient(transport=httpx.MockTransport(handler))
    await client.popular()
    assert captured["cookie"] is None
    await client.aclose()


async def test_set_cookie_updates_runtime_headers():
    captured: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/popular":
            captured["cookie"] = request.headers.get("cookie")
        return _nav_handler()(request)

    client = BilibiliClient(transport=httpx.MockTransport(handler))
    await client.popular()
    assert captured["cookie"] is None
    client.set_cookie("SESSDATA=new")
    await client.popular()
    assert "SESSDATA=new" in (captured["cookie"] or "")
    await client.aclose()


async def test_real_browser_user_agent():
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["ua"] = request.headers.get("user-agent", "")
        return _nav_handler()(request)

    client = BilibiliClient(transport=httpx.MockTransport(handler))
    await client.popular()
    assert "Mozilla/5.0" in captured["ua"] and "Chrome" in captured["ua"]
    await client.aclose()


# ---------- 降级语义 ----------


async def test_nav_failure_degrades_to_unsigned_request():
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/x/web-interface/nav":
            raise httpx.ConnectError("network unreachable")
        return httpx.Response(200, json=dict(_POPULAR_BODY))

    client = BilibiliClient(transport=httpx.MockTransport(handler))
    videos = await client.popular()  # nav 失败不致命：不带签名继续请求
    assert videos[0].bvid == "BV1x"
    assert paths[0] == "/x/web-interface/nav"
    await client.aclose()


async def test_nav_missing_wbi_img_degrades():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=dict(_POPULAR_BODY))  # 无 wbi_img 结构

    client = BilibiliClient(transport=httpx.MockTransport(handler))
    assert await client.popular() != []
    await client.aclose()


async def test_risk_control_352_raises_api_error():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return _nav_handler()(request)
        return httpx.Response(200, json={"code": -352, "message": "风控拦截"})

    client = BilibiliClient(transport=httpx.MockTransport(handler))
    with pytest.raises(BilibiliAPIError):
        await client.popular()
    await client.aclose()


async def test_risk_control_352_degrades_to_empty_in_plugin(tmp_path):
    """风控拦截下插件层返回空列表，不崩（对齐 QA 实测的 -352 场景）。"""
    from edream.config import AppConfig, FeedConfig, MemoryConfig
    from edream.core import AgentCore
    from edream.llm import MockProvider
    from edream.memory import UserProfileStore
    from edream.plugins.feed_video import FeedDedupStore, FeedVideoPlugin

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/web-interface/nav":
            return _nav_handler()(request)
        return httpx.Response(200, json={"code": -352, "message": "风控拦截"})

    agent = AgentCore(
        config=AppConfig(memory=MemoryConfig(enabled=False, db_path=str(tmp_path / "s.db"))),
        llm=MockProvider(),
    )

    async def noop(event, text: str) -> None:
        return None

    agent.register_reply_handler("console", noop)
    profiles = UserProfileStore(tmp_path / "s.db")
    profiles.update("u1", {"preferences": ["天文"]})
    plugin = FeedVideoPlugin(
        config=FeedConfig(keywords=["天文"]),
        profiles=profiles,
        dedup=FeedDedupStore(tmp_path / "s.db"),
        client=BilibiliClient(transport=httpx.MockTransport(handler)),
        agent=agent,
    )
    pushed = await plugin.feed("u1", force=True)
    assert pushed == []  # 降级为空列表
    await plugin.aclose()
