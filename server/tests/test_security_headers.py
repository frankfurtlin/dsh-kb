"""报告页（私有 / 公开、文件型 / 库内）的 CSP 与安全响应头。"""

from __future__ import annotations


def _assert_report_headers(response):
    csp = response.headers.get("content-security-policy", "")
    assert "default-src 'self'" in csp
    assert "script-src 'self' 'unsafe-inline'" in csp
    assert "object-src 'none'" in csp
    assert "frame-src 'none'" in csp
    assert "connect-src 'none'" in csp
    assert "base-uri 'self'" in csp
    assert response.headers.get("x-content-type-options") == "nosniff"
    assert response.headers.get("referrer-policy") == "no-referrer"


def test_private_file_report_has_security_headers(client):
    for prefix in ("", "/kb"):
        response = client.get(f"{prefix}/reports/20260101/a-share-report.html")
        assert response.status_code == 200
        _assert_report_headers(response)
        assert 'href="/kb/reports/20260115/xhs-note.html"' in response.text


def test_public_file_report_has_security_headers(client):
    pub = client.post(
        "/api/kb/public", json={"path": "20260101/a-share-report.html", "public": True}
    ).json()
    assert pub["ok"] is True
    response = client.get("/kb-public/reports/20260101/a-share-report.html")
    assert response.status_code == 200
    _assert_report_headers(response)
    assert 'href="/kb-public/reports/20260115/xhs-note.html"' in response.text
    assert response.headers.get("x-robots-tag") == "noindex, nofollow"

    head = client.head("/kb-public/reports/20260101/a-share-report.html")
    assert head.status_code == 200
    _assert_report_headers(head)


def test_public_blob_report_has_security_headers(client):
    html = (
        "<!doctype html><html><head><title>公开上传</title></head>"
        "<body><p>正文</p><script>window.__ran = true</script></body></html>"
    )
    doc = client.post("/api/kb/ingest", json={"text": html, "title": "公开上传"}).json()["document"]
    pub = client.post("/api/kb/public", json={"path": doc["path"], "public": True})
    assert pub.status_code == 200 and pub.json()["ok"] is True

    response = client.get(f"/kb-public/reports/{doc['path']}")
    assert response.status_code == 200
    _assert_report_headers(response)
    assert "window.__ran = true" in response.text
    assert response.headers.get("x-robots-tag") == "noindex, nofollow"


def test_public_index_has_security_headers(client):
    for method in ("GET", "HEAD"):
        response = client.request(method, "/kb-public/")
        assert response.status_code == 200
        _assert_report_headers(response)
    assert client.get("/kb-public/").headers.get("x-robots-tag") is None
    assert 'content="noindex, nofollow"' in client.get("/kb-public/").text
