"""入库即触发 AI 处理（kb_on_ingest）的回归测试。

规则：不做定时轮询；只有 /api/kb/ingest、/api/kb/upload 成功入库后才排一次任务。
这里用假函数替换真实模型调用，不碰网络、不花 token。
"""
from __future__ import annotations

import time

import pytest

from app.services import kb_on_ingest


def _drain(timeout: float = 5.0) -> None:
    """等后台线程把队列和本次批次的 Wiki 补写都处理完（纯内存操作，毫秒级）。"""
    deadline = time.time() + timeout
    while time.time() < deadline and not kb_on_ingest.idle():
        time.sleep(0.01)


@pytest.fixture(autouse=True)
def _clean_queue():
    _drain()
    kb_on_ingest._wiki_dirty.clear()
    yield
    _drain()
    kb_on_ingest._wiki_dirty.clear()


def test_schedule_processes_enrich_and_classify(monkeypatch):
    calls: list[tuple[str, str]] = []

    monkeypatch.setattr(kb_on_ingest.config, "AI_ON_INGEST", True)
    monkeypatch.setattr(kb_on_ingest.config, "WIKI_ON_INGEST", False)
    monkeypatch.setattr(kb_on_ingest.kb_ai, "is_configured", lambda: True)
    monkeypatch.setattr(kb_on_ingest.kb_ai, "status", lambda *a, **k: {"available": True})
    monkeypatch.setattr(
        kb_on_ingest.kb_enrich, "enrich_report",
        lambda path, force=False: calls.append(("enrich", path)) or {"ok": True},
    )
    monkeypatch.setattr(
        kb_on_ingest.kb_classify, "classify_report",
        lambda path, force=False: calls.append(("classify", path)) or {"ok": True},
    )

    assert kb_on_ingest.schedule(["/tmp/a.html", "/tmp/b.html"]) == 2
    _drain()
    assert ("enrich", "/tmp/a.html") in calls
    assert ("enrich", "/tmp/b.html") in calls
    assert ("classify", "/tmp/a.html") in calls
    assert ("classify", "/tmp/b.html") in calls


def test_disabled_switch_schedules_nothing(monkeypatch):
    monkeypatch.setattr(kb_on_ingest.config, "AI_ON_INGEST", False)
    assert kb_on_ingest.schedule(["/tmp/c.html"]) == 0
    assert kb_on_ingest.pending() == 0


def test_wiki_runs_once_per_batch(monkeypatch):
    wiki_calls: list[int] = []

    monkeypatch.setattr(kb_on_ingest.config, "AI_ON_INGEST", True)
    monkeypatch.setattr(kb_on_ingest.config, "WIKI_ON_INGEST", True)
    monkeypatch.setattr(kb_on_ingest.kb_ai, "is_configured", lambda: True)
    monkeypatch.setattr(kb_on_ingest.kb_ai, "status", lambda *a, **k: {"available": True})
    monkeypatch.setattr(kb_on_ingest.kb_enrich, "enrich_report", lambda path, force=False: {"ok": True})
    monkeypatch.setattr(kb_on_ingest.kb_classify, "classify_report", lambda path, force=False: {"ok": True})

    import app.services.kb_wiki as kb_wiki

    monkeypatch.setattr(
        kb_wiki, "build_pending",
        lambda limit=1, force=False: wiki_calls.append(limit) or {"ok": True},
    )

    kb_on_ingest.schedule(["/tmp/x.html", "/tmp/y.html", "/tmp/z.html"])
    _drain()
    assert wiki_calls == [1], f"一批只该补一篇，实际 {wiki_calls}"


def test_ingest_route_schedules(client, monkeypatch):
    """POST /api/kb/ingest 成功后应把新文档 path 交给 kb_on_ingest。"""
    captured: list[list[str]] = []
    monkeypatch.setattr(kb_on_ingest, "schedule", lambda paths: captured.append(list(paths)) or len(list(paths)))

    response = client.post(
        "/api/kb/ingest",
        json={"text": "# 限流验证\n\n这是一条用于回归测试的临时正文。", "title": "限流验证", "source": "paste"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body.get("ok")
    path = (body.get("document") or {}).get("path")
    assert path
    assert captured and path in captured[0]


def test_clip_route_schedules(client, monkeypatch):
    """剪藏同样是入库，成功后也该排一次（否则剪藏进来的文章永远没有摘要/分类）。"""
    captured: list[list[str]] = []
    monkeypatch.setattr(kb_on_ingest, "schedule", lambda paths: captured.append(list(paths)) or len(list(paths)))
    monkeypatch.setattr(
        "app.api.routes.kb.kb_clip.clip_text",
        lambda text: {"ok": True, "imported": 1, "items": [{"ok": True, "path": "doc/clip.html"}]},
    )
    response = client.post("/api/kb/clip", json={"text": "https://example.com/a"})
    assert response.status_code == 200, response.text
    assert captured == [["doc/clip.html"]]


def test_clip_route_skips_failed_items(client, monkeypatch):
    captured: list[list[str]] = []
    monkeypatch.setattr(kb_on_ingest, "schedule", lambda paths: captured.append(list(paths)) or len(list(paths)))
    monkeypatch.setattr(
        "app.api.routes.kb.kb_clip.clip_text",
        lambda text: {"ok": False, "imported": 0, "items": [{"ok": False, "path": "", "error": "抓取失败"}]},
    )
    client.post("/api/kb/clip", json={"text": "https://example.com/b"})
    assert captured == [[]] or captured == [], f"失败的剪藏不该排任务，实际 {captured}"
