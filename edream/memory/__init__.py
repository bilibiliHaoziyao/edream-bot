"""memory 模块：长期向量记忆 + 用户画像 + 人格持久化 + 反思任务。"""

from edream.memory.persona import PersonaStore
from edream.memory.embedder import Embedder, HashingEmbedder, OpenAIEmbedder, cosine_similarity
from edream.memory.profile import DEFAULT_PROFILE, UserProfileStore
from edream.memory.reflect import ReflectionTask
from edream.memory.store import LongTermMemory, MemoryHit

__all__ = [
    "DEFAULT_PROFILE",
    "Embedder",
    "HashingEmbedder",
    "LongTermMemory",
    "MemoryHit",
    "PersonaStore",
    "OpenAIEmbedder",
    "ReflectionTask",
    "UserProfileStore",
    "cosine_similarity",
]
