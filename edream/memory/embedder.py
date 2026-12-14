"""向量嵌入抽象：本地哈希嵌入（离线默认）与 OpenAI 兼容 /embeddings 可插拔。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from abc import ABC, abstractmethod

import httpx
import numpy as np

from edream.config import LLMConfig, MemoryConfig

# embeddings 响应体上限（单条文本的向量远小于此）
MAX_EMBEDDING_BYTES = 4 * 1024 * 1024


class Embedder(ABC):
    """所有嵌入器的统一接口：文本 -> L2 归一化向量。"""

    name: str = "base"
    dim: int = 0

    @abstractmethod
    async def embed(self, text: str) -> np.ndarray:
        raise NotImplementedError

    async def close(self) -> None:
        """释放底层资源，子类按需覆写。"""


class HashingEmbedder(Embedder):
    """确定性本地嵌入：字符 n-gram 哈希到固定维度并归一化。

    - 离线可用、跨进程确定性（同一文本永远得到同一向量），测试友好。
    - 语义能力弱于真实嵌入模型，MVP 阶段作为零依赖兜底。
    """

    name = "hashing"

    def __init__(self, dim: int = 256) -> None:
        if dim <= 0:
            raise ValueError("dim 必须大于 0")
        self.dim = dim

    def _index(self, token: str) -> int:
        digest = hashlib.md5(token.encode("utf-8")).digest()
        return int.from_bytes(digest[:8], "little") % self.dim

    def embed_sync(self, text: str) -> np.ndarray:
        vec = np.zeros(self.dim, dtype=np.float32)
        normalized = text.strip().lower()
        if not normalized:
            return vec
        # 字符 2/3-gram 覆盖中文无分词场景，空格分词覆盖英文单词
        grams = {normalized[i : i + 2] for i in range(len(normalized) - 1)}
        grams |= {normalized[i : i + 3] for i in range(len(normalized) - 2)}
        grams |= set(normalized.split())
        for token in grams:
            vec[self._index(token)] += 1.0
        norm = float(np.linalg.norm(vec))
        if norm > 0:
            vec /= norm
        return vec

    async def embed(self, text: str) -> np.ndarray:
        return self.embed_sync(text)


class OpenAIEmbedder(Embedder):
    """调用 OpenAI 兼容 /embeddings 端点，复用 httpx。

    连接参数每次调用都从「当前模型服务」读：面板切换服务后嵌入请求跟着走，
    不会继续打旧服务的地址、用旧密钥。
    """

    name = "openai"

    def __init__(self, llm_config: LLMConfig, memory_config: MemoryConfig) -> None:
        self._llm_config = llm_config
        self._model = memory_config.embedding_model
        self._client: httpx.AsyncClient | None = None
        self._client_key: tuple[str, str, float] | None = None

    def _get_client(self) -> httpx.AsyncClient:
        provider = self._llm_config.active_provider()
        key = (provider.base_url, provider.api_key, float(self._llm_config.timeout))
        if self._client is None or self._client_key != key:
            if self._client is not None:
                # 服务换了：旧连接交给事件循环去关，这里只换引用
                asyncio.get_running_loop().create_task(self._client.aclose())
            headers = {"Authorization": f"Bearer {provider.api_key}"} if provider.api_key else {}
            self._client = httpx.AsyncClient(
                base_url=provider.base_url.rstrip("/"),
                headers=headers,
                timeout=self._llm_config.timeout,
                trust_env=True,
            )
            self._client_key = key
        return self._client

    async def embed(self, text: str) -> np.ndarray:
        # 流式读取并限长：异常端点不能靠一个超大响应把内存打满
        async with self._get_client().stream(
            "POST", "/embeddings", json={"model": self._model, "input": text}
        ) as resp:
            resp.raise_for_status()
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.aiter_bytes():
                total += len(chunk)
                if total > MAX_EMBEDDING_BYTES:
                    raise RuntimeError(
                        f"embeddings 响应超过 {MAX_EMBEDDING_BYTES // 1024 // 1024}MB 上限，已中止"
                    )
                chunks.append(chunk)
        try:
            data = json.loads(b"".join(chunks).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("embeddings 响应不是合法 JSON") from exc
        vectors = data.get("data") or [] if isinstance(data, dict) else []
        if not vectors:
            raise RuntimeError("embeddings 响应缺少 data")
        vec = np.asarray(vectors[0]["embedding"], dtype=np.float32)
        norm = float(np.linalg.norm(vec))
        if norm > 0:
            vec = vec / norm
        return vec

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
            self._client_key = None


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """余弦相似度；零向量返回 0，避免除零。"""
    denom = float(np.linalg.norm(a)) * float(np.linalg.norm(b))
    if denom == 0.0 or math.isnan(denom):
        return 0.0
    return float(np.dot(a, b) / denom)
