from edream.llm import MockProvider
from edream.llm.mock import _GREETING_HINTS


async def test_mock_greeting():
    p = MockProvider()
    reply = await p.chat([{"role": "user", "content": "你好呀"}])
    assert any(hint in "你好呀" for hint in _GREETING_HINTS)
    assert reply


async def test_mock_echoes_content():
    p = MockProvider()
    reply = await p.chat([{"role": "user", "content": "今天吃了火锅"}])
    assert "今天吃了火锅" in reply


async def test_mock_empathy_branch():
    p = MockProvider()
    reply = await p.chat([{"role": "user", "content": "我今天好累好难过"}])
    assert "陪" in reply


async def test_mock_empty_user():
    p = MockProvider()
    reply = await p.chat([])
    assert reply
