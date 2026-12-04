"""v0.32：引用锚点、Markdown 导出、lint 新检查、矛盾配对、SSE、MCP、两段式、章节增量。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from app.services import kb_ai, kb_store, kb_wiki

# `kb_wiki.generate` 这个名字在包门面上是**函数**，所以打补丁要拿真正的子模块。
GEN = sys.modules["app.services.kb_wiki.generate"]

SERVER_DIR = Path(__file__).resolve().parent.parent


def _doc(title: str, body: str) -> str:
    """建一篇 DB 型文档并返回真实路径（路径由 kb_store 生成），同时建块索引。"""
    from app.services import kb_block

    path = kb_store.create_document(title=title, body=body, category="话题精读",
                                    source="test")["path"]
    kb_block.rebuild(path)
    return path


def _save(slug: str, body: str, sources: list[dict], quality: float = 0.8, **kwargs) -> None:
    kb_store.save_wiki_article(
        slug, title=kwargs.pop("title", slug), kind="topic", subject=slug, overview="o",
        body_md=body, source_hash=kwargs.pop("source_hash", "h1"), sources=sources,
        model="test", quality=quality, **kwargs,
    )


# ---------- P0-1：引用锚到块 ----------


def _seed_blocks(path: str, texts: list[str]) -> None:
    from app.services.kb_block import _connect

    conn = _connect()
    try:
        for index, text in enumerate(texts):
            conn.execute(
                "INSERT OR REPLACE INTO block (path, ord, kind, heading, text, chars, updated_at)"
                " VALUES (?, ?, 'p', '', ?, ?, '')",
                (path, index, text, len(text)),
            )
        conn.commit()
    finally:
        conn.close()


def test_compute_anchors_finds_block(client):
    path = _doc("锚点来源", "两融余额维持在 2.18 万亿元高位。")
    _seed_blocks(path, [
        "两融余额维持在 2.18 万亿元高位，杠杆情绪中性。",
        "半导体净流出 27 亿元，成交额 1.83 万亿。",
    ])
    anchors = kb_wiki.compute_anchors("两融余额约 2.18 万亿元[1]。", [{"path": path}])
    assert "1" in anchors
    assert anchors["1"]["path"] == path
    assert anchors["1"]["ord"] >= 0


def test_compute_anchors_skips_missing_block(client):
    anchors = kb_wiki.compute_anchors("没有对应来源[1]。", [{"path": "doc/missing.html"}])
    assert anchors == {}


# ---------- P0-2：Markdown 导出 ----------


def test_export_markdown_zip(client):
    import io
    import zipfile

    path = _doc("导出来源", "正文内容")
    _save("topic-export", "# 导出页\n\n## 小节\n\n正文 [1]。\n", [{"path": path, "title": "导出来源"}])
    data, info = kb_wiki.export_markdown_zip()
    archive = zipfile.ZipFile(io.BytesIO(data))
    names = archive.namelist()
    assert "index.md" in names and "log.md" in names
    page = archive.read("topic-export.md").decode()
    assert page.startswith("---")
    assert "type: topic" in page
    assert "slug: topic-export" in page
    assert info["pages"] >= 1


# ---------- P0-3：lint 新检查 ----------


def test_lint_reports_orphans_and_thin_pages(client):
    _save("topic-lonely", "# 孤儿\n\n## 只有一节\n\n太短。\n", [{"path": "doc/x.html", "title": "x"}])
    report = kb_wiki.lint()
    assert "topic-lonely" in report["orphans"]
    assert any(item["slug"] == "topic-lonely" for item in report["thin"])


def test_lint_reports_out_of_range_citation(client):
    _save("topic-bad-cite", "# 越界\n\n## 小节\n\n引用 [9]。\n", [{"path": "doc/x.html", "title": "x"}])
    report = kb_wiki.lint()
    assert any(item["slug"] == "topic-bad-cite" and 9 in item["citations"] for item in report["out_of_range"])


# ---------- P1-5：矛盾复核配对 ----------


def test_contradiction_pairs_share_sources(client):
    common = [{"path": f"doc/c{i}.html", "title": f"c{i}"} for i in range(3)]
    _save("topic-cmp-a", "# A\n", common)
    _save("topic-cmp-b", "# B\n", common)
    pairs = kb_wiki.contradiction_pairs(limit=5, min_shared=3)
    assert any({pair["a"]["slug"], pair["b"]["slug"]} == {"topic-cmp-a", "topic-cmp-b"} for pair in pairs)


def test_contradiction_pairs_skip_unrelated(client):
    _save("topic-sep-a", "# A\n", [{"path": "doc/a1.html", "title": "a"}])
    _save("topic-sep-b", "# B\n", [{"path": "doc/b1.html", "title": "b"}])
    pairs = kb_wiki.contradiction_pairs(limit=10, min_shared=1)
    assert all({pair["a"]["slug"], pair["b"]["slug"]} != {"topic-sep-a", "topic-sep-b"} for pair in pairs)


# ---------- P1-6：SSE 生成进度 ----------


def test_compile_stream_start_event(client, monkeypatch):
    monkeypatch.setattr(kb_wiki, "generate", lambda slug, force=False, two_stage=None: {"ok": True, "slug": slug})
    with client.stream("GET", "/api/wiki/compile/stream?slug=topic-x") as response:
        assert response.status_code == 200
        text = "".join(response.iter_text())
    assert "event: start" in text
    assert "event: done" in text


def test_compile_stream_error_event(client, monkeypatch):
    def boom(slug, force=False, two_stage=None):
        raise kb_wiki.WikiError("候选不存在")

    monkeypatch.setattr(kb_wiki, "generate", boom)
    with client.stream("GET", "/api/wiki/compile/stream?slug=nope") as response:
        text = "".join(response.iter_text())
    assert "event: error" in text
    assert "候选不存在" in text


# ---------- P2-7：MCP 工具面 ----------


def test_mcp_server_handshake_and_tools():
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "wiki_search", "arguments": {"q": "测试", "limit": 2}}},
    ]
    proc = subprocess.run(
        [sys.executable, "-m", "app.mcp_wiki"],
        input="\n".join(json.dumps(item) for item in requests) + "\n",
        capture_output=True, text=True, cwd=SERVER_DIR, timeout=60,
    )
    lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert lines[0]["result"]["serverInfo"]["name"] == "dsh-kb-wiki"
    assert [tool["name"] for tool in lines[1]["result"]["tools"]] == [
        "wiki_search", "wiki_read", "wiki_relations",
    ]
    payload = json.loads(lines[2]["result"]["content"][0]["text"])
    assert "items" in payload


# ---------- P2-8：两段式生成 ----------


def test_two_stage_generation(monkeypatch):
    replies = [
        {"title": "两段式", "overview": "总览",
         "sections": [{"heading": "小节一", "sources": [1]}, {"heading": "小节二", "sources": [2]}],
         "takeaways": ["结论"]},
        {"body": "第一段正文 [1]。"},
        {"body": "第二段正文 [2]。"},
    ]

    def fake_chat(system, prompt, max_tokens=0):
        return replies.pop(0)

    monkeypatch.setattr(kb_ai, "is_configured", lambda: True)
    monkeypatch.setattr(kb_ai, "model_label", lambda: "test-model")
    monkeypatch.setattr(kb_ai, "chat_json", fake_chat)
    monkeypatch.setattr(GEN, "_catalog", lambda exclude_slug="", limit=24: [])
    monkeypatch.setattr(GEN, "_source_rows", lambda candidate: [
        {"path": "doc/a.html", "title": "A", "date": "2026-12-01", "category": "x",
         "text": "a", "content_hash": "ha"},
        {"path": "doc/b.html", "title": "B", "date": "2026-12-01", "category": "x",
         "text": "b", "content_hash": "hb"},
        {"path": "doc/c.html", "title": "C", "date": "2026-12-01", "category": "x",
         "text": "c", "content_hash": "hc"},
    ])
    monkeypatch.setattr(GEN, "_candidate", lambda slug: {
        "slug": slug, "kind": "topic", "subject": "测试", "count": 2, "latest": "2026-12-01",
    })
    result = kb_wiki.generate_two_stage("topic-two")
    assert result["ok"] is True
    detail = kb_store.wiki_article_detail("topic-two")
    assert detail is not None
    assert "第一段正文" in detail["body_md"]
    assert "两段式" in detail["body_md"]


# ---------- P2-9：章节级增量 ----------


def test_sectional_incremental_keeps_unchanged_sections(monkeypatch, client):
    path_a = _doc("A", "A 的内容")
    path_b = _doc("B", "B 的内容")
    path_c = _doc("C", "C 的内容")
    sources = [{"path": path_a, "title": "A"}, {"path": path_b, "title": "B"},
               {"path": path_c, "title": "C"}]
    body = "# 增量\n\n## 稳定小节\n\n只引用 A [1]。\n\n## 变化小节\n\n引用 B [2]。\n"
    import hashlib

    def _hash(text: str) -> str:
        return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]

    _save("topic-inc", body, sources, source_hash="h1",
          source_hashes={path_a: _hash("A 的内容"), path_b: _hash("B 的旧内容")})

    reply = {
        "title": "增量", "overview": "总览",
        "sections": [
            {"heading": "稳定小节", "body": "模型重写的第一节 [1]。"},
            {"heading": "变化小节", "body": "新数据 [2]。"},
        ],
        "takeaways": [], "changes": [],
    }
    monkeypatch.setattr(kb_ai, "is_configured", lambda: True)
    monkeypatch.setattr(kb_ai, "model_label", lambda: "test-model")
    monkeypatch.setattr(kb_ai, "chat_json", lambda *a, **k: dict(reply))
    monkeypatch.setattr(GEN, "_catalog", lambda exclude_slug="", limit=24: [])
    monkeypatch.setattr(GEN, "_source_rows", lambda candidate: [
        {"path": path_a, "title": "A", "date": "2026-12-01", "category": "x",
         "text": "A 的内容", "content_hash": "ha"},
        {"path": path_b, "title": "B", "date": "2026-12-01", "category": "x",
         "text": "B 的新内容", "content_hash": "hb2"},
        {"path": path_c, "title": "C", "date": "2026-12-01", "category": "x",
         "text": "C 的内容", "content_hash": "hc"},
    ])
    monkeypatch.setattr(GEN, "_candidate", lambda slug: {
        "slug": slug, "kind": "topic", "subject": "增量", "count": 2, "latest": "2026-12-01",
    })
    kb_wiki.generate("topic-inc", force=True, two_stage=False)
    detail = kb_store.wiki_article_detail("topic-inc")
    assert "只引用 A [1]" in detail["body_md"]      # 来源未变 → 原文保留
    assert "新数据 [2]" in detail["body_md"]        # 来源变了 → 用模型输出
    assert detail["source_hashes"], "应记录来源指纹"
