"""Spec §5: readiness 200 / 超时 / 非 200 重试（只依赖标准库 urllib）。"""

from launcher.core import readiness


def test_ready_first_try_with_bearer(monkeypatch):
    calls = []

    def fake_get(url, headers, timeout):
        calls.append((url, headers, timeout))
        return 200

    monkeypatch.setattr(readiness, "_get_status", fake_get)
    assert readiness.wait_ready(6185, "tok", timeout=1, poll=0.01) is True
    assert len(calls) == 1
    assert calls[0][0] == "http://127.0.0.1:6185/api/status"
    assert calls[0][1] == {"Authorization": "Bearer tok"}


def test_no_token_no_header(monkeypatch):
    seen = {}

    def fake_get(url, headers, timeout):
        seen["headers"] = headers
        return 200

    monkeypatch.setattr(readiness, "_get_status", fake_get)
    assert readiness.wait_ready(6185, "", timeout=1, poll=0.01) is True
    assert seen["headers"] == {}


def test_timeout_returns_false_without_raise(monkeypatch):
    def fake_get(*args, **kwargs):
        raise OSError("refused")

    monkeypatch.setattr(readiness, "_get_status", fake_get)
    assert readiness.wait_ready(6185, "", timeout=0.05, poll=0.01) is False


def test_non_200_retries(monkeypatch):
    seq = [401, 503, 200]

    def fake_get(*args, **kwargs):
        return seq.pop(0)

    monkeypatch.setattr(readiness, "_get_status", fake_get)
    assert readiness.wait_ready(6185, "tok", timeout=1, poll=0.01) is True
    assert seq == []


def test_get_status_maps_http_error_to_code(monkeypatch):
    import urllib.error

    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 503, "busy", {}, None)  # type: ignore[arg-type]

    monkeypatch.setattr(readiness.urllib.request, "urlopen", fake_urlopen)
    assert readiness._get_status("http://127.0.0.1:1/api/status", {}, 0.1) == 503
