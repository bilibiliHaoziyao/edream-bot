"""Spec §5: readiness mock httpx 200 / 超时 / 非 200 重试。"""

import httpx

from launcher.core import readiness


class _Resp:
    def __init__(self, code: int) -> None:
        self.status_code = code


def test_ready_first_try_with_bearer(monkeypatch):
    calls = []

    def fake_get(url, headers=None, timeout=None):
        calls.append((url, headers, timeout))
        return _Resp(200)

    monkeypatch.setattr(readiness.httpx, "get", fake_get)
    assert readiness.wait_ready(6185, "tok", timeout=1, poll=0.01) is True
    assert len(calls) == 1
    assert calls[0][0] == "http://127.0.0.1:6185/api/status"
    assert calls[0][1] == {"Authorization": "Bearer tok"}


def test_no_token_no_header(monkeypatch):
    seen = {}

    def fake_get(url, headers=None, timeout=None):
        seen["headers"] = headers
        return _Resp(200)

    monkeypatch.setattr(readiness.httpx, "get", fake_get)
    assert readiness.wait_ready(6185, "", timeout=1, poll=0.01) is True
    assert seen["headers"] == {}


def test_timeout_returns_false_without_raise(monkeypatch):
    def fake_get(*args, **kwargs):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(readiness.httpx, "get", fake_get)
    assert readiness.wait_ready(6185, "", timeout=0.05, poll=0.01) is False


def test_non_200_retries(monkeypatch):
    seq = [_Resp(401), _Resp(503), _Resp(200)]

    def fake_get(*args, **kwargs):
        return seq.pop(0)

    monkeypatch.setattr(readiness.httpx, "get", fake_get)
    assert readiness.wait_ready(6185, "tok", timeout=1, poll=0.01) is True
    assert seq == []
