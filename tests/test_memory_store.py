"""长期记忆：写入/检索、用户隔离、确定性嵌入。"""

from edream.memory.embedder import HashingEmbedder, cosine_similarity
from edream.memory.store import LongTermMemory


async def test_add_and_search_hit(tmp_path):
    store = LongTermMemory(tmp_path / "memory.db")
    await store.add("我最喜欢的电影是星际穿越", user_id="alice")
    await store.add("今天天气不错，出门散步了", user_id="alice")

    hits = await store.search("你喜欢什么电影", user_id="alice", top_k=1)
    assert len(hits) == 1
    assert "星际穿越" in hits[0].text
    assert hits[0].score > 0


async def test_user_isolation(tmp_path):
    store = LongTermMemory(tmp_path / "memory.db")
    await store.add("我在北京工作", user_id="alice")
    await store.add("我在上海工作", user_id="bob")

    hits_alice = await store.search("工作地点", user_id="alice", top_k=5)
    hits_bob = await store.search("工作地点", user_id="bob", top_k=5)
    assert all("上海" not in h.text for h in hits_alice)
    assert all("北京" not in h.text for h in hits_bob)
    assert store.count(user_id="alice") == 1
    assert store.count() == 2


async def test_search_isolated_user_returns_empty(tmp_path):
    store = LongTermMemory(tmp_path / "memory.db")
    await store.add("只有 alice 的记忆", user_id="alice")
    assert await store.search("记忆", user_id="nobody", top_k=3) == []


async def test_add_rejects_empty_input(tmp_path):
    store = LongTermMemory(tmp_path / "memory.db")
    import pytest

    with pytest.raises(ValueError):
        await store.add("   ", user_id="alice")
    with pytest.raises(ValueError):
        await store.add("text", user_id="")


async def test_hashing_embedder_deterministic():
    e1, e2 = HashingEmbedder(), HashingEmbedder(dim=256)
    v1 = await e1.embed("今天心情很好")
    v2 = await e2.embed("今天心情很好")
    assert v1.shape == v2.shape == (256,)
    assert (v1 == v2).all()
    # 归一化：模长为 1（零输入除外）
    import numpy as np

    assert abs(float(np.linalg.norm(v1)) - 1.0) < 1e-5


async def test_hashing_embedder_similarity_ordering():
    e = HashingEmbedder()
    a = await e.embed("我喜欢吃苹果")
    b = await e.embed("我爱吃苹果水果")
    c = await e.embed("服务器端口配置错误")
    assert cosine_similarity(a, b) > cosine_similarity(a, c)


async def test_empty_vector_similarity_is_zero():
    import numpy as np

    zero = np.zeros(4)
    vec = np.array([1.0, 0, 0, 0])
    assert cosine_similarity(zero, vec) == 0.0


async def test_search_top_k_ordering(tmp_path):
    store = LongTermMemory(tmp_path / "memory.db")
    await store.add("记得给花浇水", user_id="alice")
    await store.add("花是玫瑰", user_id="alice")
    await store.add("花是郁金香", user_id="alice")

    hits = await store.search("花", user_id="alice", top_k=2)
    assert len(hits) == 2
    scores = [h.score for h in hits]
    assert scores == sorted(scores, reverse=True)


async def test_embedder_dimension_change_stops_writes_and_search(tmp_path):
    """换嵌入器后维度对不上：停写、停查，不能把两种维度的向量混进库里。"""
    import pytest

    from edream.memory.store import MemoryDimensionError

    path = tmp_path / "memory.db"
    store = LongTermMemory(path, embedder=HashingEmbedder(dim=256))
    await store.add("旧嵌入器写的记忆", user_id="alice")
    store.close()

    switched = LongTermMemory(path, embedder=HashingEmbedder(dim=64))
    with pytest.raises(MemoryDimensionError):
        await switched.add("新嵌入器写的记忆", user_id="alice")

    assert switched.count() == 1  # 没有写进去
    assert await switched.search("记忆", user_id="alice") == []
    assert await switched.search_global("记忆") == []
    switched.close()
