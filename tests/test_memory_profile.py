"""用户画像存储：默认画像、合并更新、互动计数。"""

from edream.memory.profile import DEFAULT_PROFILE, UserProfileStore


def test_default_profile_for_new_user(tmp_path):
    store = UserProfileStore(tmp_path / "profiles.db")
    profile = store.get("u1")
    assert profile == DEFAULT_PROFILE
    assert profile is not DEFAULT_PROFILE  # 返回副本，不污染默认值


def test_update_merges_and_persists(tmp_path):
    store = UserProfileStore(tmp_path / "profiles.db")
    store.update("u1", {"nickname": "小慕"})
    store.update("u1", {"relation": "老朋友"})
    profile = store.get("u1")
    assert profile["nickname"] == "小慕"
    assert profile["relation"] == "老朋友"
    assert profile["interactions"] == 0  # 未动字段保持默认


def test_update_returns_copy_not_alias(tmp_path):
    store = UserProfileStore(tmp_path / "profiles.db")
    updated = store.update("u1", {"nickname": "阿寒"})
    updated["nickname"] = "被外部修改"
    assert store.get("u1")["nickname"] == "阿寒"


def test_increment_interaction(tmp_path):
    store = UserProfileStore(tmp_path / "profiles.db")
    assert store.increment_interaction("u1") == 1
    assert store.increment_interaction("u1") == 2
    assert store.increment_interaction("u1", step=3) == 5
    assert store.get("u1")["interactions"] == 5


def test_increment_rejects_non_positive_step(tmp_path):
    import pytest

    store = UserProfileStore(tmp_path / "profiles.db")
    with pytest.raises(ValueError):
        store.increment_interaction("u1", step=0)
    with pytest.raises(ValueError):
        store.increment_interaction("u1", step=-1)


def test_user_isolation(tmp_path):
    store = UserProfileStore(tmp_path / "profiles.db")
    store.update("u1", {"nickname": "甲"})
    store.update("u2", {"nickname": "乙"})
    assert store.get("u1")["nickname"] == "甲"
    assert store.get("u2")["nickname"] == "乙"
