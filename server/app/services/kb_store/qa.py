"""v0.40：问答会话、问答卡 / 查询缓存、召回测试与评测题的索引库读写。

所有 JSON 列存文本，读写统一走 `_load_json` / `json.dumps(ensure_ascii=False)`；
时间用 `_now()`（本地 ISO 秒级）。写操作持 `_write_lock`，读操作独立连接。
"""

from __future__ import annotations

import json
import logging

from .db import _connect, _load_json, _now, _record_event, _write_lock

logger = logging.getLogger("dsh-kb.store.qa")

__all__ = [
    "save_qa_turn",
    "update_qa_turn",
    "qa_turns",
    "qa_turns_before",
    "get_qa_turn",
    "qa_sessions",
    "set_qa_feedback",
    "qa_card_lookup",
    "save_qa_card",
    "get_qa_card",
    "qa_cards",
    "qa_card_stats",
    "bump_qa_card_hit",
    "delete_qa_card",
    "prune_qa_cache",
    "qa_knowledge_stamp",
    "qa_state_stamp",
    "qa_cache_stamp",
    "add_recall_run",
    "recall_runs",
    "clear_recall_runs",
    "add_recall_case",
    "recall_cases",
    "recall_case_count",
    "recall_cases_by_ids",
    "delete_recall_case",
    "record_event",
]


def _dump(value) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False)


def _dump_list(value) -> str:
    return json.dumps(value if value is not None else [], ensure_ascii=False)


# ---------- 知识指纹 ----------


def qa_knowledge_stamp() -> str:
    """知识库当前指纹：读 SQLite 触发器维护的版本计数器，不做全表散列。"""
    conn = _connect()
    try:
        row = conn.execute("SELECT version FROM knowledge_version WHERE id = 1").fetchone()
    finally:
        conn.close()
    return _version_stamp(row)


def qa_state_stamp() -> str:
    """阅读状态当前指纹：由 read / starred / later / public 触发器维护。"""
    conn = _connect()
    try:
        row = conn.execute("SELECT version FROM state_version WHERE id = 1").fetchone()
    finally:
        conn.close()
    return _version_stamp(row, "s")


def qa_cache_stamp(filters=None) -> str:
    """问答缓存指纹：普通问题只看知识版本；带 view 筛选时再加状态版本。"""
    active = filters if isinstance(filters, dict) else {}
    conn = _connect()
    try:
        knowledge = conn.execute(
            "SELECT version FROM knowledge_version WHERE id = 1"
        ).fetchone()
        state = (
            conn.execute("SELECT version FROM state_version WHERE id = 1").fetchone()
            if _has_state_filter(active) else None
        )
    finally:
        conn.close()
    return _compose_cache_stamp(knowledge, state, active)


def _version_stamp(row, prefix: str = "v") -> str:
    return f"{prefix}{int(row['version'] or 0) if row is not None else 0}"


def _has_state_filter(filters) -> bool:
    if not isinstance(filters, dict):
        return False
    view = str(filters.get("view") or "").strip().lower()
    return bool(view) and view != "all"


def _compose_cache_stamp(knowledge_row, state_row, filters) -> str:
    knowledge = _version_stamp(knowledge_row)
    if not _has_state_filter(filters):
        return knowledge
    return f"{knowledge}.{_version_stamp(state_row, 's')}"


# ---------- 问答轮次 ----------


def _turn_row(row) -> dict:
    trace = _load_json(row["trace"], {})
    empty_reason = ""
    if isinstance(trace, dict) and (
        trace.get("empty") or str(trace.get("source") or "") == "empty"
    ):
        empty_reason = str(trace.get("empty_reason") or "no_evidence")
    return {
        "id": int(row["id"]),
        "session_id": row["session_id"] or "",
        "question": row["question"] or "",
        "answer": row["answer"] or "",
        "scope": row["scope"] or "all",
        "filters": _load_json(row["filters"], {}),
        "citations": _load_json(row["citations"], []),
        "assembly": _load_json(row["assembly"], {}),
        "trace": trace,
        "citation_check": _load_json(row["citation_check"], {}),
        "model": row["model"] or "",
        "cached": bool(row["cached"]),
        "cache_kind": row["cache_kind"] or "",
        "feedback": int(row["feedback"] or 0),
        "empty_reason": empty_reason,
        "created_at": row["created_at"] or "",
    }


def save_qa_turn(
    session_id: str,
    question: str,
    answer: str,
    *,
    scope: str = "all",
    filters=None,
    citations=None,
    assembly=None,
    trace=None,
    citation_check=None,
    model: str = "",
    cached: bool = False,
    cache_kind: str = "",
) -> int:
    with _write_lock:
        conn = _connect()
        try:
            cursor = conn.execute(
                "INSERT INTO qa_turn (session_id, question, answer, scope, filters, citations,"
                " assembly, trace, citation_check, model, cached, cache_kind, feedback, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
                (
                    str(session_id or ""),
                    str(question or ""),
                    str(answer or ""),
                    str(scope or "all"),
                    _dump(filters),
                    _dump_list(citations),
                    _dump(assembly),
                    _dump(trace),
                    _dump(citation_check),
                    str(model or "")[:120],
                    1 if cached else 0,
                    str(cache_kind or "")[:40],
                    _now(),
                ),
            )
            conn.commit()
            return int(cursor.lastrowid)
        finally:
            conn.close()


def update_qa_turn(
    turn_id: int,
    session_id: str,
    question: str,
    answer: str,
    *,
    scope: str = "all",
    filters=None,
    citations=None,
    assembly=None,
    trace=None,
    citation_check=None,
    model: str = "",
    cached: bool = False,
    cache_kind: str = "",
) -> bool:
    """原位替换同一会话里的某一轮；保持 id / created_at，反馈清零。"""
    sid = str(session_id or "").strip()
    if not sid:
        return False
    with _write_lock:
        conn = _connect()
        try:
            cursor = conn.execute(
                "UPDATE qa_turn SET question = ?, answer = ?, scope = ?, filters = ?,"
                " citations = ?, assembly = ?, trace = ?, citation_check = ?, model = ?,"
                " cached = ?, cache_kind = ?, feedback = 0"
                " WHERE id = ? AND session_id = ?",
                (
                    str(question or ""),
                    str(answer or ""),
                    str(scope or "all"),
                    _dump(filters),
                    _dump_list(citations),
                    _dump(assembly),
                    _dump(trace),
                    _dump(citation_check),
                    str(model or "")[:120],
                    1 if cached else 0,
                    str(cache_kind or "")[:40],
                    int(turn_id),
                    sid,
                ),
            )
            conn.commit()
            return cursor.rowcount > 0
        finally:
            conn.close()


def qa_turns(session_id: str, limit: int = 100) -> list[dict]:
    sid = str(session_id or "").strip()
    if not sid:
        return []
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM qa_turn WHERE session_id = ? ORDER BY id DESC LIMIT ?",
            (sid, max(1, int(limit))),
        ).fetchall()
    finally:
        conn.close()
    return [_turn_row(row) for row in reversed(rows)]


def qa_turns_before(session_id: str, before_id: int, limit: int = 3) -> list[dict]:
    """同一会话里早于某一轮的最近几轮；替换旧轮次时只带它之前的历史。"""
    sid = str(session_id or "").strip()
    if not sid:
        return []
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM qa_turn WHERE session_id = ? AND id < ?"
            " ORDER BY id DESC LIMIT ?",
            (sid, int(before_id), max(1, int(limit))),
        ).fetchall()
    finally:
        conn.close()
    return [_turn_row(row) for row in reversed(rows)]


def get_qa_turn(turn_id: int) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM qa_turn WHERE id = ?", (int(turn_id),)).fetchone()
    finally:
        conn.close()
    return _turn_row(row) if row is not None else None


def qa_sessions(limit: int = 30) -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT session_id, COUNT(*) AS n, MIN(id) AS first_id, MAX(id) AS last_id,"
            " MAX(created_at) AS updated_at FROM qa_turn WHERE session_id != ''"
            " GROUP BY session_id ORDER BY last_id DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
        if not rows:
            return []
        ids = [int(row["first_id"]) for row in rows] + [int(row["last_id"]) for row in rows]
        placeholders = ",".join("?" for _ in ids)
        qrows = conn.execute(
            f"SELECT id, question FROM qa_turn WHERE id IN ({placeholders})", ids
        ).fetchall()
    finally:
        conn.close()
    questions = {int(row["id"]): row["question"] or "" for row in qrows}
    return [
        {
            "session_id": row["session_id"] or "",
            "title": (questions.get(int(row["first_id"]), "") or "")[:60],
            "preview": (questions.get(int(row["last_id"]), "") or "")[:120],
            "turns": int(row["n"] or 0),
            "updated_at": row["updated_at"] or "",
        }
        for row in rows
    ]


def set_qa_feedback(turn_id: int, value: int) -> bool:
    with _write_lock:
        conn = _connect()
        try:
            cursor = conn.execute(
                "UPDATE qa_turn SET feedback = ? WHERE id = ?", (int(value), int(turn_id))
            )
            conn.commit()
            return cursor.rowcount > 0
        finally:
            conn.close()


# ---------- 问答卡 / 查询缓存 ----------


def _card_row(row) -> dict:
    return {
        "id": int(row["id"]),
        "kind": row["kind"] or "faq",
        "cache_key": row["cache_key"] or "",
        "question": row["question"] or "",
        "answer": row["answer"] or "",
        "scope": row["scope"] or "all",
        "filters": _load_json(row["filters"], {}),
        "citations": _load_json(row["citations"], []),
        "assembly": _load_json(row["assembly"], {}),
        "trace": _load_json(row["trace"], {}),
        "citation_check": _load_json(row["citation_check"], {}),
        "stamp": row["stamp"] or "",
        "hits": int(row["hits"] or 0),
        "created_at": row["created_at"] or "",
        "updated_at": row["updated_at"] or "",
    }


def qa_card_lookup(kind: str, cache_key: str) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM qa_card WHERE kind = ? AND cache_key = ?",
            (str(kind or ""), str(cache_key or "")),
        ).fetchone()
    finally:
        conn.close()
    return _card_row(row) if row is not None else None


def save_qa_card(
    kind: str,
    cache_key: str,
    question: str,
    answer: str,
    *,
    scope: str = "all",
    filters=None,
    citations=None,
    assembly=None,
    trace=None,
    citation_check=None,
    stamp: str = "",
) -> dict:
    now = _now()
    with _write_lock:
        conn = _connect()
        try:
            conn.execute(
                "INSERT INTO qa_card (kind, cache_key, question, answer, scope, filters, citations,"
                " assembly, trace, citation_check, stamp, hits, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)"
                " ON CONFLICT(kind, cache_key) DO UPDATE SET"
                " question = excluded.question, answer = excluded.answer, scope = excluded.scope,"
                " filters = excluded.filters, citations = excluded.citations,"
                " assembly = excluded.assembly, trace = excluded.trace,"
                " citation_check = excluded.citation_check, stamp = excluded.stamp,"
                " updated_at = excluded.updated_at",
                (
                    str(kind or "faq"),
                    str(cache_key or ""),
                    str(question or ""),
                    str(answer or ""),
                    str(scope or "all"),
                    _dump(filters),
                    _dump_list(citations),
                    _dump(assembly),
                    _dump(trace),
                    _dump(citation_check),
                    str(stamp or ""),
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM qa_card WHERE kind = ? AND cache_key = ?",
                (str(kind or "faq"), str(cache_key or "")),
            ).fetchone()
            conn.commit()
        finally:
            conn.close()
    return _card_row(row) if row is not None else {}


def get_qa_card(card_id: int) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM qa_card WHERE id = ?", (int(card_id),)).fetchone()
    finally:
        conn.close()
    return _card_row(row) if row is not None else None


def bump_qa_card_hit(card_id: int) -> bool:
    with _write_lock:
        conn = _connect()
        try:
            cursor = conn.execute(
                "UPDATE qa_card SET hits = hits + 1 WHERE id = ?", (int(card_id),)
            )
            conn.commit()
            return cursor.rowcount > 0
        finally:
            conn.close()


def qa_cards(limit: int = 100) -> list[dict]:
    conn = _connect()
    try:
        knowledge = conn.execute(
            "SELECT version FROM knowledge_version WHERE id = 1"
        ).fetchone()
        state = conn.execute("SELECT version FROM state_version WHERE id = 1").fetchone()
        rows = conn.execute(
            "SELECT * FROM qa_card WHERE kind = 'faq' ORDER BY updated_at DESC, id DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
    finally:
        conn.close()
    items: list[dict] = []
    for row in rows:
        citations = _load_json(row["citations"], [])
        filters = _load_json(row["filters"], {})
        items.append(
            {
                "id": int(row["id"]),
                "question": row["question"] or "",
                "answer": row["answer"] or "",
                "scope": row["scope"] or "all",
                "citations_count": len(citations) if isinstance(citations, list) else 0,
                "hits": int(row["hits"] or 0),
                "stale": (row["stamp"] or "") != _compose_cache_stamp(knowledge, state, filters),
                "created_at": row["created_at"] or "",
                "updated_at": row["updated_at"] or "",
            }
        )
    return items


def qa_card_stats() -> dict:
    conn = _connect()
    try:
        knowledge = conn.execute(
            "SELECT version FROM knowledge_version WHERE id = 1"
        ).fetchone()
        state = conn.execute("SELECT version FROM state_version WHERE id = 1").fetchone()
        rows = conn.execute(
            "SELECT kind, stamp, filters FROM qa_card"
        ).fetchall()
    finally:
        conn.close()
    faq = 0
    cache = 0
    fresh_cache = 0
    for row in rows:
        if row["kind"] == "faq":
            faq += 1
        elif row["kind"] == "cache":
            cache += 1
            filters = _load_json(row["filters"], {})
            if (row["stamp"] or "") == _compose_cache_stamp(knowledge, state, filters):
                fresh_cache += 1
    return {
        "faq": faq,
        "cache": cache,
        "fresh_cache": fresh_cache,
    }


def delete_qa_card(card_id: int) -> bool:
    with _write_lock:
        conn = _connect()
        try:
            cursor = conn.execute(
                "DELETE FROM qa_card WHERE id = ? AND kind = 'faq'", (int(card_id),)
            )
            conn.commit()
            return cursor.rowcount > 0
        finally:
            conn.close()


def prune_qa_cache(keep: int = 200) -> int:
    """清理自动查询缓存：删过期 stamp 的行，再只保留最近 keep 条；不动 FAQ。"""
    limit = max(0, int(keep))
    with _write_lock:
        conn = _connect()
        try:
            knowledge = conn.execute(
                "SELECT version FROM knowledge_version WHERE id = 1"
            ).fetchone()
            state = conn.execute("SELECT version FROM state_version WHERE id = 1").fetchone()
            rows = conn.execute(
                "SELECT id, stamp, filters FROM qa_card WHERE kind = 'cache'"
            ).fetchall()
            removed = 0
            for row in rows:
                filters = _load_json(row["filters"], {})
                if (row["stamp"] or "") == _compose_cache_stamp(knowledge, state, filters):
                    continue
                removed += conn.execute(
                    "DELETE FROM qa_card WHERE id = ? AND kind = 'cache'", (int(row["id"]),)
                ).rowcount or 0
            if limit:
                removed += conn.execute(
                    "DELETE FROM qa_card WHERE kind = 'cache' AND id NOT IN ("
                    " SELECT id FROM qa_card WHERE kind = 'cache'"
                    " ORDER BY updated_at DESC, id DESC LIMIT ?)",
                    (limit,),
                ).rowcount or 0
            else:
                removed += conn.execute(
                    "DELETE FROM qa_card WHERE kind = 'cache'"
                ).rowcount or 0
            conn.commit()
            return int(removed)
        finally:
            conn.close()


# ---------- 召回测试与评测题 ----------


def add_recall_run(
    q: str,
    mode: str,
    scope: str,
    limit_n: int,
    semantic_weight: float,
    min_score: float,
    total: int,
    returned: int,
    elapsed_ms: int,
    top: list[dict],
) -> int:
    with _write_lock:
        conn = _connect()
        try:
            cursor = conn.execute(
                "INSERT INTO recall_run (q, mode, scope, limit_n, semantic_weight, min_score,"
                " total, returned, elapsed_ms, top_json, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(q or "")[:500],
                    str(mode or "auto"),
                    str(scope or "all"),
                    int(limit_n),
                    float(semantic_weight),
                    float(min_score),
                    int(total),
                    int(returned),
                    int(elapsed_ms),
                    _dump_list(top),
                    _now(),
                ),
            )
            conn.execute(
                "DELETE FROM recall_run WHERE id NOT IN"
                " (SELECT id FROM recall_run ORDER BY id DESC LIMIT 50)"
            )
            conn.commit()
            return int(cursor.lastrowid)
        finally:
            conn.close()


def recall_runs(limit: int = 20) -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM recall_run ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
        ).fetchall()
    finally:
        conn.close()
    return [
        {
            "id": int(row["id"]),
            "q": row["q"] or "",
            "mode": row["mode"] or "auto",
            "scope": row["scope"] or "all",
            "limit": int(row["limit_n"] or 0),
            "semantic_weight": float(row["semantic_weight"] or 0),
            "min_score": float(row["min_score"] or 0),
            "total": int(row["total"] or 0),
            "returned": int(row["returned"] or 0),
            "elapsed_ms": int(row["elapsed_ms"] or 0),
            "created_at": row["created_at"] or "",
            "top": _load_json(row["top_json"], []),
        }
        for row in rows
    ]


def clear_recall_runs() -> int:
    with _write_lock:
        conn = _connect()
        try:
            cursor = conn.execute("DELETE FROM recall_run")
            conn.commit()
            return int(cursor.rowcount or 0)
        finally:
            conn.close()


def _case_row(row) -> dict:
    return {
        "id": int(row["id"]),
        "q": row["q"] or "",
        "expected": row["expected"] or "",
        "mode": row["mode"] or "auto",
        "scope": row["scope"] or "all",
        "limit": int(row["limit_n"] or 0),
        "semantic_weight": float(row["semantic_weight"] or 0),
        "min_score": float(row["min_score"] or 0),
        "created_at": row["created_at"] or "",
        "updated_at": row["updated_at"] or "",
    }


def add_recall_case(
    q: str,
    expected: str = "",
    mode: str = "auto",
    scope: str = "all",
    limit_n: int = 6,
    semantic_weight: float = 0.62,
    min_score: float = 0.0,
) -> dict:
    now = _now()
    with _write_lock:
        conn = _connect()
        try:
            cursor = conn.execute(
                "INSERT INTO recall_case (q, expected, mode, scope, limit_n, semantic_weight,"
                " min_score, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(q or "")[:500],
                    str(expected or "")[:200],
                    str(mode or "auto"),
                    str(scope or "all"),
                    int(limit_n),
                    float(semantic_weight),
                    float(min_score),
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM recall_case WHERE id = ?", (int(cursor.lastrowid),)
            ).fetchone()
            conn.commit()
        finally:
            conn.close()
    return _case_row(row)


def recall_cases(limit: int = 50) -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM recall_case ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
        ).fetchall()
    finally:
        conn.close()
    return [_case_row(row) for row in rows]


def recall_case_count() -> int:
    conn = _connect()
    try:
        row = conn.execute("SELECT COUNT(*) AS n FROM recall_case").fetchone()
    finally:
        conn.close()
    return int(row["n"] or 0)


def recall_cases_by_ids(ids: list[int] | None = None, limit: int = 30) -> list[dict]:
    conn = _connect()
    try:
        if ids:
            clean = [int(item) for item in ids if str(item).lstrip("-").isdigit()]
            if not clean:
                return []
            placeholders = ",".join("?" for _ in clean)
            rows = conn.execute(
                f"SELECT * FROM recall_case WHERE id IN ({placeholders}) ORDER BY id", clean
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM recall_case ORDER BY id LIMIT ?", (max(1, int(limit)),)
            ).fetchall()
    finally:
        conn.close()
    return [_case_row(row) for row in rows]


def delete_recall_case(case_id: int) -> bool:
    with _write_lock:
        conn = _connect()
        try:
            cursor = conn.execute("DELETE FROM recall_case WHERE id = ?", (int(case_id),))
            conn.commit()
            return cursor.rowcount > 0
        finally:
            conn.close()


# ---------- 统一审计事件 ----------


def record_event(path: str = "", kind: str = "", payload: dict | None = None, model: str = "") -> bool:
    """写一条 report_events；失败只记 warning，绝不阻断主操作。"""
    # 兼容两种调用形态：record_event("", "kind", payload) 与 record_event("kind", payload)。
    if isinstance(kind, dict) and payload is None:
        path, kind, payload = "", str(path or ""), kind
    elif not kind and isinstance(payload, dict) and path:
        path, kind = "", str(path or "")
    try:
        with _write_lock:
            conn = _connect()
            try:
                _record_event(conn, path or "", str(kind or ""), payload or {}, model or "")
                conn.commit()
                return True
            finally:
                conn.close()
    except Exception as exc:  # noqa: BLE001 - 审计失败不能影响主流程
        logger.warning("写审计事件失败 %s：%s", kind, exc)
        return False
