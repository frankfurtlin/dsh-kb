"""问答范围 / 来源片段 / 召回测试 / 块证据范围回归。"""

from __future__ import annotations

import numpy as np

from app import config
from app.services import kb_ai, kb_ask, kb_embed, kb_graph, kb_search, kb_store, kb_trace

STOCK = "20251231/stock-601800.html"
ASHARE = "20260101/a-share-report.html"


def _build_blocks(client) -> list[dict]:
    client.get("/api/kb?refresh=1")
    items = client.get("/api/kb", params={"limit": 10}).json()["items"]
    for item in items:
        client.post("/api/kb/trace/build", params={"path": item["path"]})
    return items


def _seed_article(client, slug="topic-铝业", title="中国铝业综述", overview="铝业行业在 2026 年维持结构性行情。"):
    client.get("/api/kb?refresh=1")
    return kb_store.save_wiki_article(
        slug,
        title=title,
        kind="topic",
        subject=title,
        overview=overview,
        body_md=f"# {title}\n\n## 小节\n\n{overview} 正文补充。\n",
        source_hash=f"hash-{slug}",
        sources=[{"path": STOCK, "title": "中国铝业(601600) 投资分析报告", "date": "2025-12-31"}],
        model="test-model",
        takeaways=1,
    )


def _seed_nodes(client) -> None:
    client.get("/api/kb?refresh=1")
    for path in (ASHARE, STOCK):
        kb_store.set_ai(
            path,
            {
                "summary_ai": "合成摘要",
                "key_points": ["要点"],
                "entities": [{"name": "中国铝业", "type": "公司"}, {"name": "电解铝", "type": "主题"}],
                "tags": ["A股"],
            },
            model="test-model",
        )
    kb_graph.build(force=True)


# ---------- 问答范围 + 证据装配 ----------


def test_scope_and_filter_normalization():
    assert kb_search.normalize_scope("weird") == "all"
    assert kb_search.normalize_scope(" Current ") == "current"
    active = kb_search.normalize_filters(
        {"category": " 市场全景 ", "view": "all", "tag": "", "series": None}
    )
    assert active == {"category": "市场全景"}


def test_ask_route_scope_wiki_has_assembly_and_article_citation(client, monkeypatch):
    _seed_article(client)
    monkeypatch.setattr(kb_ai, "is_configured", lambda: True)
    monkeypatch.setattr(kb_ai, "chat_json", lambda system, user: {"answer": "结论 [1]"})
    monkeypatch.setattr(kb_ai, "model_label", lambda: "test-model")

    response = client.post("/api/kb/ask", json={"question": "铝业", "scope": "wiki"})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["assembly"]["scope"] == "wiki"
    assert body["assembly"]["mode"]
    assert body["assembly"]["included"] == len(body["citations"])
    assert body["assembly"]["kinds"]["article"] >= 1
    assert body["citations"] and body["citations"][0]["kind"] == "article"


def test_prepare_graph_scope_uses_node_citations(client, monkeypatch):
    _seed_nodes(client)
    monkeypatch.setattr(kb_ai, "is_configured", lambda: True)

    prepared = kb_ask._prepare("中国铝业", scope="graph")
    assert prepared["ok"] is True
    assert prepared["assembly"]["scope"] == "graph"
    assert prepared["assembly"]["kinds"]["node"] >= 1
    assert prepared["citations"]
    assert all(item["kind"] == "node" for item in prepared["citations"])


def test_ask_assembly_marks_stale_wiki_article(client, monkeypatch):
    _seed_article(client, slug="topic-stale-铝业", title="过期铝业综述", overview="铝业旧结论 [1]。")
    kb_store.mark_wiki_article_stale("topic-stale-铝业")
    monkeypatch.setattr(kb_ai, "is_configured", lambda: True)
    monkeypatch.setattr(kb_ai, "chat_json", lambda system, user: {"answer": "结论 [1]"})

    body = client.post("/api/kb/ask", json={"question": "铝业", "scope": "wiki"}).json()
    assert body["ok"] is True
    assert body["assembly"]["stale"] >= 1
    stale = [c for c in body["citations"] if c["kind"] == "article" and c.get("stale")]
    assert stale and stale[0]["stale"] is True


def test_prepare_all_scope_mixes_article_and_node(client, monkeypatch):
    _seed_article(client)
    _seed_nodes(client)
    vector = np.zeros(512, dtype=np.float32)
    vector[0] = 1.0
    kb_store.set_article_embedding("topic-铝业", vector, config.EMBED_MODEL)
    kb_store.set_node_embedding("中国铝业", vector, config.EMBED_MODEL)
    monkeypatch.setattr(kb_embed, "available", lambda: True)
    monkeypatch.setattr(kb_embed, "embed_query", lambda q: vector)
    monkeypatch.setattr(kb_ai, "is_configured", lambda: True)

    prepared = kb_ask._prepare("任意问题", scope="all")
    kinds = {item["kind"] for item in prepared["citations"]}
    assert "article" in kinds and "node" in kinds
    assert prepared["assembly"]["kinds"]["article"] >= 1
    assert prepared["assembly"]["kinds"]["node"] >= 1


def test_prepare_reports_scope_and_empty_assembly(client, monkeypatch):
    monkeypatch.setattr(kb_ai, "is_configured", lambda: True)
    prepared = kb_ask._prepare("铝业", scope="reports")
    assert prepared["ok"] is True
    assert prepared["citations"]
    assert prepared["assembly"]["scope"] == "reports"
    assert prepared["assembly"]["kinds"]["report"] == len(prepared["citations"])
    assert prepared["citations"][0]["kind"] == "report"

    empty = kb_ask._prepare("zzz-no-such-keyword", scope="reports")
    assert empty["empty"] is True
    assembly = empty["assembly"]
    assert assembly["scope"] == "reports"
    assert assembly["included"] == 0
    assert assembly["candidate_total"] >= 0
    assert assembly["omitted"] == assembly["candidate_total"]
    assert assembly["kinds"] == {"report": 0, "article": 0, "node": 0}
    assert assembly["filters"] == {}


def test_prepare_current_passes_filters_and_assembles(client, monkeypatch):
    captured: dict = {}

    def fake_search(q, **kwargs):
        captured.update(kwargs)
        return {
            "mode": "lexical",
            "items": [{
                "title": "A股市场全景分析报告",
                "path": ASHARE,
                "date": "2026-01-01",
                "category": "市场全景",
                "summary": "摘要",
                "summary_ai": "",
                "score": 1.0,
            }],
            "total": 3,
        }

    monkeypatch.setattr(kb_ai, "is_configured", lambda: True)
    monkeypatch.setattr(kb_search, "search", fake_search)
    filters = {
        "category": "市场全景",
        "series": "A股市场全景",
        "date_from": "2026-01-01",
        "date_to": "2026-01-31",
        "view": "unread",
        "tag": "A股",
        "channel": "剪藏",
    }
    prepared = kb_ask._prepare("铝业", scope="current", filters=filters)
    assert prepared["ok"] is True
    assert captured["scope"] == "reports"
    for field in ("category", "series", "date_from", "date_to", "tag", "channel"):
        assert captured[field] == filters[field]
    assert captured["view"] == "unread"
    assembly = prepared["assembly"]
    assert assembly["scope"] == "current"
    assert assembly["filters"] == filters
    assert assembly["candidate_total"] == 3
    assert assembly["included"] == 1
    assert assembly["omitted"] == 2


def test_answer_stream_events_carry_assembly(client, monkeypatch):
    monkeypatch.setattr(kb_ai, "is_configured", lambda: True)
    monkeypatch.setattr(
        kb_ai,
        "chat_stream",
        lambda system, user: iter([("delta", "结论 [1]"), ("done", {"ok": True})]),
    )
    events = list(kb_ask.answer_stream("铝业", scope="reports"))
    assert events[0][0] == "citations"
    assert events[0][1]["assembly"]["scope"] == "reports"
    assert events[0][1]["assembly"]["included"] == len(events[0][1]["citations"])

    empty_events = list(kb_ask.answer_stream("zzz-no-such-keyword", scope="reports"))
    assert empty_events and empty_events[0][0] == "empty"
    assert empty_events[0][1]["assembly"]["scope"] == "reports"


def test_ask_route_current_body_passes_scope_and_filters(client, monkeypatch):
    captured: dict = {}

    def fake_answer(question, **kwargs):
        captured.update(kwargs)
        return {"ok": True, "answer": "ok", "citations": [], "related": [], "mode": "lexical"}

    monkeypatch.setattr(kb_ai, "is_configured", lambda: True)
    monkeypatch.setattr(kb_ask, "answer", fake_answer)
    response = client.post(
        "/api/kb/ask",
        json={"question": "铝业", "scope": "current", "filters": {"category": "市场全景"}},
    )
    assert response.status_code == 200
    assert captured["scope"] == "current"
    assert captured["filters"].category == "市场全景"


# ---------- 来源片段 ----------


def test_source_report_ord_best_first_and_errors(client):
    _build_blocks(client)
    blocks = kb_trace.doc_blocks(ASHARE)["blocks"]
    target = next(block for block in blocks if (block.get("text") or "").strip())

    exact = client.get("/api/kb/source", params={"path": ASHARE, "ord": target["ord"]}).json()
    assert exact["ok"] is True
    assert exact["source"]["kind"] == "report"
    assert exact["source"]["path"] == ASHARE
    assert exact["source"]["url"].startswith("reports/")
    assert exact["block"]["ord"] == target["ord"]
    assert exact["match"] == "ord"
    assert exact["block_count"] == len(blocks)

    best = client.get("/api/kb/source", params={"path": STOCK, "q": "资产负债率"}).json()
    assert best["ok"] is True
    assert best["match"] == "best"
    assert "资产负债率" in best["block"]["text"]
    assert "ord" in best["block"]

    first = client.get("/api/kb/source", params={"path": STOCK}).json()
    assert first["ok"] is True
    assert first["match"] == "first"
    assert first["block"] and (first["block"].get("text") or "").strip()

    missing = client.get("/api/kb/source", params={"path": "20200101/nope.html"})
    assert missing.status_code == 404
    assert missing.json()["ok"] is False
    assert client.get("/api/kb/source", params={"path": ""}).status_code == 422


def test_source_article_and_node(client):
    _seed_article(client)
    article = client.get("/api/kb/source", params={"path": "article:topic-铝业"}).json()
    assert article["ok"] is True
    assert article["source"]["kind"] == "article"
    assert article["source"]["url"] == "wiki/topic-铝业"
    assert article["block"]["heading"] == "总览"
    assert "铝业行业" in article["block"]["text"]
    assert article["match"] == "summary"
    assert article["block_count"] == 1

    _seed_nodes(client)
    node = client.get("/api/kb/source", params={"path": "node:中国铝业"}).json()
    assert node["ok"] is True
    assert node["source"]["kind"] == "node"
    assert node["source"]["url"] == "wiki/中国铝业"
    assert node["block"]["text"]
    assert node["match"] == "summary"

    assert client.get("/api/kb/source", params={"path": "article:不存在"}).status_code == 404
    assert client.get("/api/kb/source", params={"path": "node:不存在"}).status_code == 404


# ---------- 召回测试 ----------


def test_recall_normal_and_empty(client):
    _build_blocks(client)
    body = client.get("/api/kb/recall", params={"q": "铝业"}).json()
    assert body["ok"] is True
    assert body["q"] == "铝业"
    assert body["mode"]
    assert isinstance(body["elapsed_ms"], int)
    assert body["total"] >= 1
    item = body["items"][0]
    for key in (
        "kind", "title", "path", "url", "date", "category", "score",
        "semantic_score", "match", "snippet", "summary", "block",
    ):
        assert key in item
    assert item["kind"] == "report"
    assert item["block"] is not None
    for key in ("ord", "kind", "heading", "text", "score", "semantic", "lexical", "match"):
        assert key in item["block"]

    missing = client.get("/api/kb/recall", params={"q": "   "})
    assert missing.status_code == 422
    assert missing.json()["ok"] is False


def test_recall_lexical_fallback_score(client, monkeypatch):
    monkeypatch.setattr(
        kb_search,
        "search",
        lambda q, **kwargs: {
            "mode": "lexical",
            "total": 1,
            "items": [
                {"kind": "report", "title": "词法来源", "path": "no/such-report.html",
                 "url": "reports/no/such-report.html", "match": "body"}
            ],
        },
    )
    body = client.get("/api/kb/recall", params={"q": "词法"}).json()
    assert body["ok"] is True
    assert body["items"][0]["score"] == 0.55
    assert body["items"][0]["block"] is None


def test_recall_limit_clamps_and_extra_kinds(client, monkeypatch):
    captured: dict = {}

    def fake_search(q, **kwargs):
        captured.update(kwargs)
        return {
            "mode": "lexical",
            "total": 2,
            "items": [
                {
                    "kind": "article",
                    "title": "文章",
                    "path": "article:a",
                    "url": "wiki/a",
                    "summary": "文章摘要",
                    "snippet": "文章片段",
                    "score": 0.7,
                    "match": "title",
                },
                {
                    "kind": "node",
                    "title": "节点",
                    "path": "node:n",
                    "url": "wiki/n",
                    "summary": "节点摘要",
                    "snippet": "节点片段",
                    "score": 0.6,
                    "match": "title",
                },
            ],
        }

    monkeypatch.setattr(kb_search, "search", fake_search)
    body = client.get("/api/kb/recall", params={"q": "铝业", "limit": 99}).json()
    assert captured["limit"] == 12
    assert body["mode"] == "lexical"
    assert [item["kind"] for item in body["items"]] == ["article", "node"]
    assert all(item["block"] is None for item in body["items"])
    assert body["items"][0]["summary"] == "文章摘要"


# ---------- 检索旧行为与新过滤 ----------


def test_search_old_behavior_and_scope(client):
    old = client.get("/api/kb/search", params={"q": "铝业"}).json()
    assert old["total"] == 1
    assert old["items"][0]["path"] == STOCK
    assert old["mode"] in ("lexical", "hybrid")

    _seed_article(client)
    wiki = client.get("/api/kb/search", params={"q": "铝业", "scope": "wiki"}).json()
    assert wiki["total"] >= 1
    assert all(item["kind"] == "article" for item in wiki["items"])

    reports = client.get("/api/kb/search", params={"q": "铝业", "scope": "reports"}).json()
    assert reports["total"] == 1
    assert reports["items"][0]["path"] == STOCK


def test_search_tag_channel_filters(client):
    client.get("/api/kb?refresh=1")
    kb_store.set_ai(
        STOCK,
        {"summary_ai": "摘要", "key_points": [], "entities": [], "tags": ["A股"]},
        model="test-model",
    )
    hit = client.get("/api/kb/search", params={"q": "铝业", "tag": "A股"}).json()
    assert hit["total"] == 1
    miss = client.get("/api/kb/search", params={"q": "铝业", "tag": "不存在"}).json()
    assert miss["total"] == 0

    doc = kb_store.create_document(
        title="铝业渠道测试",
        body="铝业渠道正文内容，用于验证 channel 过滤。",
        source="manual",
        channel="剪藏",
    )
    channel_hit = client.get("/api/kb/search", params={"q": "铝业", "channel": "剪藏"}).json()
    assert [item["path"] for item in channel_hit["items"]] == [doc["path"]]


# ---------- 块证据范围 ----------


def test_evidence_report_has_kind_url_ord_and_assembly(client):
    _build_blocks(client)
    body = client.get("/api/kb/evidence", params={"q": "半导体"}).json()
    assert body["ok"] is True
    assert body["scope"] == "all"
    assert body["mode"] == "evidence"
    row = body["evidence"][0]
    assert row["kind"] == "report"
    assert row["url"].startswith("reports/")
    assert "ord" in row
    assembly = body["assembly"]
    assert assembly["scope"] == "all"
    assert assembly["included"] == len(body["evidence"])
    assert assembly["kinds"]["report"] == len(body["evidence"])
    assert assembly["filters"] == {}


def test_evidence_wiki_graph_and_current_filter(client):
    _seed_article(client)
    wiki = client.get("/api/kb/evidence", params={"q": "铝业", "scope": "wiki"}).json()
    assert wiki["ok"] is True
    assert wiki["scope"] == "wiki"
    assert wiki["evidence"]
    assert all(row["kind"] == "article" for row in wiki["evidence"])
    assert all(row["url"].startswith("wiki/") for row in wiki["evidence"])
    assert wiki["assembly"]["kinds"]["article"] == len(wiki["evidence"])

    _seed_nodes(client)
    graph = client.get("/api/kb/evidence", params={"q": "中国铝业", "scope": "graph"}).json()
    assert graph["scope"] == "graph"
    assert graph["evidence"]
    assert all(row["kind"] == "node" for row in graph["evidence"])
    assert graph["assembly"]["kinds"]["node"] == len(graph["evidence"])

    client.get("/api/kb?refresh=1")
    _build_blocks(client)
    filtered = client.get(
        "/api/kb/evidence",
        params={"q": "半导体", "scope": "current", "category": "市场全景"},
    ).json()
    assert filtered["scope"] == "current"
    assert filtered["assembly"]["filters"] == {"category": "市场全景"}
    assert filtered["evidence"]
    assert all(row["category"] == "市场全景" for row in filtered["evidence"])
