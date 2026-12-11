from edream.config import AppConfig, CoreConfig
from edream.core.events import AttentionQueue, MessageEvent


def test_queue_submit_and_drain():
    q = AttentionQueue(maxsize=10)
    e1 = MessageEvent(platform="qq", user_id="u1", content="你好")
    e2 = MessageEvent(platform="qq", user_id="u1", content="在吗")
    q.submit(e1)
    q.submit(e2)
    assert len(q) == 2
    snap = q.snapshot()
    assert snap == [e1, e2]
    assert len(q) == 2  # snapshot 不消费

    taken = q.drain()
    assert taken == [e1, e2]
    assert len(q) == 0


def test_queue_drops_oldest_when_full():
    q = AttentionQueue(maxsize=2)
    for i in range(4):
        q.submit(MessageEvent(platform="qq", user_id="u", content=f"m{i}"))
    assert len(q) == 2
    contents = [e.content for e in q.snapshot()]
    assert contents == ["m2", "m3"]  # 最旧的 m0/m1 被丢弃


def test_queue_rejects_bad_maxsize():
    try:
        AttentionQueue(maxsize=0)
    except ValueError:
        return
    raise AssertionError("maxsize=0 应当抛出 ValueError")


def test_event_ids_unique_and_describe():
    e1 = MessageEvent(platform="qq", user_id="u", content="a")
    e2 = MessageEvent(platform="qq", user_id="u", content="b")
    assert e1.event_id != e2.event_id
    assert e1.describe() == "[qq:u] a"


def test_default_core_config():
    cfg = CoreConfig()
    assert cfg.heartbeat_interval > 0
    app = AppConfig()
    app.validate()
