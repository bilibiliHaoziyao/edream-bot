"""语音播报（TTS）：把文本合成为音频字节。

支持两种接口风格（按 tts.api_style 或接口地址自动识别）：
- ``mimo_chat``    ：小米 MiMo 的 ``/chat/completions`` 音频模式（返回 base64 音频）
- ``openai_speech``：OpenAI 兼容 ``POST /audio/speech``（直接返回音频字节）
"""

from __future__ import annotations

import base64
import logging
import random

import httpx

from edream.config import TtsConfig

logger = logging.getLogger("edream.tts")

_MIME = {"wav": "audio/wav", "mp3": "audio/mpeg", "opus": "audio/opus"}
_MAX_AUDIO_BYTES = 16 * 1024 * 1024


class TtsError(RuntimeError):
    """语音合成失败（不回显密钥与请求体）。"""


def resolve_api_style(config: TtsConfig) -> str:
    if config.api_style != "auto":
        return config.api_style
    base = (config.base_url or "").lower()
    if "xiaomimimo" in base or "mimo" in base:
        return "mimo_chat"
    return "openai_speech"


def should_synthesize(config: TtsConfig, rng: random.Random | None = None) -> bool:
    """按模式决定这次回复要不要合成语音。"""
    if config.mode == "off":
        return False
    if config.mode == "always":
        return True
    if config.mode == "probability":
        roll = (rng or random).random()
        return roll < max(0.0, min(1.0, config.probability))
    return False


def clean_speak_text(text: str, max_chars: int) -> str:
    """去掉代码块与多余空白，按上限截断（语音读代码没有意义）。"""
    body = str(text or "")
    if "```" in body:
        parts = body.split("```")
        body = "".join(parts[::2])
    body = " ".join(body.split())
    if len(body) > max_chars:
        body = body[:max_chars] + "…"
    return body


class TtsClient:
    """按配置合成语音；失败只抛 TtsError，由调用方决定是否降级为纯文本。"""

    def __init__(
        self,
        config: TtsConfig,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        headers = {"Authorization": f"Bearer {config.api_key}"} if config.api_key else {}
        self._client = client or httpx.AsyncClient(
            base_url=config.base_url.rstrip("/"),
            headers=headers,
            timeout=config.timeout,
            trust_env=True,
        )

    async def synthesize(self, text: str) -> tuple[bytes, str]:
        """返回（音频字节, 格式）；文本为空时抛 TtsError。"""
        config = self._config
        spoken = clean_speak_text(text, config.max_chars)
        if not spoken:
            raise TtsError("没有可朗读的文本")
        style = resolve_api_style(config)
        try:
            if style == "mimo_chat":
                return await self._mimo_chat(spoken)
            return await self._openai_speech(spoken)
        except TtsError:
            raise
        except Exception as exc:  # noqa: BLE001 — 只回类型，不把响应体带出
            raise TtsError(f"语音合成失败（{type(exc).__name__}）") from exc

    async def _mimo_chat(self, spoken: str) -> tuple[bytes, str]:
        config = self._config
        messages = []
        if config.style_prompt.strip():
            messages.append({"role": "user", "content": config.style_prompt.strip()})
        messages.append({"role": "assistant", "content": spoken})
        payload = {
            "model": config.model,
            "messages": messages,
            "audio": {"format": config.format if config.format != "opus" else "mp3", "voice": config.voice},
        }
        resp = await self._client.post("/chat/completions", json=payload)
        if resp.status_code >= 400:
            raise TtsError(f"语音合成失败：HTTP {resp.status_code}")
        data = resp.json()
        try:
            audio = data["choices"][0]["message"]["audio"]["data"]
            raw = base64.b64decode(audio, validate=True)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise TtsError("语音合成响应缺少音频数据") from exc
        if not raw or len(raw) > _MAX_AUDIO_BYTES:
            raise TtsError("语音合成返回的音频为空或过大")
        fmt = config.format if config.format != "opus" else "mp3"
        return raw, fmt

    async def _openai_speech(self, spoken: str) -> tuple[bytes, str]:
        config = self._config
        payload = {"model": config.model, "input": spoken, "voice": config.voice}
        if config.format != "opus":
            payload["response_format"] = config.format
        resp = await self._client.post("/audio/speech", json=payload)
        if resp.status_code >= 400:
            raise TtsError(f"语音合成失败：HTTP {resp.status_code}")
        raw = resp.content
        if not raw or len(raw) > _MAX_AUDIO_BYTES:
            raise TtsError("语音合成返回的音频为空或过大")
        return raw, config.format

    async def close(self) -> None:
        await self._client.aclose()


def mime_for(fmt: str) -> str:
    return _MIME.get(fmt, "audio/wav")
