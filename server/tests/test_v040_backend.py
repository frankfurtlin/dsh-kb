"""v0.40 后端契约：问答轨迹/引用校验/无证据/缓存/问答卡/多轮、召回测试、编译、跨视图、审计。"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

from app import config
from app.services import (
    kb_ai,
    kb_ask,
    kb_block,
    kb_graph,
    kb_index,
    kb_search,
    kb_store,
    kb_trace,
    kb_wiki,
)

STOCK = "20251231/stock-601800.html"
ASHARE = "20260101/a-share-report.html"
XHS = "20260115/xhs-note.html"


def _sync(client):
    client.get("/api/kb?refresh=1")


def _configure_ai(monkeypatch, answer="结论 [1]", calls=None):
    monkeypatch.setattr(kb_ai, "is_configured", lambda: True)
    monkeypatch.setattr(kb_ai, "model_label", lambda: "test-model")

    def fake_chat_json(system, user):
        if calls is not None:
            calls.append(user)
        if callable(answer):
            return {"answer": answer(user)}
        return {"answer": answer}

    monkeypatch.setattr(kb_ai, "chat_json", fake_chat_json)


def _sse_events(text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for frame in text.split("\n\n"):
        kind = ""
        data = ""
        for line in frame.splitlines():
            if line.startswith("event: "):
                kind = line[7:].strip()
            elif line.startswith("data: "):
                data += line[6:]
        if kind and data:
            events.append((kind, json.loads(data)))
    return events


def _seed_graph(client) -> None:
    client.get("/api/kb?refresh=1")
    for path in (ASHARE, STOCK):
        kb_store.set_ai(
            path,
            {
                "summary_ai": "合成摘要",
                "key_points": ["要点"],
                "entities": [{"name": "中国铝业", "type": "公司"}],
                "tags": ["A股"],
            },
            model="test-model",
        )
    kb_graph.build(force=True)


# ---------- 问答轨迹 / 引用校验 / 无证据 ----------


def test_ask_returns_trace_citation_check_and_turn(client, monkeypatch):
    _sync(client)
    _configure_ai(monkeypatch, answer="结论 [1]；越界 [9]；无引用")
    response = client.post(
        "/api/kb/ask",
        json={"question": "A股市场", "scope": "reports", "session_id": "s-1"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["cached"] is False and body["cache_kind"] == ""
    assert body["session_id"] == "s-1" and body["empty_reason"] == ""
    assert body["trace"]["source"] == "model"
    steps = body["trace"]["steps"]
    assert len(steps) >= 4
    assert [step["label"] for step in steps[:4]] == ["问题解析", "证据检索", "证据装配", "引用校验"]
    assert all(step["detail"] for step in steps)
    assert "范围" in steps[0]["detail"] and "追问" in steps[0]["detail"]
    assert "模式" in steps[1]["detail"] and "候选" in steps[1]["detail"]
    assert "纳入" in steps[2]["detail"] and "来源" in steps[2]["detail"]
    assert body["citation_check"]["cited"] == [1, 9]
    assert body["citation_check"]["invalid"] == [9]
    assert body["trace"]["citation_check"] == body["citation_check"]
    assert isinstance(body["turn_id"], int)

    events = client.get("/api/kb/events", params={"kind": "qa_ask", "limit": 5}).json()["events"]
    assert events and events[0]["path"] == ""
    payload = events[0]["payload"]
    assert payload["cached"] is False and payload["turn_id"] == body["turn_id"]
    assert payload["scope"] == "reports" and payload["mode"] == body["mode"]
    assert payload["citations"] == len(body["citations"])
    assert payload["question"] == "A股市场" and payload["empty"] is False


def test_ask_empty_has_reason_trace_and_turn(client, monkeypatch):
    _sync(client)
    _configure_ai(monkeypatch)
    body = client.post(
        "/api/kb/ask",
        json={"question": "zzz-no-such-keyword", "scope": "reports", "session_id": "empty-1"},
    ).json()
    assert body["ok"] is True and body["empty"] is True
    assert body["empty_reason"] == "no_evidence"
    assert body["citation_check"] == {"cited": [], "invalid": []}
    assert body["trace"]["empty"] is True
    assert body["trace"]["source"] == "empty"
    assert "证据不足，未生成结论" in body["trace"]["steps"][3]["detail"]
    assert isinstance(body["turn_id"], int)
    turns = client.get("/api/kb/qa/turns", params={"session_id": "empty-1"}).json()["turns"]
    assert len(turns) == 1 and turns[0]["empty_reason"] == "no_evidence"
    assert turns[0]["model"] == ""


def test_ask_without_session_keeps_old_behavior(client, monkeypatch):
    _sync(client)
    _configure_ai(monkeypatch, answer="结论 [1]")
    body = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports"}
    ).json()
    assert body["ok"] is True and body["session_id"] == "" and body["turn_id"] is None
    assert body["cached"] is False
    assert body["trace"]["source"] == "model"
    # 没有 session_id 不保存轮次，也不写自动缓存
    conn = kb_store.connect()
    try:
        assert conn.execute("SELECT COUNT(*) FROM qa_turn").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM qa_card").fetchone()[0] == 0
    finally:
        conn.close()


def test_ask_replace_turn_updates_in_place_and_resets_feedback(client, monkeypatch):
    _sync(client)
    calls = []
    _configure_ai(monkeypatch, answer=lambda user: f"答案{len(calls)} [1]", calls=calls)
    first = client.post(
        "/api/kb/ask",
        json={"question": "A股市场", "scope": "reports", "session_id": "rep-1"},
    ).json()
    turn_id = first["turn_id"]
    assert isinstance(turn_id, int) and len(calls) == 1
    conn = kb_store.connect()
    try:
        conn.execute(
            "UPDATE qa_turn SET feedback = 1, created_at = ? WHERE id = ?",
            ("2020-01-01T00:00:00", turn_id),
        )
        conn.commit()
    finally:
        conn.close()

    second = client.post(
        "/api/kb/ask",
        json={
            "question": "A股市场",
            "scope": "reports",
            "session_id": "rep-1",
            "refresh": True,
            "replace_turn_id": turn_id,
        },
    ).json()
    assert second["turn_id"] == turn_id and second["cached"] is False
    assert second["answer"] == "答案2 [1]"
    turns = client.get("/api/kb/qa/turns", params={"session_id": "rep-1"}).json()["turns"]
    assert len(turns) == 1
    assert turns[0]["id"] == turn_id
    assert turns[0]["created_at"] == "2020-01-01T00:00:00"
    assert turns[0]["feedback"] == 0
    assert turns[0]["answer"] == "答案2 [1]"
    events = client.get("/api/kb/events", params={"kind": "qa_ask", "limit": 5}).json()["events"]
    assert events[0]["payload"]["replaced"] is True
    assert events[0]["payload"]["turn_id"] == turn_id

    # 不属于当前 session 的 turn 不覆盖，退回新增一行。
    other = client.post(
        "/api/kb/ask",
        json={
            "question": "A股市场",
            "scope": "reports",
            "session_id": "rep-2",
            "refresh": True,
            "replace_turn_id": turn_id,
        },
    ).json()
    assert isinstance(other["turn_id"], int) and other["turn_id"] != turn_id
    original = client.get("/api/kb/qa/turns", params={"session_id": "rep-1"}).json()["turns"]
    assert len(original) == 1 and original[0]["answer"] == "答案2 [1]"
    other_turns = client.get("/api/kb/qa/turns", params={"session_id": "rep-2"}).json()["turns"]
    assert len(other_turns) == 1 and other_turns[0]["id"] == other["turn_id"]

    # 不存在的 turn 退回新增；没有 session_id 时保持旧行为不保存/不替换。
    missing = client.post(
        "/api/kb/ask",
        json={
            "question": "A股市场",
            "scope": "reports",
            "session_id": "rep-3",
            "refresh": True,
            "replace_turn_id": 999999,
        },
    ).json()
    assert isinstance(missing["turn_id"], int) and missing["turn_id"] != turn_id
    no_session = client.post(
        "/api/kb/ask",
        json={
            "question": "A股市场",
            "scope": "reports",
            "refresh": True,
            "replace_turn_id": turn_id,
        },
    ).json()
    assert no_session["turn_id"] is None
    original = client.get("/api/kb/qa/turns", params={"session_id": "rep-1"}).json()["turns"]
    assert len(original) == 1 and original[0]["answer"] == "答案2 [1]"


def test_ask_replace_turn_stream_and_empty_paths(client, monkeypatch):
    _sync(client)
    calls = []
    _configure_ai(monkeypatch, answer="非流式答案 [1]", calls=calls)
    stream_calls = []

    def fake_stream(system, user):
        stream_calls.append(user)
        yield ("delta", f"流式答案{len(stream_calls)} [1]")
        yield ("done", {"ok": True})

    monkeypatch.setattr(kb_ai, "chat_stream", fake_stream)
    first = _sse_events(client.post(
        "/api/kb/ask/stream",
        json={"question": "A股市场", "scope": "reports", "session_id": "stream-rep"},
    ).text)
    turn_id = first[-1][1]["turn_id"]
    assert isinstance(turn_id, int) and first[-1][1]["answer"] == "流式答案1 [1]"
    second = _sse_events(client.post(
        "/api/kb/ask/stream",
        json={
            "question": "A股市场",
            "scope": "reports",
            "session_id": "stream-rep",
            "refresh": True,
            "replace_turn_id": turn_id,
        },
    ).text)
    assert second[-1][1]["turn_id"] == turn_id
    assert second[-1][1]["answer"] == "流式答案2 [1]"
    turns = client.get("/api/kb/qa/turns", params={"session_id": "stream-rep"}).json()["turns"]
    assert len(turns) == 1 and turns[0]["id"] == turn_id

    empty_stream = _sse_events(client.post(
        "/api/kb/ask/stream",
        json={
            "question": "zzz-no-such-keyword",
            "scope": "reports",
            "session_id": "stream-rep",
            "refresh": True,
            "replace_turn_id": turn_id,
        },
    ).text)
    assert empty_stream[-1][0] == "empty"
    empty_payload = empty_stream[-1][1]
    assert empty_payload["turn_id"] == turn_id
    assert empty_payload["trace"]["source"] == "empty"
    turns = client.get("/api/kb/qa/turns", params={"session_id": "stream-rep"}).json()["turns"]
    assert len(turns) == 1 and turns[0]["empty_reason"] == "no_evidence"

    # 非流式空证据路径同样原位替换。
    empty_plain = client.post(
        "/api/kb/ask",
        json={
            "question": "zzz-no-such-keyword",
            "scope": "reports",
            "session_id": "stream-rep",
            "refresh": True,
            "replace_turn_id": turn_id,
        },
    ).json()
    assert empty_plain["empty"] is True and empty_plain["turn_id"] == turn_id
    assert empty_plain["trace"]["source"] == "empty"
    turns = client.get("/api/kb/qa/turns", params={"session_id": "stream-rep"}).json()["turns"]
    assert len(turns) == 1


# ---------- 流式问答事件 ----------


def test_ask_stream_done_carries_trace_and_turn(client, monkeypatch):
    _sync(client)
    monkeypatch.setattr(kb_ai, "is_configured", lambda: True)
    monkeypatch.setattr(kb_ai, "model_label", lambda: "test-model")
    monkeypatch.setattr(
        kb_ai,
        "chat_stream",
        lambda system, user: iter([("delta", "结论 [1]"), ("done", {"ok": True})]),
    )
    response = client.post(
        "/api/kb/ask/stream",
        json={"question": "A股市场", "scope": "reports", "session_id": "st-1"},
    )
    assert response.status_code == 200
    events = _sse_events(response.text)
    kinds = [kind for kind, _ in events]
    assert kinds[0] == "citations" and kinds[-1] == "done"
    citations = events[0][1]
    assert citations["cached"] is False and citations["cache_kind"] == ""
    assert len(citations["trace"]["steps"]) == 3
    done = events[-1][1]
    assert done["answer"] == "结论 [1]"
    assert done["citation_check"]["cited"] == [1]
    assert done["trace"]["source"] == "model"
    assert len(done["trace"]["steps"]) == 4
    assert isinstance(done["turn_id"], int)
    assert done["session_id"] == "st-1" and done["model"] == "test-model"
    turns = client.get("/api/kb/qa/turns", params={"session_id": "st-1"}).json()["turns"]
    assert len(turns) == 1 and turns[0]["id"] == done["turn_id"]
    assert turns[0]["cached"] is False and turns[0]["answer"] == "结论 [1]"


def test_ask_stream_cache_hit_events(client, monkeypatch):
    _sync(client)
    calls = []
    _configure_ai(monkeypatch, answer="模型答案 [1]", calls=calls)
    first = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "sc-1"}
    ).json()
    assert first["cached"] is False and len(calls) == 1
    response = client.post(
        "/api/kb/ask/stream",
        json={"question": "A股市场", "scope": "reports", "session_id": "sc-2"},
    )
    events = _sse_events(response.text)
    assert [kind for kind, _ in events] == ["citations", "done"]
    citations, done = events[0][1], events[1][1]
    assert citations["cached"] is True and citations["cache_kind"] == "cache"
    assert citations["trace"]["source"] == "cache"
    assert len(citations["trace"]["steps"]) == 4
    assert done["answer"] == "模型答案 [1]"
    assert done["cached"] is True and done["cache_kind"] == "cache"
    assert done["model"] == "" and citations["model"] == ""
    assert done["session_id"] == "sc-2" and isinstance(done["turn_id"], int)
    assert done["citation_check"] == first["citation_check"]
    assert len(calls) == 1


def test_ask_replace_turn_cache_hit_updates_in_place(client, monkeypatch):
    _sync(client)
    calls = []
    _configure_ai(monkeypatch, answer="模型答案 [1]", calls=calls)
    first = client.post(
        "/api/kb/ask",
        json={"question": "A股市场", "scope": "reports", "session_id": "cache-rep"},
    ).json()
    turn_id = first["turn_id"]
    assert isinstance(turn_id, int) and len(calls) == 1
    faq = client.post(
        "/api/kb/qa/cards",
        json={
            "question": "A股市场",
            "answer": "FAQ 答案 [1]",
            "scope": "reports",
            "citations": [
                {
                    "n": 1,
                    "title": "A股市场全景分析报告",
                    "path": ASHARE,
                    "kind": "report",
                }
            ],
            "assembly": {"scope": "reports", "mode": "lexical"},
        },
    ).json()
    assert faq["ok"] is True
    hit = client.post(
        "/api/kb/ask",
        json={
            "question": "A股市场",
            "scope": "reports",
            "session_id": "cache-rep",
            "replace_turn_id": turn_id,
        },
    ).json()
    assert hit["cached"] is True and hit["cache_kind"] == "qa_card"
    assert hit["turn_id"] == turn_id and hit["answer"] == "FAQ 答案 [1]"
    assert hit["model"] == ""
    assert len(calls) == 1
    turns = client.get(
        "/api/kb/qa/turns", params={"session_id": "cache-rep"}
    ).json()["turns"]
    assert len(turns) == 1
    assert turns[0]["id"] == turn_id
    assert turns[0]["cached"] is True and turns[0]["cache_kind"] == "qa_card"
    assert turns[0]["model"] == ""


# ---------- 自动缓存 / FAQ 优先 / refresh / 指纹失效 ----------


def test_ask_cache_refresh_and_faq_priority(client, monkeypatch):
    _sync(client)
    calls = []
    _configure_ai(monkeypatch, answer="模型答案 [1]", calls=calls)
    first = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "c-1"}
    ).json()
    assert first["cached"] is False and len(calls) == 1
    cached = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "c-2"}
    ).json()
    assert cached["cached"] is True and cached["cache_kind"] == "cache"
    assert cached["trace"]["source"] == "cache"
    assert cached["answer"] == first["answer"]
    assert len(calls) == 1
    assert isinstance(cached["turn_id"], int)

    refreshed = client.post(
        "/api/kb/ask",
        json={"question": "A股市场", "scope": "reports", "session_id": "c-3", "refresh": True},
    ).json()
    assert refreshed["cached"] is False and refreshed["cache_kind"] == ""
    assert len(calls) == 2

    faq = client.post(
        "/api/kb/qa/cards",
        json={"question": "A股市场", "answer": "人工 FAQ 答案", "scope": "reports"},
    ).json()
    assert faq["ok"] is True and faq["kind"] == "faq"
    third = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "c-4"}
    ).json()
    assert third["cached"] is True and third["cache_kind"] == "qa_card"
    assert third["trace"]["source"] == "qa_card"
    assert third["answer"] == "人工 FAQ 答案"
    assert len(calls) == 2

    refreshed_again = client.post(
        "/api/kb/ask",
        json={"question": "A股市场", "scope": "reports", "session_id": "c-5", "refresh": True},
    ).json()
    assert refreshed_again["cached"] is False and len(calls) == 3
    cards = client.get("/api/kb/qa/cards").json()
    faq_items = [item for item in cards["items"] if item["question"] == "A股市场"]
    assert faq_items and faq_items[0]["answer"] == "人工 FAQ 答案"
    assert cards["stats"]["faq"] >= 1 and cards["stats"]["cache"] >= 1
    # FAQ 命中写进轮次与审计
    turns = client.get("/api/kb/qa/turns", params={"session_id": "c-4"}).json()["turns"]
    assert turns[0]["cached"] is True and turns[0]["cache_kind"] == "qa_card"
    events = client.get("/api/kb/events", params={"kind": "qa_ask", "limit": 20}).json()["events"]
    kinds = {item["payload"].get("cache_kind") for item in events}
    assert "qa_card" in kinds and "cache" in kinds


def test_cache_and_faq_stale_after_knowledge_change(client, monkeypatch):
    _sync(client)
    calls = []
    _configure_ai(monkeypatch, answer="模型答案 [1]", calls=calls)
    client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "k-1"}
    )
    client.post(
        "/api/kb/qa/cards",
        json={"question": "A股市场", "answer": "人工 FAQ 答案", "scope": "reports"},
    )
    hit = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "k-2"}
    ).json()
    assert hit["cache_kind"] == "qa_card"
    before = client.get("/api/kb/qa/cards").json()
    assert before["items"][0]["stale"] is False
    assert before["stats"]["fresh_cache"] == before["stats"]["cache"]
    assert before["stats"]["fresh_cache"] >= 1

    # 已读 / 收藏只是状态，不是知识内容：不应让问答卡或缓存失效。
    client.post("/api/kb/state", json={"path": ASHARE, "read": True})
    state_only = client.get("/api/kb/qa/cards").json()
    assert state_only["items"][0]["stale"] is False
    assert state_only["stats"]["fresh_cache"] == state_only["stats"]["cache"]
    still_hit = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "k-2b"}
    ).json()
    assert still_hit["cached"] is True and still_hit["cache_kind"] == "qa_card"
    assert len(calls) == 1

    # 真正改动知识内容（AI 摘要 / 版本）才让指纹变化。
    kb_store.set_ai(
        ASHARE,
        {
            "summary_ai": "知识内容已变化的摘要",
            "key_points": ["变化"],
            "entities": [{"name": "中国铝业", "type": "公司"}],
            "tags": ["A股"],
        },
        model="test-model",
    )
    after = client.get("/api/kb/qa/cards").json()
    assert after["items"][0]["stale"] is True
    assert after["stats"]["fresh_cache"] == 0
    miss = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "k-3"}
    ).json()
    assert miss["cached"] is False and miss["cache_kind"] == ""
    assert len(calls) == 2
    refreshed = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "k-4"}
    ).json()
    assert refreshed["cached"] is True and refreshed["cache_kind"] == "cache"


def test_cache_hit_calls_sync_before_lookup(client, monkeypatch):
    _sync(client)
    _configure_ai(monkeypatch, answer="模型答案 [1]")
    client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "sync-1"}
    )
    calls = []

    def fake_sync(force=False):
        calls.append(force)
        return {"indexed": 0, "removed": 0, "total": 3, "scan_total": 3, "synced_at": ""}

    monkeypatch.setattr(kb_store, "sync", fake_sync)
    hit = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "sync-2"}
    ).json()
    assert hit["cached"] is True and hit["cache_kind"] == "cache"
    assert hit["model"] == ""
    assert calls == [True]

    calls.clear()
    stream = _sse_events(client.post(
        "/api/kb/ask/stream",
        json={"question": "A股市场", "scope": "reports", "session_id": "sync-3"},
    ).text)
    assert stream[-1][1]["cached"] is True
    assert calls == [True]


def test_new_report_on_disk_is_synced_before_cache_lookup(client, monkeypatch):
    _sync(client)
    calls = []
    _configure_ai(monkeypatch, answer=lambda user: f"答案{len(calls)} [1]", calls=calls)
    first = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "disk-1"}
    ).json()
    assert first["cached"] is False and len(calls) == 1
    report_path = Path(config.REPORTS_DIR) / "20260203" / "disk-only-report.html"
    try:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            "<html><body><h1>磁盘新增报告</h1><p>这是一篇只存在于磁盘、尚未写入索引的新报告。</p></body></html>",
            encoding="utf-8",
        )
        # 不改扫描 TTL：问答入口必须自己强制同步，否则旧缓存会遮住新报告。
        second = client.post(
            "/api/kb/ask",
            json={"question": "A股市场", "scope": "reports", "session_id": "disk-2"},
        ).json()
        assert second["cached"] is False and second["cache_kind"] == ""
        assert len(calls) == 2
    finally:
        report_path.unlink(missing_ok=True)
        kb_index._cache["at"] = 0.0
        kb_store.sync(force=True)


def test_prune_qa_cache_removes_stale_and_keeps_faq(client):
    _sync(client)
    stamp = kb_store.qa_knowledge_stamp()
    kb_store.save_qa_card("faq", "faq-keep", "保留问题", "保留答案", stamp="old-stamp")
    for index in range(4):
        kb_store.save_qa_card(
            "cache", f"old-{index}", f"旧问{index}", f"旧答{index}", stamp="old-stamp"
        )
    for index in range(3):
        kb_store.save_qa_card(
            "cache", f"new-{index}", f"新问{index}", f"新答{index}", stamp=stamp
        )
    removed = kb_store.prune_qa_cache(keep=2)
    assert removed >= 5
    cards = client.get("/api/kb/qa/cards").json()
    assert [item["question"] for item in cards["items"]] == ["保留问题"]
    assert cards["stats"] == {"faq": 1, "cache": 2, "fresh_cache": 2}
    conn = kb_store.connect()
    try:
        keys = {
            row["cache_key"]
            for row in conn.execute("SELECT cache_key FROM qa_card WHERE kind = 'cache'")
        }
    finally:
        conn.close()
    assert keys == {"new-1", "new-2"}


def test_cache_prune_after_knowledge_change_keeps_faq(client, monkeypatch):
    _sync(client)
    calls = []
    _configure_ai(monkeypatch, answer=lambda user: f"答案{len(calls)} [1]", calls=calls)
    client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "pr-1"}
    )
    client.post(
        "/api/kb/qa/cards",
        json={"question": "另一个问题", "answer": "FAQ 答案", "scope": "reports"},
    )
    kb_store.set_ai(
        ASHARE,
        {
            "summary_ai": "缓存清理测试的新摘要",
            "key_points": ["变化"],
            "entities": [{"name": "中国铝业", "type": "公司"}],
            "tags": ["A股"],
        },
        model="test-model",
    )
    miss = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "pr-2"}
    ).json()
    assert miss["cached"] is False and miss["cache_kind"] == ""
    stats = kb_store.qa_card_stats()
    assert stats["cache"] == 1 and stats["fresh_cache"] == 1
    assert stats["faq"] == 1
    cards = client.get("/api/kb/qa/cards").json()
    assert [item["question"] for item in cards["items"]] == ["另一个问题"]


def test_knowledge_stamp_tracks_wiki_records_and_body_edits(client):
    _sync(client)
    assert kb_store.qa_card_stats()["fresh_cache"] == 0

    base = kb_store.qa_knowledge_stamp()
    fact_id = kb_store.insert_wiki_fact(
        "stamp-topic", "metric", claim="样本数", value="10", status="active"
    )
    fact_stamp = kb_store.qa_knowledge_stamp()
    assert fact_stamp != base
    kb_store.save_qa_card("cache", "stamp-fact", "问 1", "答 1", stamp=fact_stamp)
    assert kb_store.qa_card_stats()["fresh_cache"] == 1
    kb_store.update_wiki_fact(fact_id, value="11")
    fact_updated = kb_store.qa_knowledge_stamp()
    assert fact_updated != fact_stamp
    assert kb_store.qa_card_stats()["fresh_cache"] == 0

    question_id = kb_store.add_wiki_question("stamp-topic", "缺口是什么？")
    assert question_id
    question_stamp = kb_store.qa_knowledge_stamp()
    assert question_stamp != fact_updated
    kb_store.save_qa_card("cache", "stamp-question", "问 2", "答 2", stamp=question_stamp)
    assert kb_store.qa_card_stats()["fresh_cache"] == 1
    kb_store.update_wiki_question(question_id, "resolved", "已补来源", ["stamp-topic"])
    question_updated = kb_store.qa_knowledge_stamp()
    assert question_updated != question_stamp
    assert kb_store.qa_card_stats()["fresh_cache"] == 0

    conflict_id = kb_store.add_wiki_conflict(
        "stamp-topic", topic="口径", claim_a="甲", claim_b="乙"
    )
    conflict_stamp = kb_store.qa_knowledge_stamp()
    assert conflict_stamp != question_updated
    kb_store.save_qa_card("cache", "stamp-conflict", "问 3", "答 3", stamp=conflict_stamp)
    assert kb_store.qa_card_stats()["fresh_cache"] == 1
    kb_store.update_wiki_conflict(conflict_id, "resolved")
    conflict_updated = kb_store.qa_knowledge_stamp()
    assert conflict_updated != conflict_stamp
    assert kb_store.qa_card_stats()["fresh_cache"] == 0

    doc = kb_store.create_document(title="等长正文指纹", body="甲" * 50, category="测试")
    doc_stamp = kb_store.qa_knowledge_stamp()
    kb_store.save_qa_card("cache", "stamp-doc", "问 4", "答 4", stamp=doc_stamp)
    assert kb_store.qa_card_stats()["fresh_cache"] == 1
    kb_store.update_document(doc["uid"], body="乙" * 50)
    doc_updated = kb_store.qa_knowledge_stamp()
    assert doc_updated != doc_stamp
    assert kb_store.qa_card_stats()["fresh_cache"] == 0


def test_knowledge_fingerprint_triggers_cover_fields_and_ignore_state(client):
    _sync(client)
    conn = kb_store.connect()
    try:
        triggers = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
        }
    finally:
        conn.close()
    for table in (
        "reports", "wiki_article", "wiki_page", "wiki_fact", "wiki_question", "wiki_conflict",
        "report_tags",
    ):
        for op in ("insert", "update", "delete"):
            assert f"trg_knowledge_{table}_{op}" in triggers
    assert "trg_state_reports_update" in triggers
    assert kb_store.qa_knowledge_stamp() != "v0"
    # 触发器被意外删掉时，下一次连接会自动补回（幂等自愈）。
    conn = kb_store.connect()
    try:
        conn.execute("DROP TRIGGER trg_knowledge_reports_update")
        conn.commit()
    finally:
        conn.close()
    assert kb_store.qa_knowledge_stamp()
    conn = kb_store.connect()
    try:
        restored = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'trigger'"
            " AND name = 'trg_knowledge_reports_update'"
        ).fetchone()
    finally:
        conn.close()
    assert restored is not None

    # 同名旧定义（缺 channel）也要在下一次连接时升级，只有名字相同不能算数。
    conn = kb_store.connect()
    try:
        conn.execute("DROP TRIGGER trg_knowledge_reports_update")
        conn.execute(
            "CREATE TRIGGER trg_knowledge_reports_update AFTER UPDATE OF title ON reports"
            " BEGIN UPDATE knowledge_version SET version = version + 1 WHERE id = 1; END"
        )
        conn.commit()
    finally:
        conn.close()
    kb_store.connect().close()
    conn = kb_store.connect()
    try:
        trigger_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'trigger'"
            " AND name = 'trg_knowledge_reports_update'"
        ).fetchone()["sql"]
    finally:
        conn.close()
    assert "UPDATE OF" in trigger_sql and "channel" in trigger_sql

    state_stamp = kb_store.qa_state_stamp()
    stamp = kb_store.qa_knowledge_stamp()
    kb_store.set_state(ASHARE, read=True, starred=True, later=True)
    kb_store.set_public(ASHARE, True)
    state_after = kb_store.qa_state_stamp()
    assert state_after != state_stamp
    assert kb_store.qa_cache_stamp({"view": "unread"}) != kb_store.qa_knowledge_stamp()
    # 状态值没变时不推进状态版本（read_at/updated_at 变化不算）。
    kb_store.set_state(ASHARE, read=True, starred=True, later=True)
    kb_store.set_public(ASHARE, True)
    assert kb_store.qa_state_stamp() == state_after
    conn = kb_store.connect()
    try:
        conn.execute(
            "UPDATE reports SET updated_at = ?, ai_at = ?, ai_model = ?, ai_error = ?,"
            " classify_at = ?, classify_model = ?, classify_error = ?, embedding = ?,"
            " embed_model = ?, embed_at = ? WHERE path = ?",
            (
                "2099-01-01T00:00:00", "2099-01-01T00:00:00", "other-model", "err",
                "2099-01-01T00:00:00", "other-model", "err", b"\x00", "other-model",
                "2099-01-01T00:00:00", ASHARE,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    assert kb_store.qa_knowledge_stamp() == stamp
    assert kb_store.qa_state_stamp() == state_after

    conn = kb_store.connect()
    try:
        conn.execute("UPDATE reports SET channel = ? WHERE path = ?", ("测试渠道", ASHARE))
        conn.commit()
    finally:
        conn.close()
    channel_stamp = kb_store.qa_knowledge_stamp()
    assert channel_stamp != stamp
    assert kb_store.qa_state_stamp() == state_after
    conn = kb_store.connect()
    try:
        conn.execute(
            "UPDATE reports SET channel = ?, updated_at = ? WHERE path = ?",
            ("测试渠道", "2099-02-02T00:00:00", ASHARE),
        )
        conn.commit()
    finally:
        conn.close()
    assert kb_store.qa_knowledge_stamp() == channel_stamp

    slug = "fingerprint-trigger-article"
    kb_store.save_wiki_article(
        slug,
        title="指纹触发",
        kind="topic",
        subject="指纹触发",
        overview="总览",
        body_md="# 指纹\n\n正文。\n",
        source_hash="h1",
        sources=[{"path": ASHARE, "title": "来源"}],
        model="test-model",
    )
    article_stamp = kb_store.qa_knowledge_stamp()
    kb_store.set_wiki_body(slug, "# 指纹\n\n正文。\n")
    assert kb_store.qa_knowledge_stamp() == article_stamp
    kb_store.mark_wiki_article_stale(slug)
    stale_stamp = kb_store.qa_knowledge_stamp()
    assert stale_stamp != article_stamp

    page_slug = "fingerprint-trigger-page"
    conn = kb_store.connect()
    try:
        conn.execute(
            "INSERT INTO wiki_page (slug, title, kind, entity_type, body_md,"
            " source_hash, state, report_count) VALUES (?, ?, 'entity', '公司', ?, ?, 'live', 1)",
            (page_slug, "页", "正文", "h"),
        )
        conn.commit()
    finally:
        conn.close()
    page_stamp = kb_store.qa_knowledge_stamp()
    assert page_stamp != stale_stamp
    conn = kb_store.connect()
    try:
        conn.execute(
            "UPDATE wiki_page SET report_count = 2 WHERE slug = ?", (page_slug,)
        )
        conn.commit()
    finally:
        conn.close()
    page_updated = kb_store.qa_knowledge_stamp()
    assert page_updated != page_stamp
    conn = kb_store.connect()
    try:
        conn.execute(
            "UPDATE wiki_page SET updated_at = ? WHERE slug = ?",
            ("2099-03-03T00:00:00", page_slug),
        )
        conn.commit()
    finally:
        conn.close()
    assert kb_store.qa_knowledge_stamp() == page_updated
    conn = kb_store.connect()
    try:
        conn.execute("DELETE FROM wiki_page WHERE slug = ?", (page_slug,))
        conn.commit()
    finally:
        conn.close()
    assert kb_store.qa_knowledge_stamp() != page_updated

    fact_id = kb_store.insert_wiki_fact("fingerprint-topic", "metric", value="1")
    fact_stamp = kb_store.qa_knowledge_stamp()
    kb_store.update_wiki_fact(fact_id, value="1")
    assert kb_store.qa_knowledge_stamp() == fact_stamp
    conn = kb_store.connect()
    try:
        conn.execute("DELETE FROM wiki_fact WHERE id = ?", (fact_id,))
        conn.commit()
    finally:
        conn.close()
    assert kb_store.qa_knowledge_stamp() != fact_stamp

    question_id = kb_store.add_wiki_question("fingerprint-topic", "触发问题？")
    question_stamp = kb_store.qa_knowledge_stamp()
    conn = kb_store.connect()
    try:
        conn.execute("DELETE FROM wiki_question WHERE id = ?", (question_id,))
        conn.commit()
    finally:
        conn.close()
    assert kb_store.qa_knowledge_stamp() != question_stamp

    conflict_id = kb_store.add_wiki_conflict("fingerprint-topic", topic="口径")
    conflict_stamp = kb_store.qa_knowledge_stamp()
    conn = kb_store.connect()
    try:
        conn.execute("DELETE FROM wiki_conflict WHERE id = ?", (conflict_id,))
        conn.commit()
    finally:
        conn.close()
    assert kb_store.qa_knowledge_stamp() != conflict_stamp

    doc = kb_store.create_document(title="触发器新增文档", body="触发器测试正文")
    insert_stamp = kb_store.qa_knowledge_stamp()
    assert insert_stamp != conflict_stamp
    conn = kb_store.connect()
    try:
        conn.execute("DELETE FROM reports WHERE path = ?", (doc["path"],))
        conn.commit()
    finally:
        conn.close()
    assert kb_store.qa_knowledge_stamp() != insert_stamp

    # 标签关系（tag 筛选的数据源）变化也必须推动版本，即使 reports.tags 没改。
    before_tags = kb_store.qa_knowledge_stamp()
    conn = kb_store.connect()
    try:
        report_id = conn.execute(
            "SELECT id FROM reports WHERE path = ?", (ASHARE,)
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO tags (name, created_at, updated_at) VALUES ('触发关系标签', '', '')"
        )
        tag_id = conn.execute(
            "SELECT id FROM tags WHERE name = '触发关系标签'"
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO report_tags (report_id, tag_id, source, created_at)"
            " VALUES (?, ?, 'test', '')",
            (report_id, tag_id),
        )
        conn.commit()
    finally:
        conn.close()
    assert kb_store.qa_knowledge_stamp() != before_tags

    # 旧版全表散列指纹升级到版本计数器后自然失效。
    kb_store.save_qa_card("cache", "legacy-hex", "旧问题", "旧答案", stamp="a" * 64)
    stats = kb_store.qa_card_stats()
    assert stats["cache"] == 1 and stats["fresh_cache"] == 0
    kb_store.prune_qa_cache()
    assert kb_store.qa_card_stats()["cache"] == 0


def test_steady_state_backfill_does_not_write(client):
    _sync(client)
    # 无系列的文档 series_rule 正常就是空串；不能因此把每次建连都当成待迁移。
    doc = kb_store.create_document(title="无系列随手笔记", body="稳态迁移不应写库。")
    conn = kb_store.connect()
    try:
        row = conn.execute(
            "SELECT category, category_rule, series, series_rule FROM reports WHERE path = ?",
            (doc["path"],),
        ).fetchone()
        assert row["category"] == row["category_rule"] == "其他"
        assert row["series"] == row["series_rule"] == ""
    finally:
        conn.close()
    conn = kb_store.connect()
    try:
        conn.execute("PRAGMA query_only=ON")
        try:
            kb_store._backfill_meta(conn)
        finally:
            conn.execute("PRAGMA query_only=OFF")
    finally:
        conn.close()


def test_cache_write_uses_pre_generation_stamp(client, monkeypatch):
    _sync(client)
    calls = []

    def answer_during_change(_user):
        # 模型生成期间知识变化：旧证据的新答案不能带上新指纹，否则会假命中。
        kb_store.set_ai(
            ASHARE,
            {
                "summary_ai": "生成期间知识已变化",
                "key_points": ["变化"],
                "entities": [{"name": "中国铝业", "type": "公司"}],
                "tags": ["A股"],
            },
            model="test-model",
        )
        return "基于旧证据的答案 [1]"

    _configure_ai(monkeypatch, answer=answer_during_change, calls=calls)
    first = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "race-1"}
    ).json()
    assert first["cached"] is False and len(calls) == 1
    stats = kb_store.qa_card_stats()
    assert stats["cache"] == 0 and stats["fresh_cache"] == 0

    second = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "race-2"}
    ).json()
    assert second["cached"] is False and second["cache_kind"] == ""
    assert len(calls) == 2
    # 第二次生成时知识指纹已经稳定且未再变化，才会写入一份新鲜缓存。
    stats_after = kb_store.qa_card_stats()
    assert stats_after["cache"] == 1 and stats_after["fresh_cache"] == 1


def test_stream_cache_skips_when_knowledge_changes_during_generation(client, monkeypatch):
    _sync(client)
    calls = []
    monkeypatch.setattr(kb_ai, "is_configured", lambda: True)
    monkeypatch.setattr(kb_ai, "model_label", lambda: "test-model")
    state = {"changed": False}

    def fake_stream(system, user):
        calls.append(user)
        if not state["changed"]:
            state["changed"] = True
            kb_store.set_ai(
                ASHARE,
                {
                    "summary_ai": "流式生成期间知识已变化",
                    "key_points": ["变化"],
                    "entities": [{"name": "中国铝业", "type": "公司"}],
                    "tags": ["A股"],
                },
                model="test-model",
            )
        yield ("delta", "基于旧证据的流式答案 [1]")
        yield ("done", {"ok": True})

    monkeypatch.setattr(kb_ai, "chat_stream", fake_stream)
    first = _sse_events(client.post(
        "/api/kb/ask/stream",
        json={"question": "A股市场", "scope": "reports", "session_id": "race-stream"},
    ).text)
    assert first[-1][0] == "done"
    assert first[-1][1]["answer"] == "基于旧证据的流式答案 [1]"
    stats = kb_store.qa_card_stats()
    assert stats["cache"] == 0 and stats["fresh_cache"] == 0

    second = _sse_events(client.post(
        "/api/kb/ask/stream",
        json={"question": "A股市场", "scope": "reports", "session_id": "race-stream-2"},
    ).text)
    assert second[-1][0] == "done" and len(calls) == 2


def test_view_filter_cache_invalidates_on_state_version(client, monkeypatch):
    _sync(client)
    calls = []
    _configure_ai(monkeypatch, answer="模型答案 [1]", calls=calls)

    plain = {"question": "A股市场", "scope": "reports"}
    first_plain = client.post(
        "/api/kb/ask", json={**plain, "session_id": "view-plain-1"}
    ).json()
    assert first_plain["cached"] is False and len(calls) == 1

    view = {"question": "A股市场", "scope": "current", "filters": {"view": "unread"}}
    first_view = client.post(
        "/api/kb/ask", json={**view, "session_id": "view-1"}
    ).json()
    assert first_view["cached"] is False and len(calls) == 2
    second_view = client.post(
        "/api/kb/ask", json={**view, "session_id": "view-2"}
    ).json()
    assert second_view["cached"] is True and len(calls) == 2

    knowledge_stamp = kb_store.qa_knowledge_stamp()
    state_stamp = kb_store.qa_state_stamp()
    # 标记未被引用的 XHS 报告为已读：知识版本不变，状态版本变化。
    assert client.post("/api/kb/state", json={"path": XHS, "read": True}).status_code == 200
    assert kb_store.qa_knowledge_stamp() == knowledge_stamp
    assert kb_store.qa_state_stamp() != state_stamp
    assert kb_store.qa_card_stats()["fresh_cache"] == 1

    # view 缓存失效；非 view 缓存不应因已读状态变化而失效。
    third_view = client.post(
        "/api/kb/ask", json={**view, "session_id": "view-3"}
    ).json()
    assert third_view["cached"] is False and len(calls) == 3
    fourth_view = client.post(
        "/api/kb/ask", json={**view, "session_id": "view-4"}
    ).json()
    assert fourth_view["cached"] is True and len(calls) == 3
    second_plain = client.post(
        "/api/kb/ask", json={**plain, "session_id": "view-plain-2"}
    ).json()
    assert second_plain["cached"] is True and len(calls) == 3
    assert kb_store.qa_card_stats()["fresh_cache"] == 2


# ---------- 多轮上下文 ----------


def test_ask_history_skips_cache_and_injects_recent_context(client, monkeypatch):
    _sync(client)
    calls = []
    long_answer = "甲" * 800 + "TAIL"
    _configure_ai(monkeypatch, answer=long_answer, calls=calls)
    first = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "m-1"}
    ).json()
    assert first["turn_id"] is not None and len(calls) == 1
    second = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "m-1"}
    ).json()
    assert second["cached"] is False and len(calls) == 2
    prompt = calls[1]
    assert "只作指代消解，事实仍以本轮片段为准" in prompt
    assert "A股市场" in prompt
    assert "甲" * 700 in prompt
    assert "TAIL" not in prompt


def test_multiturn_refresh_does_not_seed_cross_session_cache(client, monkeypatch):
    _sync(client)
    calls = []
    _configure_ai(monkeypatch, answer=lambda user: f"回答{len(calls)} [1]", calls=calls)
    first = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "r-1"}
    ).json()
    assert first["cached"] is False and len(calls) == 1
    follow = client.post(
        "/api/kb/ask", json={"question": "铝业", "scope": "reports", "session_id": "r-1"}
    ).json()
    assert follow["cached"] is False and len(calls) == 2
    retried = client.post(
        "/api/kb/ask",
        json={"question": "铝业", "scope": "reports", "session_id": "r-1", "refresh": True},
    ).json()
    assert retried["cached"] is False and len(calls) == 3

    fresh = client.post(
        "/api/kb/ask", json={"question": "铝业", "scope": "reports", "session_id": "r-2"}
    ).json()
    assert fresh["cached"] is False and fresh["cache_kind"] == ""
    assert len(calls) == 4


def test_history_limits_to_recent_three_turns(client, monkeypatch):
    _sync(client)
    calls = []
    _configure_ai(monkeypatch, answer=lambda user: f"回答{len(calls)} [1]", calls=calls)
    questions = ["A股市场", "半导体", "铝业", "小红书", "AI 写作工具"]
    for question in questions:
        client.post(
            "/api/kb/ask",
            json={"question": question, "scope": "all", "session_id": "m-3"},
        )
    assert len(calls) == 5
    prompt = calls[4]
    # 最近 3 轮（半导体 / 铝业 / 小红书）注入，最早一轮（A股市场）不再注入
    assert "第 1 轮 问：半导体" in prompt
    assert "第 1 轮 问：A股市场" not in prompt
    assert "第 3 轮 问：小红书" in prompt


def test_replace_older_turn_uses_only_its_prior_history(client, monkeypatch):
    _sync(client)
    calls = []
    _configure_ai(monkeypatch, answer=lambda user: f"回答{len(calls)} [1]", calls=calls)
    questions = ["A股市场", "半导体", "铝业", "小红书"]
    for question in questions:
        client.post(
            "/api/kb/ask",
            json={"question": question, "scope": "all", "session_id": "m-old"},
        )
    turns = client.get("/api/kb/qa/turns", params={"session_id": "m-old"}).json()["turns"]
    target = next(item for item in turns if item["question"] == "半导体")
    assert len(calls) == 4
    replaced = client.post(
        "/api/kb/ask",
        json={
            "question": "A股市场",
            "scope": "all",
            "session_id": "m-old",
            "refresh": True,
            "replace_turn_id": target["id"],
        },
    ).json()
    assert replaced["turn_id"] == target["id"] and len(calls) == 5
    prompt = calls[-1]
    # 只带它之前的一轮，不把后面的「铝业 / 小红书」当成历史。
    assert "第 1 轮 问：A股市场" in prompt
    assert "第 1 轮 问：铝业" not in prompt
    assert "第 2 轮 问：小红书" not in prompt


# ---------- 历史 / 反馈 / 问答卡接口 ----------


def test_qa_history_feedback_and_cards(client, monkeypatch):
    _sync(client)
    _configure_ai(monkeypatch, answer="结论 [1]")
    first = client.post(
        "/api/kb/ask", json={"question": "A股市场", "scope": "reports", "session_id": "hist-1"}
    ).json()
    turn_id = first["turn_id"]
    client.post(
        "/api/kb/ask", json={"question": "半导体", "scope": "reports", "session_id": "hist-1"}
    )
    sessions = client.get("/api/kb/qa/sessions").json()
    assert sessions["ok"] is True
    session = next(item for item in sessions["sessions"] if item["session_id"] == "hist-1")
    assert session["turns"] == 2
    assert session["title"].startswith("A股市场") and len(session["title"]) <= 60
    assert session["preview"].startswith("半导体")
    turns = client.get("/api/kb/qa/turns", params={"session_id": "hist-1"}).json()["turns"]
    assert [item["id"] for item in turns] == sorted(item["id"] for item in turns)
    assert turns[0]["cached"] is False and turns[0]["cache_kind"] == ""
    for key in ("filters", "citations", "assembly", "trace", "citation_check", "feedback"):
        assert key in turns[0]

    feedback = client.post("/api/kb/qa/feedback", json={"turn_id": turn_id, "value": 1})
    assert feedback.status_code == 200
    assert feedback.json() == {"ok": True, "turn_id": turn_id, "feedback": 1}
    bad = client.post("/api/kb/qa/feedback", json={"turn_id": turn_id, "value": 2})
    assert bad.status_code == 400 and bad.json()["ok"] is False
    missing = client.post("/api/kb/qa/feedback", json={"turn_id": 999999, "value": 1})
    assert missing.status_code == 404 and missing.json()["ok"] is False
    huge = client.post("/api/kb/qa/feedback", json={"turn_id": 10**30, "value": 1})
    assert huge.status_code == 400 and huge.json()["ok"] is False
    turns = client.get("/api/kb/qa/turns", params={"session_id": "hist-1"}).json()["turns"]
    assert turns[0]["feedback"] == 1

    card = client.post("/api/kb/qa/cards", json={"turn_id": turn_id}).json()
    assert card["ok"] is True and card["kind"] == "faq"
    assert card["question"] == "A股市场"
    assert client.post("/api/kb/qa/cards", json={"turn_id": 999999}).status_code == 404
    assert client.post("/api/kb/qa/cards", json={"question": "", "answer": ""}).status_code == 400
    cards = client.get("/api/kb/qa/cards").json()
    assert cards["items"] and cards["items"][0]["id"] == card["id"]
    assert cards["items"][0]["citations_count"] == len(turns[0]["citations"])
    deleted = client.delete(f"/api/kb/qa/cards/{card['id']}")
    assert deleted.status_code == 200 and deleted.json() == {"ok": True, "id": card["id"]}
    assert client.delete(f"/api/kb/qa/cards/{card['id']}").status_code == 404

    feedback_events = client.get(
        "/api/kb/events", params={"kind": "qa_feedback", "limit": 5}
    ).json()["events"]
    assert feedback_events and feedback_events[0]["payload"]["turn_id"] == turn_id
    assert feedback_events[0]["path"] == ""
    save_events = client.get(
        "/api/kb/events", params={"kind": "qa_card_save", "limit": 5}
    ).json()["events"]
    assert save_events and save_events[0]["payload"]["kind"] == "faq"
    delete_events = client.get(
        "/api/kb/events", params={"kind": "qa_card_delete", "limit": 5}
    ).json()["events"]
    assert delete_events and delete_events[0]["payload"]["id"] == card["id"]


def test_empty_evidence_turn_cannot_be_saved_as_card(client, monkeypatch):
    _sync(client)
    _configure_ai(monkeypatch)
    body = client.post(
        "/api/kb/ask",
        json={
            "question": "zzz-no-such-keyword",
            "scope": "reports",
            "session_id": "empty-card",
        },
    ).json()
    assert body["empty"] is True and body["trace"]["source"] == "empty"
    response = client.post("/api/kb/qa/cards", json={"turn_id": body["turn_id"]})
    assert response.status_code == 400
    assert response.json()["ok"] is False and response.json()["error"]
    assert client.get("/api/kb/qa/cards").json()["items"] == []


def test_qa_card_validation_normalizes_and_blocks_bad_input(client, monkeypatch):
    _sync(client)
    _configure_ai(monkeypatch, answer="模型答案 [1]")
    base = {"question": "卡片问题", "answer": "卡片答案 [1]", "scope": "reports"}
    assert client.post(
        "/api/kb/qa/cards", json={**base, "question": "问" * 2001}
    ).status_code == 400
    assert client.post(
        "/api/kb/qa/cards", json={**base, "answer": "答" * 50001}
    ).status_code == 400
    assert client.post(
        "/api/kb/qa/cards", json={**base, "question": "   ", "answer": ""}
    ).status_code == 400
    huge_turn = client.post("/api/kb/qa/cards", json={"turn_id": 10**30})
    assert huge_turn.status_code == 400 and huge_turn.json()["ok"] is False
    for bad in (
        {"citations": "not-list"},
        {"citations": [{"n": 0, "title": "x"}]},
        {"citations": [{"n": 1}, {"n": 1}]},
        {"citations": [{"n": 1, "title": {"bad": "type"}}]},
        {"citations": [{"n": 1, "title": "x", "block": "bad"}]},
        {"citations": [{"n": index, "title": "x"} for index in range(1, 22)]},
        {"assembly": "not-object"},
        {"assembly": {"mode": ["bad"]}},
        {"trace": {"source": "empty"}},
    ):
        response = client.post("/api/kb/qa/cards", json={**base, **bad})
        assert response.status_code == 400, bad
        assert response.json()["ok"] is False and response.json()["error"]

    response = client.post(
        "/api/kb/qa/cards",
        json={
            **base,
            "scope": "current",
            "citations": [
                {
                    "n": 1,
                    "title": "A股市场全景分析报告",
                    "path": ASHARE,
                    "kind": "report",
                    "score": "0.9",
                    "block": {"ord": 2, "text": "片段", "unknown": "drop"},
                }
            ],
            "assembly": {
                "scope": "wiki",
                "mode": "lexical",
                "candidate_total": "oops",
                "included": 999,
                "omitted": -5,
                "kinds": "bad",
                "stale": "x",
            },
            "trace": {
                "source": "evil",
                "steps": "bad",
                "citation_check": {"cited": [99]},
            },
            "citation_check": {"cited": [99], "invalid": [99]},
            "filters": {"category": " 市场全景 ", "view": "all"},
        },
    )
    assert response.status_code == 200
    saved = kb_store.get_qa_card(response.json()["id"])
    assert saved["citation_check"] == {"cited": [1], "invalid": []}
    assert saved["assembly"]["scope"] == "current"
    assert saved["assembly"]["included"] == 1
    assert saved["assembly"]["candidate_total"] == 1
    assert saved["assembly"]["kinds"] == {"report": 1, "article": 0, "node": 0}
    assert saved["assembly"]["filters"] == {"category": "市场全景"}
    assert saved["citations"][0]["block"]["ord"] == 2
    assert "unknown" not in saved["citations"][0]["block"]
    assert saved["trace"]["empty"] is False
    assert saved["trace"]["citation_check"] == {"cited": [1], "invalid": []}
    assert saved["filters"] == {"category": "市场全景"}

    hit = client.post(
        "/api/kb/ask",
        json={
            "question": "卡片问题",
            "scope": "current",
            "filters": {"category": "市场全景"},
            "session_id": "card-hit",
        },
    ).json()
    assert hit["ok"] is True and hit["cached"] is True and hit["cache_kind"] == "qa_card"
    assert hit["citation_check"] == {"cited": [1], "invalid": []}


def test_cached_card_bad_stored_structures_do_not_break_ask(client, monkeypatch):
    _sync(client)
    calls = []
    _configure_ai(monkeypatch, answer="模型答案 [1]", calls=calls)
    key = kb_ask.qa_cache_key("坏结构缓存问题", "reports", {})
    kb_store.save_qa_card(
        "cache",
        key,
        "坏结构缓存问题",
        "旧答案 [1]",
        scope="reports",
        citations=[
            "oops",
            {"n": "x"},
            {"n": 1, "title": {"bad": 1}, "path": ASHARE, "block": "bad"},
        ],
        assembly={
            "scope": "reports",
            "mode": ["bad"],
            "candidate_total": "nope",
            "included": {},
            "omitted": "-3",
            "kinds": "x",
            "stale": [],
            "filters": [],
        },
        trace="not-a-dict",
        citation_check={"cited": "?"},
        stamp=kb_store.qa_knowledge_stamp(),
    )
    response = client.post(
        "/api/kb/ask",
        json={
            "question": "坏结构缓存问题",
            "scope": "reports",
            "session_id": "bad-hit",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True and body["cached"] is True
    assert body["cache_kind"] == "cache"
    assert isinstance(body["assembly"]["candidate_total"], int)
    assert isinstance(body["trace"]["steps"], list) and len(body["trace"]["steps"]) == 4
    assert len(calls) == 0


def test_ask_question_length_returns_structured_errors(client, monkeypatch):
    _sync(client)
    _configure_ai(monkeypatch)
    too_long = "问" * 2001
    response = client.post(
        "/api/kb/ask",
        json={"question": too_long, "session_id": "long-1"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False and "问题过长" in body["error"]
    stream = client.post(
        "/api/kb/ask/stream",
        json={"question": too_long, "session_id": "long-2"},
    )
    assert stream.status_code == 200
    events = _sse_events(stream.text)
    assert events and events[0][0] == "error"
    assert "问题过长" in events[0][1]["error"]
    assert client.get(
        "/api/kb/qa/turns", params={"session_id": "long-1"}
    ).json()["turns"] == []
    assert client.get(
        "/api/kb/qa/turns", params={"session_id": "long-2"}
    ).json()["turns"] == []
    empty = client.post(
        "/api/kb/ask", json={"question": "   ", "session_id": "long-3"}
    ).json()
    assert empty["ok"] is False and "问题不能为空" in empty["error"]


def test_delete_routes_invalid_ids_return_structured_400(client):
    for url in (
        "/api/kb/qa/cards/not-a-number",
        "/api/kb/qa/cards/0",
        "/api/kb/qa/cards/-1",
        "/api/kb/recall/cases/abc",
        "/api/kb/recall/cases/0",
    ):
        response = client.delete(url)
        assert response.status_code == 400, url
        body = response.json()
        assert body["ok"] is False and body["error"]
    assert client.delete("/api/kb/qa/cards/999999").status_code == 404
    assert client.delete("/api/kb/recall/cases/999999").status_code == 404


# ---------- 召回测试 ----------


def test_recall_params_filtering_history_and_audit(client):
    _sync(client)
    body = client.get(
        "/api/kb/recall",
        params={
            "q": "半导体",
            "limit": 6,
            "mode": "auto",
            "scope": "reports",
            "semantic_weight": 0.7,
            "min_score": 0.0,
        },
    ).json()
    assert body["ok"] is True and body["scope"] == "reports"
    assert body["semantic_weight"] == 0.7 and body["lexical_weight"] == 0.3
    assert body["min_score"] == 0.0
    assert body["returned"] == len(body["items"])
    assert body["filtered_out"] == 0
    assert body["total"] >= body["returned"]
    high = client.get(
        "/api/kb/recall",
        params={
            "q": "半导体",
            "limit": 6,
            "mode": "auto",
            "scope": "reports",
            "semantic_weight": 0.7,
            "min_score": 0.99,
        },
    ).json()
    assert high["returned"] == 0 and high["filtered_out"] >= 1
    assert high["total"] == body["total"]
    history = client.get("/api/kb/recall/history", params={"limit": 5}).json()
    assert history["ok"] is True and history["items"]
    latest = history["items"][0]
    assert latest["q"] == "半导体" and latest["limit"] == 6
    assert latest["scope"] == "reports" and latest["min_score"] == 0.99
    assert latest["returned"] == 0 and isinstance(latest["top"], list)
    cleared = client.delete("/api/kb/recall/history").json()
    assert cleared["ok"] is True and cleared["cleared"] >= 2
    assert client.get("/api/kb/recall/history").json()["items"] == []
    events = client.get("/api/kb/events", params={"kind": "recall_test", "limit": 5}).json()["events"]
    assert events and events[0]["payload"]["q"] == "半导体"
    assert events[0]["path"] == ""


def test_recall_cases_and_eval(client, monkeypatch):
    _sync(client)
    case = client.post(
        "/api/kb/recall/cases",
        json={
            "q": "A股市场",
            "expected": "市场全景",
            "mode": "auto",
            "scope": "reports",
            "limit": 4,
            "semantic_weight": 0.5,
            "min_score": 0.0,
        },
    ).json()
    assert case["ok"] is True and case["id"] > 0
    item = case["item"]
    assert item["limit"] == 4 and item["scope"] == "reports"
    assert item["semantic_weight"] == 0.5 and item["expected"] == "市场全景"
    unlabeled = client.post(
        "/api/kb/recall/cases", json={"q": "铝业", "scope": "reports"}
    ).json()
    listing = client.get("/api/kb/recall/cases").json()
    assert listing["ok"] is True and listing["total"] >= 2
    assert {row["id"] for row in listing["items"]} >= {case["id"], unlabeled["id"]}
    evaluated = client.post(
        "/api/kb/recall/eval", json={"ids": [case["id"], unlabeled["id"]]}
    ).json()
    assert evaluated["ok"] is True
    results = {row["id"]: row for row in evaluated["results"]}
    assert results[case["id"]]["passed"] is True
    assert results[unlabeled["id"]]["passed"] is None
    assert results[case["id"]]["q"] == "A股市场" and results[case["id"]]["top"]
    assert evaluated["summary"] == {"total": 2, "labeled": 1, "passed": 1}
    save_events = client.get(
        "/api/kb/events", params={"kind": "recall_case_save", "limit": 5}
    ).json()["events"]
    assert save_events and save_events[0]["payload"]["id"] == unlabeled["id"]
    eval_events = client.get(
        "/api/kb/events", params={"kind": "recall_eval", "limit": 5}
    ).json()["events"]
    assert eval_events and eval_events[0]["payload"]["summary"]["total"] == 2
    deleted = client.delete(f"/api/kb/recall/cases/{unlabeled['id']}")
    assert deleted.status_code == 200 and deleted.json() == {"ok": True, "id": unlabeled["id"]}
    assert client.delete(f"/api/kb/recall/cases/{unlabeled['id']}").status_code == 404


def test_recall_eval_uses_same_block_scoring_and_min_score(client, monkeypatch):
    _sync(client)
    scored = {
        "items": [
            {
                "title": "目标报告",
                "path": ASHARE,
                "kind": "report",
                "score": 0.0,
                "match": "",
                "date": "",
                "category": "",
                "summary": "",
                "summary_ai": "",
            }
        ],
        "mode": "lexical",
        "total": 1,
    }
    monkeypatch.setattr(kb_search, "search", lambda *args, **kwargs: scored)
    monkeypatch.setattr(
        kb_trace,
        "best_blocks",
        lambda *args, **kwargs: {
            ASHARE: [
                {
                    "ord": 1,
                    "kind": "p",
                    "heading": "",
                    "text": "命中片段",
                    "score": 0.9,
                    "semantic": 0.0,
                    "lexical": 0.9,
                }
            ]
        },
    )
    low = client.post(
        "/api/kb/recall/cases",
        json={
            "q": "目标报告",
            "expected": "目标报告",
            "scope": "reports",
            "limit": 4,
            "min_score": 0.8,
        },
    ).json()
    high = client.post(
        "/api/kb/recall/cases",
        json={
            "q": "目标报告",
            "expected": "目标报告",
            "scope": "reports",
            "limit": 4,
            "min_score": 0.95,
        },
    ).json()
    recall = client.get(
        "/api/kb/recall",
        params={"q": "目标报告", "scope": "reports", "min_score": 0.8},
    ).json()
    assert recall["returned"] == 1 and recall["items"][0]["score"] == 0.9
    evaluated = client.post(
        "/api/kb/recall/eval", json={"ids": [low["id"], high["id"]]}
    ).json()
    results = {row["id"]: row for row in evaluated["results"]}
    assert results[low["id"]]["passed"] is True
    assert results[high["id"]]["passed"] is False
    assert results[low["id"]]["top"][0]["score"] == 0.9
    assert evaluated["summary"] == {"total": 2, "labeled": 2, "passed": 1}


def test_recall_history_keeps_latest_50(client):
    for index in range(55):
        kb_store.add_recall_run(f"q{index}", "auto", "all", 6, 0.62, 0.0, 1, 1, 1, [])
    history = kb_store.recall_runs(limit=100)
    assert len(history) == 50
    assert history[0]["q"] == "q54"


def test_search_accepts_semantic_weight_and_scope(client):
    _sync(client)
    result = kb_search.search("半导体", scope="reports", mode="auto", semantic_weight=0.8)
    assert result["items"] and result["mode"] == "lexical"


def test_recall_extras_fields_do_not_break_old_response(client):
    _sync(client)
    body = client.get("/api/kb/recall", params={"q": "半导体"}).json()
    for key in (
        "ok", "q", "mode", "elapsed_ms", "total", "items",
        "scope", "semantic_weight", "lexical_weight", "min_score", "returned", "filtered_out",
    ):
        assert key in body
    assert "limit" not in body


# ---------- 编译工作台 ----------


def test_compile_run_actions_and_audit(client):
    _sync(client)
    # 先补齐已有报告的块，再新建一篇必然缺块的报告，验证 blocks 动作真的落块。
    client.post("/api/kb/compile/run", json={"action": "blocks", "limit": 100})
    extra_path = "20260202/compile-blocks-report.html"
    report_file = Path(config.REPORTS_DIR) / extra_path
    report_file.parent.mkdir(parents=True, exist_ok=True)
    report_file.write_text(
        "<html><body><h1>编译补块测试</h1>"
        "<p>这是一段用于验证补块动作会真实生成块索引的正文，长度足够被解析为段落块。</p>"
        "</body></html>",
        encoding="utf-8",
    )
    try:
        client.get("/api/kb?refresh=1")
        assert kb_block.blocks_for(extra_path) == []
        assert kb_block.needs_rebuild(extra_path) is True
        blocks = client.post(
            "/api/kb/compile/run", json={"action": "blocks", "limit": 4}
        ).json()
        assert blocks["ok"] is True and blocks["action"] == "blocks"
        assert blocks["label"] == "补块索引"
        assert int(blocks["result"].get("built") or 0) >= 1
        assert "result" in blocks and "message" in blocks
        assert isinstance(blocks["elapsed_ms"], int)
        built = kb_block.blocks_for(extra_path)
        assert built and any("补块测试" in (item.get("text") or "") for item in built)
        assert kb_block.needs_rebuild(extra_path) is False

        # 带实体的报告经 graph 动作后必须真的生成对应实体页。
        kb_store.set_ai(
            ASHARE,
            {
                "summary_ai": "编译图谱测试摘要",
                "key_points": ["要点"],
                "entities": [{"name": "编译测试实体", "type": "公司"}],
                "tags": ["A股"],
            },
            model="test-model",
        )
        kb_store.set_ai(
            STOCK,
            {
                "summary_ai": "编译图谱测试摘要二",
                "key_points": ["要点"],
                "entities": [{"name": "编译测试实体", "type": "公司"}],
                "tags": ["A股"],
            },
            model="test-model",
        )
        graph = client.post("/api/kb/compile/run", json={"action": "graph"}).json()
        assert graph["ok"] is True and graph["label"] == "重建图谱"
        assert int(graph["result"].get("pages") or 0) >= 1
        pages = kb_graph.page_list(kind="entity", q="编译测试实体")["items"]
        assert pages and any(item["title"] == "编译测试实体" for item in pages)
        embed = client.post("/api/kb/compile/run", json={"action": "embed"}).json()
        assert embed["ok"] is False and embed.get("error")
        wiki = client.post("/api/kb/compile/run", json={"action": "wiki"})
        assert wiki.status_code == 503
        assert wiki.json()["ok"] is False and "AI 未配置" in wiki.json()["error"]
        verify = client.post("/api/kb/compile/run", json={"action": "wiki_verify"})
        assert verify.status_code == 503 and verify.json()["ok"] is False
        assert client.post("/api/kb/compile/run", json={"action": "nope"}).status_code == 400
    finally:
        report_file.unlink(missing_ok=True)
        kb_index._cache["at"] = 0.0
        kb_store.sync(force=True)

    events = client.get(
        "/api/kb/events", params={"kind": "compile_action", "limit": 10}
    ).json()["events"]
    actions = {event["payload"]["action"] for event in events}
    assert {"blocks", "graph", "embed", "wiki", "wiki_verify"} <= actions
    assert all(event["path"] == "" for event in events)
    assert all("ok" in event["payload"] and "message" in event["payload"] for event in events)


def test_compile_wiki_actions_call_services(client, monkeypatch):
    _sync(client)
    calls: dict = {}
    monkeypatch.setattr(kb_ai, "is_configured", lambda: True)

    def fake_build(limit=1, force=False):
        calls["wiki"] = (limit, force)
        return {"ok": True, "generated": [{"slug": "x"}], "failed": [], "skipped": 0}

    def fake_verify(limit=1, force=False, **kwargs):
        calls["verify"] = (limit, force)
        return {"ok": True, "results": [{"ok": True}], "run_id": 1, "tokens": 0}

    monkeypatch.setattr(kb_wiki, "build_pending", fake_build)
    monkeypatch.setattr(kb_wiki, "verify_pages", fake_verify)
    wiki = client.post("/api/kb/compile/run", json={"action": "wiki"}).json()
    assert wiki["ok"] is True and calls["wiki"] == (1, False)
    verify = client.post("/api/kb/compile/run", json={"action": "wiki_verify"}).json()
    assert verify["ok"] is True and calls["verify"][0] == 1 and calls["verify"][1] is False


# ---------- 跨视图 ----------


def test_graph_page_injects_selected_node(client):
    _seed_graph(client)
    topics = kb_graph.page_list(kind="topic")["items"]
    assert topics
    slug = topics[0]["slug"]
    for url in ("/graph/", "/graph", "/graph/canvas", "/kb/graph/"):
        response = client.get(url, params={"node": slug})
        assert response.status_code == 200
        assert "window.__KB_SELECT__" in response.text
        assert json.dumps(slug) in response.text
    plain = client.get("/graph/")
    assert "window.__KB_SELECT__" in plain.text
    # 旧的 q / focus 行为仍在
    q_page = client.get("/graph/canvas", params={"q": "半导体"})
    assert q_page.status_code == 200 and "__KB_LIT__" in q_page.text


def test_wiki_header_links_matching_graph_node(client):
    _seed_graph(client)
    topic = kb_graph.page_list(kind="topic")["items"][0]
    kb_store.save_wiki_article(
        "topic-v040-link",
        title="A股",
        kind="topic",
        subject="A股",
        overview="总览",
        body_md="# A股\n\n## 小节\n\n正文 [1]。\n",
        source_hash="h-v040",
        sources=[{"path": STOCK, "title": "来源", "n": 1}],
        model="test-model",
        takeaways=1,
    )
    page = client.get("/wiki/topic-v040-link")
    assert page.status_code == 200
    href = f"/graph/?node={quote(topic['slug'])}"
    assert "查看关联图谱" in page.text and href in page.text
    prefixed = client.get("/kb/wiki/topic-v040-link")
    assert prefixed.status_code == 200
    assert f"/kb/graph/?node={quote(topic['slug'])}" in prefixed.text

    kb_store.save_wiki_article(
        "topic-v040-nomatch",
        title="孤岛词条",
        kind="topic",
        subject="孤岛词条",
        overview="总览",
        body_md="# 孤岛词条\n\n正文 [1]。\n",
        source_hash="h-v040-n",
        sources=[{"path": STOCK, "title": "来源", "n": 1}],
        model="test-model",
        takeaways=1,
    )
    nomatch = client.get("/wiki/topic-v040-nomatch")
    assert nomatch.status_code == 200 and "查看关联图谱" not in nomatch.text


# ---------- 审计 / 存储契约 ----------


def test_events_kind_filter_and_audit_isolation(client):
    kb_store.record_event("", "qa_ask", {"question": "x"})
    kb_store.record_event("", "compile_action", {"action": "graph"})
    events = client.get("/api/kb/events", params={"kind": "qa_ask", "limit": 10}).json()["events"]
    assert events and all(event["kind"] == "qa_ask" for event in events)
    assert events[0]["path"] == ""
    default = client.get("/api/kb/events").json()["events"]
    assert len(default) <= 100
    assert client.get("/api/kb/events", params={"kind": "no-such-kind"}).json()["events"] == []


def test_v040_store_exports_and_idempotent_tables(client):
    names = [
        "save_qa_turn", "update_qa_turn", "qa_turns", "qa_sessions", "set_qa_feedback",
        "qa_card_lookup", "save_qa_card", "qa_cards", "delete_qa_card",
        "prune_qa_cache",
        "qa_knowledge_stamp", "add_recall_run", "recall_runs", "clear_recall_runs",
        "add_recall_case", "recall_cases", "delete_recall_case", "record_event",
        "events_for",
    ]
    missing = [name for name in names if not hasattr(kb_store, name)]
    assert not missing, f"kb_store 缺导出：{missing}"
    kb_store.connect().close()
    kb_store.connect().close()
    conn = kb_store.connect()
    try:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    finally:
        conn.close()
    assert {"qa_turn", "qa_card", "recall_run", "recall_case"} <= tables
    assert kb_store.qa_knowledge_stamp()
