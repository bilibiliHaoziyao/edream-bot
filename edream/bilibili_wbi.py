"""B 站 WBI 签名公共部件：web 接口的通用风控签名，视频投喂与私信接入共用。

密钥经 nav 接口获取后由调用方缓存；签名算法见 bilibili-API-collect docs/misc/sign/wbi.md。
"""

from __future__ import annotations

import hashlib
from typing import Any
from urllib.parse import quote, urlencode

# 真实浏览器 UA（非浏览器 UA 会被风控拦截）；末尾保留项目标识便于站点侧归属
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 EDreamCompanion/0.1"
)
# WBI 签名要求从参数值中剔除的字符（bilibili-API-collect 文档规定）
_WBI_FILTER_CHARS = "!'()*"

# B 站官方公开的 WBI 混淆置换表（长 64）
MIXIN_KEY_ENC_TAB: tuple[int, ...] = (
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
)


def wbi_keys_from_nav(wbi_img: Any) -> tuple[str, str]:
    """nav 接口的 ``wbi_img`` → ``(img_key, sub_key)``。

    线上只返回 ``img_url`` / ``sub_url``，密钥就是 URL 里的文件名（去掉扩展名）；
    旧文档里的 ``img_key`` / ``sub_key`` 字段作兜底。取不到时返回空串，由调用方降级。
    """
    if not isinstance(wbi_img, dict):
        return "", ""

    def pick(key_field: str, url_field: str) -> str:
        direct = str(wbi_img.get(key_field) or "").strip()
        if direct:
            return direct
        url = str(wbi_img.get(url_field) or "").strip()
        if not url:
            return ""
        name = url.split("?", 1)[0].rsplit("/", 1)[-1]
        return name.rsplit(".", 1)[0] if "." in name else name

    return pick("img_key", "img_url"), pick("sub_key", "sub_url")


def get_mixin_key(img_key: str, sub_key: str) -> str:
    """按官方混淆表置换 img_key+sub_key，取前 32 字符得到签名密钥。"""
    raw = img_key + sub_key
    mixed = "".join(raw[i] for i in MIXIN_KEY_ENC_TAB if i < len(raw))
    return mixed[:32]


def sign_wbi_params(params: dict[str, Any], mixin_key: str, wts: int) -> dict[str, str]:
    """对 query 参数做 WBI 签名：过滤特殊字符 -> 按键排序 -> md5(query + mixin_key)。

    返回包含原始参数与 wts / w_rid 的新 dict；不修改入参。
    """
    filtered = {
        key: "".join(char for char in str(value) if char not in _WBI_FILTER_CHARS)
        for key, value in params.items()
    }
    filtered["wts"] = str(wts)
    # quote_via=quote：空格编码为 %20、十六进制大写（官方要求 encodeURIComponent 语义，
    # 默认 quote_plus 会把空格编成 +，与风控校验的规范化串不一致）
    query = urlencode(dict(sorted(filtered.items())), quote_via=quote)
    w_rid = hashlib.md5((query + mixin_key).encode("utf-8")).hexdigest()
    signed = dict(filtered)
    signed["w_rid"] = w_rid
    return signed
