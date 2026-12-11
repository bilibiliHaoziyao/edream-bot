"""CLI feed 子命令冒烟测试（mock BilibiliClient，不打真实网络）。"""

import pytest

from edream.cli.main import main
from edream.plugins.feed_video.bilibili import VideoInfo


class FakeBilibiliClient:
    def __init__(self, *args, **kwargs) -> None:
        pass

    async def popular(self, ps: int = 20):
        return [VideoInfo(title="天文入门：夏季银河观测指南", bvid="BV1astro001", author="星空君", desc="入门分享")]

    async def search(self, keyword: str):
        return []

    async def aclose(self) -> None:
        return None


@pytest.fixture()
def config_path(tmp_path):
    cfg = tmp_path / "edream.toml"
    cfg.write_text(
        '[llm]\nprovider = "mock"\n\n'
        f'[memory]\nenabled = false\ndb_path = "{(tmp_path / "state.db").as_posix()}"\n\n'
        "[feed]\ninterval_minutes = 60\nkeywords = [\"天文\"]\n",
        encoding="utf-8",
    )
    return str(cfg)


def test_cli_feed_pushes_matched_video(config_path, monkeypatch, capsys):
    monkeypatch.setattr("edream.cli.start.BilibiliClient", FakeBilibiliClient)
    code = main(["feed", "--user", "u1", "--config", config_path])
    assert code == 0
    out = capsys.readouterr().out
    assert "夏季银河观测指南" in out
    assert "BV1astro001" in out


def test_cli_feed_no_match_reports_cleanly(config_path, monkeypatch, capsys):
    class NoMatchClient(FakeBilibiliClient):
        async def popular(self, ps: int = 20):
            return [VideoInfo(title="家常菜入门", bvid="BV1cook002", author="厨房猫", desc="")]

    monkeypatch.setattr("edream.cli.start.BilibiliClient", NoMatchClient)
    code = main(["feed", "--user", "u1", "--config", config_path])
    assert code == 0
    assert "没有" in capsys.readouterr().out
