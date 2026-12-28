"""LLM Wiki v3：原文输入 / 回验 / 事实有效期 / 缺口与冲突 / 来源笔记 / 账本 / 查询评估 / 出现位置锚点。"""

from __future__ import annotations

import importlib

import pytest

from app import config
from app.api.routes import wiki_sections
from app.services import kb_ai, kb_block, kb_store, kb_wiki
from app.services.kb_wiki import runs as RUNS
from app.services.kb_wiki import sources as SOURCES

CAND = importlib.import_module("app.services.kb_wiki.candidates")


def _doc(title: str, body: str) -> str:
    path = kb_store.create_document(
        title=title, body=body, category="话题精读", source="test"
    )["path"]
    kb_block.rebuild(path)
    return path


def _seed_blocks(path: str, texts: list[str]) -> None:
    conn = kb_block._connect()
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


def _save(slug: str, body: str, sources: list[dict], *, quality: float = 0.8) -> None:
    kb_store.save_wiki_article(
        slug,
        title=slug,
        kind="topic",
        subject=slug,
        overview="概述",
        body_md=body,
        source_hash="h-v3",
        sources=sources,
        model="test",
        quality=quality,
        takeaways=1,
    )


def _enable_ai(monkeypatch, reply):
    monkeypatch.setattr(kb_ai, "is_configured", lambda: True)
    monkeypatch.setattr(kb_ai, "model_label", lambda: "test-model · dsh-agent")
    calls = []

    def fake(system, user, max_tokens=None):
        calls.append({"system": system, "user": user, "max_tokens": max_tokens})
        return reply(calls) if callable(reply) else reply

    monkeypatch.setattr(kb_ai, "chat_json", fake)
    return calls


def test_source_text_prefers_report_blocks_over_900_char_summary(client):
    client.get("/api/kb")
    path = "20260101/a-share-report.html"
    kb_block.rebuild(path)
    text = SOURCES.source_text(path, "上证指数 成交额", budget=1200)
    assert "上证指数上涨0.86%报3612.44点" in text
    assert "两市成交额1.42万亿元" in text


def test_candidates_source_rows_use_report_text_not_just_summary(client):
    client.get("/api/kb")
    for path in (
        "20260101/a-share-report.html",
        "20260115/xhs-note.html",
        "20251231/stock-601800.html",
    ):
        kb_block.rebuild(path)
        kb_store.set_ai(
            path,
            {
                "summary_ai": "很短摘要",
                "key_points": ["要点"],
                "entities": [{"name": "上证指数", "type": "指数"}],
                "tags": ["共现主题"],
            },
            model="test",
        )
    rows = CAND._source_rows(
        {"slug": "entity-上证指数", "kind": "entity", "subject": "上证指数"}
    )
    assert rows
    assert any("上证指数上涨0.86%" in row["text"] for row in rows)


def test_facts_supersede_and_same_date_conflict(client):
    sources = [
        {"path": "doc/a.html", "title": "A", "date": "2026-12-01"},
        {"path": "doc/b.html", "title": "B", "date": "2026-12-02"},
    ]
    kb_wiki.save_facts(
        "topic-fact",
        [{"claim": "两融余额", "value": "2.1", "unit": "万亿", "basis": "期末",
          "period": "日", "source": 1, "as_of": "2026-12-01"}],
        sources,
    )
    active = kb_wiki.facts_for("topic-fact")
    assert active[0]["value"] == "2.1"

    kb_wiki.save_facts(
        "topic-fact",
        [{"claim": "两融余额", "value": "2.2", "unit": "万亿", "basis": "期末",
          "period": "日", "source": 2, "as_of": "2026-12-02"}],
        sources,
    )
    active = kb_wiki.facts_for("topic-fact")
    assert [row["value"] for row in active if row["status"] == "active"] == ["2.2"]
    history = kb_wiki.facts_for("topic-fact", include_history=True)
    superseded = [row for row in history if row["status"] == "superseded"]
    assert superseded and superseded[0]["valid_to"] == "2026-12-02"
    assert "2.2" in " ".join(kb_wiki.current_picture("topic-fact"))

    kb_wiki.save_facts(
        "topic-fact",
        [{"claim": "两融余额", "value": "2.3", "unit": "万亿", "basis": "期末",
          "period": "日", "source": 2, "as_of": "2026-12-02"}],
        sources,
    )
    conflicts = kb_wiki.list_conflicts("topic-fact")
    assert conflicts and "2.2" in " ".join(
        [conflicts[0]["claim_a"], conflicts[0]["claim_b"]]
    )
    assert kb_wiki.current_picture("topic-fact") == []


def test_questions_resolve_conflicts_and_escalations(client, monkeypatch):
    _save("topic-q", "# Q\n\n## 小节\n\n正文 [1]。\n",
          [{"path": "doc/q.html", "title": "Q", "date": "2026-12-01"}])
    sources = [{"path": "doc/q.html", "title": "Q", "date": "2026-12-01"}]
    kb_wiki.save_questions("topic-q", ["缺口一", {"question": "缺口二", "source": 1}], sources)
    kb_wiki.save_questions("topic-q", ["缺口一"], sources)
    assert len(kb_wiki.list_questions("topic-q")) == 2

    kb_wiki.save_conflicts(
        "topic-q",
        [{"topic": "估值", "claim_a": "偏贵", "claim_b": "便宜",
          "source_a": 1, "source_b": 2, "evidence": "两篇口径不同"}],
        sources + [{"path": "doc/q2.html", "title": "Q2"}],
    )
    assert kb_wiki.list_conflicts("topic-q")
    escalations = kb_wiki.escalations(limit=20)
    assert escalations["counts"]["conflicts"] == 1
    assert escalations["counts"]["questions"] == 2

    _enable_ai(monkeypatch, {
        "status": "resolved", "answer": "已有依据可回答", "sources": ["topic-q"],
    })
    resolved = kb_wiki.resolve_questions(limit=1, slug="topic-q")
    assert resolved["ok"] is True
    assert resolved["resolved"] == 1
    rows = kb_wiki.list_questions("topic-q", statuses=("resolved",))
    assert rows and rows[0]["answer"] == "已有依据可回答"
    assert rows[0]["answer_sources"] == ["topic-q"]


def test_verify_applies_patch_saves_facts_questions_conflicts_and_versions(client, monkeypatch):
    path = _doc("回验来源", "两融余额 2.18 万亿元；半导体净流出 27 亿元。")
    _seed_blocks(path, [
        "两融余额维持在 2.18 万亿元高位，杠杆情绪中性。",
        "半导体净流出 27 亿元，成交额 1.83 万亿。",
    ])
    sources = [{"path": path, "title": "回验来源", "date": "2026-12-01"}]
    _save("topic-verify", "# 标题\n\n## 小节一\n\n旧结论 [1]。\n", sources, quality=0.5)
    _enable_ai(monkeypatch, {
        "verdict": "needs_fix",
        "summary": "修正了一处旧结论",
        "patches": [{"heading": "小节一", "body": "新结论 [1]。"}],
        "facts": [{"claim": "两融余额", "value": "2.18", "unit": "万亿",
                   "source": 1, "as_of": "2026-12-01"}],
        "questions": ["半导体资金的持续性？"],
        "conflicts": [{"topic": "成交额", "claim_a": "1.83 万亿", "claim_b": "1.42 万亿",
                       "source_a": 1, "source_b": 1, "evidence": "两段口径不同"}],
    })
    result = kb_wiki.verify_article("topic-verify")
    assert result["ok"] is True and result["changed"] is True
    detail = kb_wiki.article_detail("topic-verify")
    assert "新结论 [1]" in detail["body_md"]
    assert detail["facts"] and detail["facts"][0]["value"] == "2.18"
    assert detail["questions"] and detail["conflicts"]
    assert detail["verification"]["summary"] == "修正了一处旧结论"
    assert kb_store.wiki_article_versions("topic-verify")

    again = kb_wiki.verify_article("topic-verify")
    assert again["skipped"] is True


def test_source_note_build_merge_and_organize(client, monkeypatch):
    path = _doc("笔记来源", "公司 2026Q3 收入 100 亿元，同比 +20%。")
    _seed_blocks(path, ["公司 2026Q3 收入 100 亿元，同比 +20%。"])
    sources = [{"path": path, "title": "笔记来源", "date": "2026-12-01"}]
    _save("topic-note", "# 笔记\n\n## 小节\n\n收入见 [1]。\n", sources)
    _enable_ai(monkeypatch, {
        "summary": "2026Q3 收入数据",
        "facts": [{"claim": "2026Q3 收入", "value": "100", "unit": "亿元",
                   "basis": "公司口径", "period": "2026Q3", "as_of": "2026-12-01"}],
        "questions": ["毛利率是多少？"],
        "relations": [],
    })
    from app.services.kb_wiki import notes as NOTES

    note = NOTES.build_note(path)
    assert note["ok"] is True and note["facts"] == 1
    assert kb_wiki.notes_for([path])[path]["summary"] == "2026Q3 收入数据"
    merged = kb_wiki.merge_notes("topic-note")
    assert merged["ok"] is True and merged["facts"] == 1
    assert kb_wiki.facts_for("topic-note")[0]["basis"] == "公司口径"
    assert kb_wiki.list_questions("topic-note")


def test_run_ledger_budget_and_stage_model_override(client, monkeypatch):
    monkeypatch.setattr(config, "WIKI_MODELS", {"ask": {"provider": "p", "model": "m"}})
    assert RUNS.resolve_stage_model("ask") == ("p", "m")
    with kb_ai.model_override("p", "m"):
        assert kb_ai._effective_selection() == {"provider": "p", "model": "m"}

    _enable_ai(monkeypatch, {"ok": True})
    run = RUNS.start("test-run", article_slug="topic-run")
    data = RUNS.chat_json(run, "ask", "system", "user", max_tokens=100)
    assert data == {"ok": True}
    assert run["spent_input"] > 0 and run["spent_output"] > 0
    RUNS.finish(run, "done", detail={"ok": True})
    rows = RUNS.list_runs(limit=10, kind="test-run")
    assert rows and rows[0]["state"] == "done"

    tiny = RUNS.start("tiny", budget_tokens=5)
    with pytest.raises(RUNS.BudgetExceeded):
        RUNS.chat_json(tiny, "ask", "很长很长很长的 system" * 10, "很长的 user" * 10, max_tokens=100)
    RUNS.finish(tiny, "budget_exceeded", error="budget")
    assert RUNS.list_runs(limit=10, kind="tiny")[0]["state"] == "budget_exceeded"


def test_wiki_only_ask_validates_citations_and_includes_conflicts(client, monkeypatch):
    path = _doc("问答来源", "上证指数 12 月 25 日收 3557.74 点。")
    sources = [{"path": path, "title": "问答来源", "date": "2026-12-25"}]
    _save("topic-ask", "# 问答\n\n## 小节\n\n上证指数收 3557.74 点 [1]。\n", sources)
    kb_wiki.save_facts(
        "topic-ask",
        [{"claim": "上证指数收盘", "value": "3557.74", "unit": "点",
          "source": 1, "as_of": "2026-12-25"}],
        sources,
    )
    kb_wiki.save_conflicts(
        "topic-ask",
        [{"topic": "成交额", "claim_a": "1.2 万亿", "claim_b": "1.3 万亿",
          "source_a": 1, "source_b": 1, "evidence": "口径不同"}],
        sources,
    )
    kb_wiki.save_questions("topic-ask", ["成交额口径是什么？"], sources)
    calls = _enable_ai(
        monkeypatch,
        {"answer": "上证指数收 3557.74 点，见 [[topic-ask]]；另有 [[missing-slug]]。",
         "used": ["topic-ask"]},
    )
    result = kb_wiki.ask_wiki("上证指数十二月二十五日收盘多少？", limit=3)
    assert result["ok"] is True
    slug = result["citations"][0]["slug"]
    assert slug == "topic-ask"
    assert "missing-slug" in result["dangling"]
    prompt = calls[0]["user"]
    assert "当前活跃事实" in prompt and "未解决冲突" in prompt and "未决问题" in prompt
    assert "3557.74" in prompt


def test_wiki_eval_ab_report(client, monkeypatch):
    from app.services import kb_ask
    from app.services.kb_wiki import ask as ASK

    monkeypatch.setattr(
        ASK, "ask",
        lambda question, limit=6, budget_tokens=None: {
            "ok": True, "answer": "wiki 答案", "citations": [{"slug": "topic-x"}],
            "dangling": [], "tokens": 12,
        },
    )
    monkeypatch.setattr(
        kb_ask, "answer",
        lambda question, scope="reports": {
            "ok": True, "answer": "raw 答案更详细", "citations": [{"n": 1}, {"n": 2}],
        },
    )
    report = kb_wiki.evaluate_wiki(["问题一"])
    assert report["ok"] is True and report["compared"] == 1
    assert report["summary"]["wiki_tokens"] == 12
    assert report["summary"]["wiki_avg_citations"] == 1
    assert report["summary"]["baseline_avg_citations"] == 2


def test_occurrence_anchors_point_to_different_blocks(client):
    path = _doc("锚点来源", "两融余额与半导体资金流。")
    _seed_blocks(path, [
        "两融余额维持在 2.18 万亿元高位，杠杆情绪中性。",
        "半导体净流出 27 亿元，成交额 1.83 万亿。",
    ])
    body = "两融余额约 2.18 万亿元[1]。半导体净流出 27 亿元[1]。"
    anchors = kb_wiki.compute_anchors(body, [{"path": path}])
    occurrences = anchors.get("_occurrences")
    assert occurrences and len(occurrences) == 2
    assert occurrences[0]["ord"] != occurrences[1]["ord"]
    html = wiki_sections.link_citations("<p>两融[1]。半导体[1]。</p>", anchors, "/kb")
    assert 'data-ord="0"' in html and 'data-ord="1"' in html


def test_wiki_v3_api_and_pages(client, monkeypatch):
    path = _doc("接口来源", "上证指数收 3557.74 点。")
    sources = [{"path": path, "title": "接口来源", "date": "2026-12-25"}]
    _save("topic-api", "# 接口\n\n## 小节\n\n收 3557.74 点 [1]。\n", sources)
    _enable_ai(monkeypatch, {
        "verdict": "ok", "summary": "无问题", "patches": [],
        "facts": [{"claim": "收盘", "value": "3557.74", "source": 1, "as_of": "2026-12-25"}],
        "questions": [], "conflicts": [],
    })
    resp = client.post("/api/wiki/verify", json={"slug": "topic-api"})
    assert resp.status_code == 200 and resp.json()["ok"] is True
    facts = client.get("/api/wiki/facts/topic-api").json()
    assert facts["facts"] and facts["verification"]
    assert client.get("/api/wiki/escalations").json()["ok"] is True
    assert client.get("/api/wiki/runs").json()["items"]
    assert client.get("/wiki/escalations").status_code == 200
    assert "待处理" in client.get("/wiki/escalations").text
    article_html = client.get("/wiki/topic-api").text
    assert "当前活跃事实" in article_html and "回验当前词条" in article_html
    assert client.get("/wiki/escalations.md").status_code == 200
