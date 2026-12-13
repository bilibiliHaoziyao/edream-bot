"""Spec §5: readiness 就绪判据（service 校验 / 401 / 端口占用 / 超时），只依赖标准库。"""

import json

import pytest

from launcher.core import readiness

EDREAM_STATUS = json.dumps({"service": "edream", "version": "0.4.0"}).encode("utf-8")


def _fake_get(monkeypatch, responses):
    """把 _get_status 换成查表；responses 是 [(状态码, 响应体)] 队列。"""
    calls = []

    def fake_get(url, headers, timeout):
        calls.append((url, headers, timeout))
        item = responses.pop(0) if len(responses) > 1 else responses[0]
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(readiness, "_get_status", fake_get)
    return calls


def test_ready_when_status_is_edream(monkeypatch):
    calls = _fake_get(monkeypatch, [(200, EDREAM_STATUS)])
    result = readiness.wait_ready(6185, "tok", timeout=1, poll=0.01)
    assert result.ready is True
    assert len(calls) == 1
    assert calls[0][0] == "http://127.0.0.1:6185/api/status"
    assert calls[0][1] == {"Authorization": "Bearer tok"}


def test_no_token_no_header(monkeypatch):
    calls = _fake_get(monkeypatch, [(200, EDREAM_STATUS)])
    assert readiness.wait_ready(6185, "", timeout=1, poll=0.01).ready is True
    assert calls[0][1] == {}


def test_foreign_service_on_port_is_not_ready(monkeypatch):
    """端口上是别的程序（200 但不是 edream）必须判未就绪，并提示端口被占用。"""
    _fake_get(monkeypatch, [(200, json.dumps({"service": "other", "version": "1"}).encode())])
    result = readiness.wait_ready(6185, "", timeout=0.05, poll=0.01)
    assert result.ready is False
    assert "端口" in result.reason and "占用" in result.reason


def test_missing_service_field_is_not_ready(monkeypatch):
    """后端没带 service 字段时不能当成就绪（否则会把别人的服务当成自己的）。"""
    _fake_get(monkeypatch, [(200, json.dumps({"version": "0.4.0"}).encode())])
    assert readiness.wait_ready(6185, "", timeout=0.05, poll=0.01).ready is False


def test_missing_version_field_is_not_ready(monkeypatch):
    _fake_get(monkeypatch, [(200, json.dumps({"service": "edream"}).encode())])
    assert readiness.wait_ready(6185, "", timeout=0.05, poll=0.01).ready is False


def test_non_json_body_is_not_ready(monkeypatch):
    _fake_get(monkeypatch, [(200, b"<html>hello</html>")])
    result = readiness.wait_ready(6185, "", timeout=0.05, poll=0.01)
    assert result.ready is False
    assert "端口" in result.reason


def test_401_with_token_is_not_ready(monkeypatch):
    _fake_get(monkeypatch, [(401, b"")])
    result = readiness.wait_ready(6185, "tok", timeout=0.05, poll=0.01)
    assert result.ready is False
    assert "401" in result.reason


def test_timeout_returns_not_ready_without_raise(monkeypatch):
    _fake_get(monkeypatch, [OSError("refused")])
    result = readiness.wait_ready(6185, "", timeout=0.05, poll=0.01)
    assert result.ready is False
    assert result.reason == ""


def test_non_200_retries_until_ready(monkeypatch):
    _fake_get(monkeypatch, [(503, b""), (200, EDREAM_STATUS)])
    assert readiness.wait_ready(6185, "tok", timeout=1, poll=0.01).ready is True


def test_probe_host_follows_config(monkeypatch):
    """按配置 host 探测；通配监听地址换成回环，IPv6 字面量加方括号。"""
    calls = _fake_get(monkeypatch, [(200, EDREAM_STATUS)])
    readiness.wait_ready(6185, "", timeout=1, poll=0.01, host="0.0.0.0")
    assert calls[0][0] == "http://127.0.0.1:6185/api/status"

    calls = _fake_get(monkeypatch, [(200, EDREAM_STATUS)])
    readiness.wait_ready(6185, "", timeout=1, poll=0.01, host="::")
    assert calls[0][0] == "http://[::1]:6185/api/status"

    calls = _fake_get(monkeypatch, [(200, EDREAM_STATUS)])
    readiness.wait_ready(6185, "", timeout=1, poll=0.01, host="::1")
    assert calls[0][0] == "http://[::1]:6185/api/status"


def test_format_and_connect_host():
    assert readiness.connect_host("0.0.0.0") == "127.0.0.1"
    assert readiness.connect_host("::") == "::1"
    assert readiness.connect_host("192.168.1.5") == "192.168.1.5"
    assert readiness.format_host("::1") == "[::1]"
    assert readiness.format_host("[::1]") == "[::1]"
    assert readiness.format_host("127.0.0.1") == "127.0.0.1"


def test_get_status_maps_http_error_to_code(monkeypatch):
    import urllib.error

    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 503, "busy", {}, None)  # type: ignore[arg-type]

    monkeypatch.setattr(readiness.urllib.request, "urlopen", fake_urlopen)
    assert readiness._get_status("http://127.0.0.1:1/api/status", {}, 0.1) == (503, b"")


def test_get_status_reads_body_within_limit(monkeypatch):
    class FakeResponse:
        status = 200

        def read(self, size):
            assert size == readiness.MAX_BODY_BYTES
            return EDREAM_STATUS

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(readiness.urllib.request, "urlopen", lambda req, timeout=None: FakeResponse())
    assert readiness._get_status("http://127.0.0.1:1/api/status", {}, 0.1) == (200, EDREAM_STATUS)


def test_port_in_use_detects_listener():
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        assert readiness.port_in_use(port) is True

    # 监听套接字已关闭：端口空闲（TIME_WAIT 不会让 connect 成功）
    assert readiness.port_in_use(port) is False


def test_port_in_use_uses_loopback_for_wildcard():
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        assert readiness.port_in_use(port, "0.0.0.0") is True
