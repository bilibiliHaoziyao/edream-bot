"""配置扩展（M2）：反思任务字段、FeedConfig、WebUIConfig。"""

import pytest

from edream.config import AppConfig, FeedConfig, WebUIConfig


def test_defaults_safe():
    cfg = AppConfig()
    cfg.validate()
    assert cfg.memory.reflect_interval_hours == 24.0
    assert cfg.memory.reflect_recent_count == 50
    assert cfg.feed.interval_minutes == 120
    assert cfg.feed.max_push == 3
    assert cfg.feed.keywords == []
    assert cfg.webui.enabled is False
    assert cfg.webui.host == "127.0.0.1"
    assert cfg.webui.token == ""


def test_m2_sections_from_dict():
    cfg = AppConfig.from_dict(
        {
            "memory": {"reflect_interval_hours": 6, "reflect_recent_count": 20},
            "feed": {"interval_minutes": 30, "keywords": ["天文", "摄影"], "max_push": 2},
            "webui": {"enabled": True, "host": "0.0.0.0", "port": 9000, "token": "secret"},
        }
    )
    cfg.validate()
    assert cfg.memory.reflect_interval_hours == 6
    assert cfg.memory.reflect_recent_count == 20
    assert cfg.feed.interval_minutes == 30
    assert cfg.feed.keywords == ["天文", "摄影"]
    assert cfg.webui.enabled is True
    assert cfg.webui.port == 9000
    assert cfg.webui.token == "secret"


def test_reflect_interval_zero_disables():
    cfg = AppConfig.from_dict({"memory": {"reflect_interval_hours": 0}})
    cfg.validate()
    assert cfg.memory.reflect_interval_hours == 0


def test_invalid_reflect_recent_count_rejected():
    cfg = AppConfig.from_dict({"memory": {"reflect_recent_count": 0}})
    with pytest.raises(ValueError):
        cfg.validate()


def test_invalid_feed_interval_rejected():
    cfg = AppConfig.from_dict({"feed": {"interval_minutes": -1}})
    with pytest.raises(ValueError):
        cfg.validate()


def test_invalid_feed_max_push_rejected():
    cfg = AppConfig.from_dict({"feed": {"max_push": 0}})
    with pytest.raises(ValueError):
        cfg.validate()


def test_empty_feed_keyword_rejected():
    cfg = AppConfig.from_dict({"feed": {"keywords": ["  "]}})
    with pytest.raises(ValueError):
        cfg.validate()


def test_invalid_webui_port_rejected():
    cfg = AppConfig.from_dict({"webui": {"port": 70000}})
    with pytest.raises(ValueError):
        cfg.validate()


def test_invalid_webui_host_rejected():
    cfg = AppConfig.from_dict({"webui": {"host": ""}})
    with pytest.raises(ValueError):
        cfg.validate()


def test_webui_defaults_off_and_loopback():
    cfg = WebUIConfig()
    cfg.validate()
    assert cfg.enabled is False
    assert cfg.host == "127.0.0.1"
    assert 1 <= cfg.port <= 65535


def test_feed_defaults_safe():
    cfg = FeedConfig()
    cfg.validate()
    assert cfg.interval_minutes >= 0
