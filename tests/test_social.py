import sqlite3
import time

import pytest

from edream.core import MessageEvent
from edream.core.event_store import EventStore
from edream.core.identity import IdentityStore
from edream.memory.migrations import run_migrations
from edream.memory.social import SocialStore


@pytest.fixture
def social(tmp_path):
    path = tmp_path / "social.db"
    identity = IdentityStore(path)
    a, b = [
        identity.get_or_create_binding("one", "qq", name).principal_id for name in "AB"
    ]
    space = identity.get_or_create_space("one", "qq", "555").space_id
    events = EventStore(path)
    store = SocialStore(path)

    def say(speaker, text):
        event = MessageEvent(
            "one",
            "A" if speaker == a else "B",
            text,
            platform_type="qq",
            group_id="555",
            chat_type="group",
        )
        return events.record(event, principal_id=speaker, space_id=space)

    yield store, space, a, b, say
    store.close()
    events.close()
    identity.close()


async def test_admin_only(tmp_path, social):
    import httpx

    from edream.config import AppConfig, MemoryConfig, WebUIConfig
    from edream.core import AgentCore
    from edream.llm import MockProvider
    from edream.webui_api import create_webui_app

    store, space, a, b, say = social
    rid = store.add(
        source_principal_id=a,
        target_principal_id=b,
        perspective_principal_id=a,
        space_id=space,
        relation_type="朋友",
        confirmed=True,
        evidence_id=say(a, "B是我的朋友"),
    )
    cfg = AppConfig(
        memory=MemoryConfig(enabled=True, db_path=str(tmp_path / "social.db")),
        webui=WebUIConfig(enabled=True, token="secret"),
    )
    app = create_webui_app(AgentCore(cfg, MockProvider()), cfg)
    url = f"/api/social/{space}/{rid}"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:6185"
    ) as client:
        assert (await client.delete(url)).status_code in (401, 403)
        client.headers["Authorization"] = "Bearer secret"
        assert (await client.get("/api/social")).json()["spaces"][0][
            "space_id"
        ] == space
        assert (await client.get("/api/social", params={"space_id": space})).json()[
            "relations"
        ][0]["relation_id"] == rid
        assert (await client.post("/api/social")).status_code == 405
        assert (await client.delete(url)).status_code == 200
        assert (await client.delete(url)).status_code == 404
        cfg.webui.token = ""
        assert (await client.delete(url)).status_code == 403


def test_direction(social):
    store, space, a, b, say = social
    args = {
        "source_principal_id": a,
        "target_principal_id": b,
        "perspective_principal_id": a,
        "relation_type": "朋友",
        "space_id": space,
        "confirmed": True,
        "evidence_id": say(a, "B是我的朋友"),
    }
    for change in [
        {"evidence_id": ""},
        {"evidence_id": "missing"},
        {"space_id": "elsewhere"},
        {"perspective_principal_id": b},
        {"target_principal_id": "unknown"},
        {"confirmed": False},
        {"valid_until": time.time() - 1},
        {"confidence": 2},
        {"evidence_id": say(b, "B是我的朋友")},
        {"evidence_id": say(a, "听说B是我的朋友")},
        {"evidence_id": say(a, "他是我的朋友")},
    ]:
        with pytest.raises(ValueError):
            store.add(**(args | change))
    assert not store.list(space)
    rid = store.add(**args)
    assert [
        (r["source_principal_id"], r["target_principal_id"]) for r in store.list(space)
    ] == [(a, b)]
    assert store.get(space, rid)["perspective_principal_id"] == a
    assert not store.get("elsewhere", rid)
    assert not store.revoke("elsewhere", rid)
    assert store.revoke(space, rid)
    assert not store.get(space, rid)


def test_experience(social, monkeypatch):
    store, space, a, b, say = social
    ea, eb = say(a, "我参加了春游"), say(b, "我参加了春游")
    now = time.time()
    args = {
        "title": "春游",
        "space_id": space,
        "occurred_at": now - 5,
        "valid_until": now + 60,
        "confirmed": True,
        "participant_evidence": {a: ea, b: eb},
    }
    for change in [
        {"occurred_at": now + 20},
        {"valid_until": now - 1},
        {"participant_evidence": {a: ea}},
        {"participant_evidence": {a: ea, b: ea}},
        {"participant_evidence": {a: ea, b: say(b, "我在群里")}},
        {"confirmed": False},
    ]:
        with pytest.raises(ValueError):
            store.add_experience(**(args | change))
    assert (
        store.db.execute("SELECT COUNT(*) FROM shared_experiences").fetchone()[0] == 0
    )
    xid = store.add_experience(**args)
    assert store.list_experiences(space)[0]["participant_evidence"] == {a: ea, b: eb}
    assert not store.list_experiences("other")
    with monkeypatch.context() as patch:
        patch.setattr(time, "time", lambda: now + 61)
        assert not store.list_experiences(space)
    assert not store.revoke_experience("other", xid)
    assert store.revoke_experience(space, xid)
    assert not store.list_experiences(space)


@pytest.mark.parametrize(
    "version,first,last",
    [
        (7, "relations", "relation_evidence"),
        (8, "shared_experiences", "experience_evidence"),
    ],
)
def test_migration(version, first, last):
    db = sqlite3.connect(":memory:")
    run_migrations(db, version - 1)
    db.execute("INSERT INTO group_observe_state VALUES ('old',1,123,'admin')")
    db.execute(f"CREATE TABLE {last} (collision TEXT)")
    db.commit()
    with pytest.raises(sqlite3.OperationalError):
        run_migrations(db, version)
    assert not db.execute(
        "SELECT name FROM sqlite_master WHERE name=?", (first,)
    ).fetchall()
    assert (
        db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0]
        == version - 1
    )
    db.execute(f"DROP TABLE {last}")
    assert run_migrations(db, version) == run_migrations(db, version) == version
    assert db.execute("SELECT * FROM group_observe_state").fetchone() == (
        "old",
        1,
        123,
        "admin",
    )
    db.close()
