"""检索追溯：查询 → 命中块 → 原文位置。

夹具里关掉了向量（KB_EMBED_ENABLED=0），所以这里跑的是词法兜底路径——它正是
「模型/向量不可用时不能白屏」的那条路，值得单独钉住。
"""

from __future__ import annotations


def _build_all(client) -> list[dict]:
    client.get("/api/kb?refresh=1")
    items = client.get("/api/kb", params={"limit": 10}).json()["items"]
    for item in items:
        client.post("/api/kb/trace/build", params={"path": item["path"]})
    return items


def test_trace_page_renders(client):
    response = client.get("/kb/trace")
    assert response.status_code == 200
    assert "检索结果连回原文" in response.text
    assert "trace.js" in response.text


def test_trace_search_returns_blocks(client):
    _build_all(client)
    data = client.get("/api/kb/trace", params={"q": "半导体"}).json()
    assert data["ok"] is True
    assert data["hits"], "「半导体」在夹具的 A 股报告里出现过，应当命中"
    hit = data["hits"][0]
    for key in ("path", "ord", "kind", "text", "score", "match"):
        assert key in hit
    assert "半导体" in hit["text"]
    assert data["docs"], "命中的文档要能聚成来源标签"


def test_trace_doc_returns_all_blocks(client):
    items = _build_all(client)
    path = items[0]["path"]
    data = client.get("/api/kb/trace/doc", params={"path": path}).json()
    assert data["ok"] is True
    assert data["has_blocks"] is True
    assert data["blocks"][0]["ord"] == 0
    assert data["doc"]["path"] == path


def test_trace_heading_hit_carries_context(client):
    """命中小节标题时，把标题下第一块内容一起带出来，卡片才不是光秃秃一个标题。"""
    _build_all(client)
    data = client.get("/api/kb/trace", params={"q": "AI 写作工具实测", "per_doc": 4}).json()
    headings = [hit for hit in data["hits"] if hit["kind"].startswith("h")]
    assert headings, "「AI 写作工具实测」是夹具里的小节标题，应当命中标题块"
    assert any(hit.get("context") for hit in headings)


def test_trace_natural_question_strips_noise(client):
    """长句提问先走原句，两路都空时剥掉问句空转词再召回（「…是多少」→「…」）。"""
    _build_all(client)
    data = client.get("/api/kb/trace", params={"q": "上证指数是多少"}).json()
    assert data["ok"] is True
    assert data["hits"], "剥掉「是多少」之后应当命中正文里的上证指数"
    assert "core" in (data["mode"] or "")


def test_trace_empty_query_422(client):
    response = client.get("/api/kb/trace", params={"q": "   "})
    assert response.status_code == 422
    assert response.json()["ok"] is False


def test_trace_doc_missing_404(client):
    response = client.get("/api/kb/trace/doc", params={"path": "20200101/nope.html"})
    assert response.status_code == 404


def test_trace_graph_focus_uses_hit_documents(client):
    _build_all(client)
    data = client.get("/api/kb/trace/graph", params={"q": "半导体"}).json()
    assert data["ok"] is True
    assert data["paths"], "点亮图谱先要知道命中了哪几篇"
    assert isinstance(data["nodes"], list)


def test_graph_canvas_accepts_query(client):
    _build_all(client)
    response = client.get("/kb/graph/canvas", params={"q": "半导体"})
    assert response.status_code == 200
    assert "__KB_LIT__" in response.text
