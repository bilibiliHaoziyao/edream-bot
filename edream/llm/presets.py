"""内置的模型服务预设：选一个就只需要填 API Key（接口地址自动填好）。

base_url 与「能否拉取模型列表」按 2026-12 各家官方文档核对；``models_api=False``
表示该服务没有公开 ``GET /models``，模型名需要手动填。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ProviderPreset:
    key: str
    label: str
    type: str = "openai_compat"
    base_url: str = ""
    key_url: str = ""
    models_api: bool = True
    local: bool = False  # 本地推理：不需要密钥
    note: str = ""
    headers: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "type": self.type,
            "base_url": self.base_url,
            "key_url": self.key_url,
            "models_api": self.models_api,
            "local": self.local,
            "note": self.note,
            "headers": dict(self.headers),
        }


PROVIDER_PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset("openai", "OpenAI", base_url="https://api.openai.com/v1", key_url="https://platform.openai.com/api-keys"),
    ProviderPreset("deepseek", "DeepSeek", base_url="https://api.deepseek.com", key_url="https://platform.deepseek.com/api_keys"),
    ProviderPreset("siliconflow", "硅基流动", base_url="https://api.siliconflow.cn/v1", key_url="https://cloud.siliconflow.cn/account/ak", note="模型 ID 带命名空间，例如 Qwen/Qwen3-8B"),
    ProviderPreset("zhipu", "智谱 BigModel", base_url="https://open.bigmodel.cn/api/paas/v4", key_url="https://bigmodel.cn/usercenter/proj-mgmt/apikeys", models_api=False, note="没有公开的模型列表接口，模型名手动填，例如 glm-4-flash"),
    ProviderPreset("moonshot", "Kimi（月之暗面）", base_url="https://api.moonshot.cn/v1", key_url="https://platform.kimi.com/console/api-keys", note="temperature 等参数固定，已自动兼容"),
    ProviderPreset("dashscope", "阿里云百炼", base_url="https://dashscope.aliyuncs.com/compatible-mode/v1", key_url="https://help.aliyun.com/zh/model-studio/get-api-key"),
    ProviderPreset("ark", "火山方舟（豆包）", base_url="https://ark.cn-beijing.volces.com/api/v3", key_url="https://ark.volcengine.com/region:cn-beijing/apiKey", note="模型填 Model ID，例如 doubao-seed-2-1-pro-260915"),
    ProviderPreset("stepfun", "阶跃星辰", base_url="https://api.stepfun.com/v1", key_url="https://platform.stepfun.com/"),
    ProviderPreset("hunyuan", "腾讯混元 TokenHub", base_url="https://tokenhub.tencentmaas.com/v1", key_url="https://console.cloud.tencent.com/tokenhub/apikey"),
    ProviderPreset("qianfan", "百度千帆", base_url="https://qianfan.baidubce.com/v2", key_url="https://console.bce.baidu.com/qianfan/ais/console/apiKey", models_api=False, note="模型列表接口未在文档列出，模型名手动填"),
    ProviderPreset("xfyun", "讯飞星辰 MaaS", base_url="https://maas-api.cn-huabei-1.xf-yun.com/v2", key_url="https://maas.xfyun.cn/apikey", models_api=False, note="模型 ID 从模型广场复制"),
    ProviderPreset("anthropic", "Anthropic Claude", base_url="https://api.anthropic.com/v1/", key_url="https://platform.claude.com/settings/keys", headers={"anthropic-version": "2023-06-01"}),
    ProviderPreset("gemini", "Google Gemini", base_url="https://generativelanguage.googleapis.com/v1beta/openai/", key_url="https://aistudio.google.com/apikey"),
    ProviderPreset("ollama", "Ollama（本地）", base_url="http://127.0.0.1:11434/v1", local=True, note="密钥留空即可；默认上下文只有 4096"),
    ProviderPreset("lmstudio", "LM Studio（本地）", base_url="http://127.0.0.1:1234/v1", local=True),
    ProviderPreset("llamacpp", "llama.cpp（本地）", base_url="http://127.0.0.1:9931/v1", local=True, note="模型列表只返回当前加载的那个"),
    ProviderPreset("vllm", "vLLM（本地）", base_url="http://127.0.0.1:8000/v1", local=True),
    ProviderPreset("custom", "自定义 OpenAI 兼容", note="任何提供 /chat/completions 的服务"),
    ProviderPreset("mock", "离线 Mock", type="mock", note="不联网，按固定规则回话，用于演示与自检"),
)


def preset_by_key(key: str) -> ProviderPreset | None:
    for preset in PROVIDER_PRESETS:
        if preset.key == key:
            return preset
    return None
