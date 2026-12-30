"""URL 投喂/剪藏的 SSRF 边界：协议/主机/IP 校验与重定向逐跳校验。"""

from __future__ import annotations

import socket
from pathlib import Path

import pytest


# ---------- URL 校验 ----------


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://127.0.0.1:8080/healthz",
        "http://localhost/",
        "http://foo.localhost/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://10.0.0.1/",
        "http://172.16.0.1/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data",
        "http://100.64.0.1/",
        "http://0.0.0.0/",
        "http://224.0.0.1/",
        "http://240.0.0.1/",
        "http://[fe80::1]/",
        "http://[fc00::1]/",
        "http://[fec0::1]/",
        "http://[2002:7f00:1::1]/",
        "ftp://93.184.216.34/",
        "file:///etc/passwd",
        "gopher://127.0.0.1/",
        "javascript:alert(1)",
        "http://user:pass@93.184.216.34/",
        "http://mp.weixin.qq.com@127.0.0.1/",
        "http://93.184.216.34:99999/",
        "",
        "not a url",
    ],
)
def test_check_url_rejects_unsafe_targets(url):
    from app.services import url_safety

    with pytest.raises(url_safety.UnsafeUrlError):
        url_safety.check_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://93.184.216.34/path?q=1#frag",
        "http://8.8.8.8/",
        "https://[2606:4700:4700::1111]/",
        "https://[::ffff:8.8.8.8]/",
    ],
)
def test_check_url_allows_public_ip_literals(url):
    from app.services import url_safety

    assert url_safety.check_url(url) == url


def _fake_addrinfo(host, port, *args, **kwargs):
    mapping = {
        "public.example": ["93.184.216.34"],
        "public6.example": ["2606:4700:4700::1111"],
        "internal.example": ["10.1.2.3"],
        "mixed.example": ["93.184.216.34", "127.0.0.1"],
        "private6.example": ["fc00::1"],
    }
    if host not in mapping:
        raise socket.gaierror("no such host")
    out = []
    for addr in mapping[host]:
        if ":" in addr:
            out.append((socket.AF_INET6, socket.SOCK_STREAM, 6, "", (addr, port, 0, 0)))
        else:
            out.append((socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, port)))
    return out


def test_check_url_checks_every_resolved_address(monkeypatch):
    from app.services import url_safety

    monkeypatch.setattr(url_safety.socket, "getaddrinfo", _fake_addrinfo)
    assert url_safety.check_url("https://public.example/a") == "https://public.example/a"
    assert url_safety.check_url("https://public6.example/a") == "https://public6.example/a"
    for host in ("internal.example", "mixed.example", "private6.example", "missing.example"):
        with pytest.raises(url_safety.UnsafeUrlError):
            url_safety.check_url(f"https://{host}/a")


def test_allow_private_env_switch(monkeypatch):
    from app.services import url_safety

    monkeypatch.setenv("KB_INGEST_ALLOW_PRIVATE_URLS", "1")
    assert url_safety.check_url("http://127.0.0.1:8816/healthz") == "http://127.0.0.1:8816/healthz"
    assert url_safety.check_url("http://localhost/") == "http://localhost/"
    with pytest.raises(url_safety.UnsafeUrlError):
        url_safety.check_url("ftp://127.0.0.1/")

    monkeypatch.setenv("KB_INGEST_ALLOW_PRIVATE_URLS", "0")
    with pytest.raises(url_safety.UnsafeUrlError):
        url_safety.check_url("http://127.0.0.1:8816/healthz")


# ---------- 重定向逐跳校验 ----------


class _FakeResponse:
    def __init__(self, status: int, headers: dict | None = None, chunks: list[bytes] | None = None):
        self.status_code = status
        self.headers = headers or {}
        self._chunks = chunks or []

    def iter_content(self, size: int = 65536):
        yield from self._chunks

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _mock_requests(monkeypatch, responses: list[_FakeResponse]):
    from app.services import url_safety

    calls: list[tuple[str, dict]] = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        if not responses:
            raise AssertionError("不应发起额外的网络请求")
        return responses.pop(0)

    monkeypatch.setattr(url_safety.requests, "get", fake_get)
    return calls


def test_fetch_rejects_redirect_to_private_target(monkeypatch):
    from app.services import url_safety

    calls = _mock_requests(
        monkeypatch,
        [_FakeResponse(302, {"Location": "http://127.0.0.1:8816/healthz"})],
    )
    with pytest.raises(url_safety.UnsafeUrlError):
        url_safety.fetch_url("https://93.184.216.34/start", timeout=1, max_bytes=1024)
    assert [url for url, _ in calls] == ["https://93.184.216.34/start"]
    assert calls[0][1]["allow_redirects"] is False
    assert calls[0][1]["stream"] is True


def test_fetch_follows_public_redirects_and_validates_each_hop(monkeypatch):
    from app.services import url_safety

    calls = _mock_requests(
        monkeypatch,
        [
            _FakeResponse(301, {"Location": "/next"}),
            _FakeResponse(308, {"Location": "https://8.8.8.8/final"}),
            _FakeResponse(200, {"Content-Type": "text/html; charset=utf-8"}, [b"<p>ok</p>"]),
        ],
    )
    result = url_safety.fetch_url("https://93.184.216.34/start", timeout=1, max_bytes=1024)
    assert result["url"] == "https://8.8.8.8/final"
    assert result["status"] == 200
    assert result["content"] == b"<p>ok</p>"
    assert result["content_type"] == "text/html; charset=utf-8"
    assert [url for url, _ in calls] == [
        "https://93.184.216.34/start",
        "https://93.184.216.34/next",
        "https://8.8.8.8/final",
    ]
    assert all(kwargs["allow_redirects"] is False for _, kwargs in calls)


def test_fetch_rejects_redirect_scheme_change(monkeypatch):
    from app.services import url_safety

    _mock_requests(monkeypatch, [_FakeResponse(302, {"Location": "file:///etc/passwd"})])
    with pytest.raises(url_safety.UnsafeUrlError):
        url_safety.fetch_url("https://93.184.216.34/start", timeout=1, max_bytes=1024)


def test_fetch_limits_redirects_and_size(monkeypatch):
    from app.services import url_safety

    _mock_requests(
        monkeypatch,
        [_FakeResponse(302, {"Location": "https://93.184.216.34/loop"}) for _ in range(10)],
    )
    with pytest.raises(url_safety.FetchError):
        url_safety.fetch_url("https://93.184.216.34/start", timeout=1, max_bytes=1024)

    _mock_requests(monkeypatch, [_FakeResponse(200, {}, [b"x" * 600, b"y" * 600])])
    with pytest.raises(url_safety.FetchError):
        url_safety.fetch_url("https://93.184.216.34/big", timeout=1, max_bytes=1024)

    _mock_requests(monkeypatch, [_FakeResponse(404)])
    with pytest.raises(url_safety.FetchError):
        url_safety.fetch_url("https://93.184.216.34/missing", timeout=1, max_bytes=1024)


# ---------- 入口集成（不触网） ----------


def test_ingest_route_rejects_ssrf_url_without_fetching(client, monkeypatch):
    from app.services import url_safety

    def fail_get(*args, **kwargs):
        raise AssertionError("SSRF 目标不应发起网络请求")

    monkeypatch.setattr(url_safety.requests, "get", fail_get)
    response = client.post("/api/kb/ingest", json={"url": "http://127.0.0.1:8816/healthz"})
    assert response.status_code == 400
    body = response.json()
    assert body["ok"] is False
    assert "127.0.0.1" in body["error"]


def test_clip_rejects_ssrf_url_without_fetching(monkeypatch):
    from app.services import kb_clip, url_safety

    def fail_fetch(*args, **kwargs):
        raise AssertionError("SSRF 目标不应发起网络请求")

    monkeypatch.setattr(url_safety, "fetch_url", fail_fetch)
    result = kb_clip.clip_text("看看这个 http://127.0.0.1:8816/healthz")
    assert result["ok"] is False
    item = result["items"][0]
    assert item["ok"] is False and item["platform"] == "generic"
    assert item["url"] == "http://127.0.0.1:8816/healthz"


def test_platform_matching_requires_domain_boundary():
    from app.services import kb_clip

    assert kb_clip.platform_of("https://mp.weixin.qq.com/s/abc") == "wechat"
    assert kb_clip.platform_of("https://www.zhihu.com/question/1") == "zhihu"
    assert kb_clip.platform_of("https://xhslink.com/a") == "xhs"
    assert kb_clip.platform_of("https://xiaohongshu.com.evil.test/x") == "generic"
    assert kb_clip.platform_of("https://evilzhihu.com/x") == "generic"
    assert kb_clip.platform_of("https://mp.weixin.qq.com@127.0.0.1/") == "generic"


def test_generic_clip_uses_url_safety_fetch(monkeypatch):
    from app.services import kb_clip, url_safety

    seen = {}

    def fake_fetch(url, **kwargs):
        seen["url"] = url
        seen.update(kwargs)
        body = (
            "<html><head><title>安全抓取</title></head><body><article>"
            "<h1>安全抓取</h1>"
            + "<p>" + "这是一段用于验证剪藏正文抽取的测试内容。" * 12 + "</p>" * 3
            + "</article></body></html>"
        )
        return {
            "url": url,
            "status": 200,
            "content_type": "text/html; charset=utf-8",
            "content": body.encode("utf-8"),
        }

    monkeypatch.setattr(url_safety, "fetch_url", fake_fetch)
    result = kb_clip._fetch_generic("https://93.184.216.34/post", Path("/tmp/dsh-kb-clip-test"))
    assert result["ok"] is True
    assert "验证剪藏正文" in result["text"]
    assert seen["url"] == "https://93.184.216.34/post"
    assert seen["max_bytes"] > 0
