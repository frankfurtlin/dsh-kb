"""LLM Wiki v3 扩展存储：事实 / 缺口 / 冲突 / 来源笔记 / 运行账本 / 回验记录。

与 `wiki.py` / `wiki_meta.py` 同属 kb_store 门面；表结构在 `schema.py`。
这里只做 SQL 与 JSON 编解码，归一化/业务规则放在 `kb_wiki/*`。
"""

from __future__ import annotations

import json

from .db import _now, connect

__all__ = [
    "wiki_facts",
    "insert_wiki_fact",
    "update_wiki_fact",
    "wiki_question_rows",
    "add_wiki_question",
    "update_wiki_question",
    "wiki_conflict_rows",
    "add_wiki_conflict",
    "update_wiki_conflict",
    "wiki_note",
    "wiki_notes",
    "save_wiki_note",
    "wiki_note_outdated",
    "create_wiki_run",
    "update_wiki_run",
    "add_wiki_run_usage",
    "finish_wiki_run",
    "wiki_runs",
    "wiki_run",
    "wiki_verification",
    "save_wiki_verification",
    "wiki_ext_stats",
]


def _load_json(raw: str, fallback):
    try:
        value = json.loads(raw or "")
    except (TypeError, ValueError):
        return fallback
    return value if isinstance(value, type(fallback)) else fallback


# ---------------------------------------------------------------- facts


def wiki_facts(
    article_slug: str = "",
    statuses: tuple[str, ...] = ("active",),
    limit: int = 500,
) -> list[dict]:
    clauses, params = [], []
    if article_slug:
        clauses.append("article_slug = ?")
        params.append(article_slug)
    if statuses:
        marks = ",".join("?" for _ in statuses)
        clauses.append(f"status IN ({marks})")
        params.extend(statuses)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    conn = connect()
    try:
        rows = conn.execute(
            f"SELECT * FROM wiki_fact {where} ORDER BY article_slug, fact_key, id LIMIT ?",
            [*params, max(1, int(limit))],
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def insert_wiki_fact(
    article_slug: str,
    fact_key: str,
    *,
    claim: str = "",
    value: str = "",
    unit: str = "",
    basis: str = "",
    period: str = "",
    source_path: str = "",
    source_title: str = "",
    as_of: str = "",
    valid_from: str = "",
    valid_to: str = "",
    status: str = "active",
) -> int:
    now = _now()
    conn = connect()
    try:
        cursor = conn.execute(
            "INSERT INTO wiki_fact (article_slug, fact_key, claim, value, unit, basis, period,"
            " source_path, source_title, as_of, valid_from, valid_to, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                article_slug, fact_key, claim, value, unit, basis, period,
                source_path, source_title, as_of, valid_from, valid_to, status, now, now,
            ),
        )
        conn.commit()
        return int(cursor.lastrowid)
    finally:
        conn.close()


def update_wiki_fact(fact_id: int, **fields) -> None:
    allowed = {
        "claim", "value", "unit", "basis", "period", "source_path", "source_title",
        "as_of", "valid_from", "valid_to", "status",
    }
    updates = [(key, fields[key]) for key in allowed if key in fields]
    if not updates:
        return
    assignments = ", ".join(f"{key} = ?" for key, _ in updates)
    conn = connect()
    try:
        conn.execute(
            f"UPDATE wiki_fact SET {assignments}, updated_at = ? WHERE id = ?",
            [*(value for _, value in updates), _now(), int(fact_id)],
        )
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------------------ questions


def wiki_question_rows(
    article_slug: str = "",
    statuses: tuple[str, ...] = ("open",),
    limit: int = 300,
) -> list[dict]:
    clauses, params = [], []
    if article_slug:
        clauses.append("article_slug = ?")
        params.append(article_slug)
    if statuses:
        marks = ",".join("?" for _ in statuses)
        clauses.append(f"status IN ({marks})")
        params.extend(statuses)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    conn = connect()
    try:
        rows = conn.execute(
            f"SELECT * FROM wiki_question {where} ORDER BY id DESC LIMIT ?",
            [*params, max(1, int(limit))],
        ).fetchall()
    finally:
        conn.close()
    out = []
    for row in rows:
        item = dict(row)
        item["answer_sources"] = _load_json(item.get("answer_sources"), [])
        out.append(item)
    return out


def add_wiki_question(article_slug: str, question: str, source_path: str = "") -> int | None:
    question = str(question or "").strip()
    if not question:
        return None
    now = _now()
    conn = connect()
    try:
        conn.execute(
            "INSERT OR IGNORE INTO wiki_question"
            " (article_slug, source_path, question, status, answer, answer_sources, created_at, updated_at)"
            " VALUES (?, ?, ?, 'open', '', '[]', ?, ?)",
            (str(article_slug or ""), str(source_path or ""), question[:600], now, now),
        )
        row = conn.execute(
            "SELECT id FROM wiki_question WHERE article_slug = ? AND question = ?",
            (str(article_slug or ""), question[:600]),
        ).fetchone()
        conn.commit()
        return int(row["id"]) if row else None
    finally:
        conn.close()


def update_wiki_question(
    question_id: int,
    status: str,
    answer: str = "",
    answer_sources: list[str] | None = None,
) -> None:
    conn = connect()
    try:
        conn.execute(
            "UPDATE wiki_question SET status = ?, answer = ?, answer_sources = ?, updated_at = ?"
            " WHERE id = ?",
            (
                status,
                str(answer or "")[:4000],
                json.dumps(answer_sources or [], ensure_ascii=False),
                _now(),
                int(question_id),
            ),
        )
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------------------ conflicts


def wiki_conflict_rows(
    article_slug: str = "",
    statuses: tuple[str, ...] = ("open",),
    limit: int = 300,
) -> list[dict]:
    clauses, params = [], []
    if article_slug:
        clauses.append("article_slug = ?")
        params.append(article_slug)
    if statuses:
        marks = ",".join("?" for _ in statuses)
        clauses.append(f"status IN ({marks})")
        params.extend(statuses)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    conn = connect()
    try:
        rows = conn.execute(
            f"SELECT * FROM wiki_conflict {where} ORDER BY id DESC LIMIT ?",
            [*params, max(1, int(limit))],
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def add_wiki_conflict(
    article_slug: str,
    *,
    topic: str = "",
    claim_a: str = "",
    claim_b: str = "",
    source_a: str = "",
    source_b: str = "",
    evidence: str = "",
    other_slug: str = "",
) -> int:
    now = _now()
    topic = str(topic or "").strip()[:300]
    claim_a = str(claim_a or "").strip()[:1200]
    claim_b = str(claim_b or "").strip()[:1200]
    conn = connect()
    try:
        existing = conn.execute(
            "SELECT id FROM wiki_conflict WHERE article_slug = ? AND topic = ?"
            " AND claim_a = ? AND claim_b = ? AND status = 'open' LIMIT 1",
            (str(article_slug or ""), topic, claim_a, claim_b),
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE wiki_conflict SET evidence = ?, updated_at = ? WHERE id = ?",
                (str(evidence or "")[:1000], now, existing["id"]),
            )
            conn.commit()
            return int(existing["id"])
        cursor = conn.execute(
            "INSERT INTO wiki_conflict (article_slug, other_slug, topic, claim_a, claim_b,"
            " source_a, source_b, evidence, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
            (
                str(article_slug or ""), str(other_slug or ""), topic, claim_a, claim_b,
                str(source_a or ""), str(source_b or ""), str(evidence or "")[:1000], now, now,
            ),
        )
        conn.commit()
        return int(cursor.lastrowid)
    finally:
        conn.close()


def update_wiki_conflict(conflict_id: int, status: str) -> None:
    conn = connect()
    try:
        conn.execute(
            "UPDATE wiki_conflict SET status = ?, updated_at = ? WHERE id = ?",
            (status, _now(), int(conflict_id)),
        )
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------------- source notes


def wiki_note(source_path: str) -> dict | None:
    conn = connect()
    try:
        row = conn.execute(
            "SELECT * FROM wiki_source_note WHERE source_path = ?", (source_path,)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    item = dict(row)
    item["payload"] = _load_json(item.get("payload"), {})
    return item


def wiki_notes(source_paths: list[str]) -> dict[str, dict]:
    paths = [path for path in dict.fromkeys(source_paths or []) if path]
    if not paths:
        return {}
    marks = ",".join("?" for _ in paths)
    conn = connect()
    try:
        rows = conn.execute(
            f"SELECT * FROM wiki_source_note WHERE source_path IN ({marks})", paths
        ).fetchall()
    finally:
        conn.close()
    out: dict[str, dict] = {}
    for row in rows:
        item = dict(row)
        item["payload"] = _load_json(item.get("payload"), {})
        out[item["source_path"]] = item
    return out


def save_wiki_note(
    source_path: str,
    content_hash: str,
    model: str,
    summary: str,
    payload: dict,
) -> None:
    now = _now()
    conn = connect()
    try:
        conn.execute(
            "INSERT INTO wiki_source_note"
            " (source_path, content_hash, model, summary, payload, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(source_path) DO UPDATE SET content_hash = excluded.content_hash,"
            " model = excluded.model, summary = excluded.summary, payload = excluded.payload,"
            " updated_at = excluded.updated_at",
            (
                source_path, str(content_hash or ""), str(model or ""),
                str(summary or "")[:4000],
                json.dumps(payload or {}, ensure_ascii=False), now, now,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def wiki_note_outdated(limit: int = 10) -> list[dict]:
    """还缺笔记、或报告内容指纹变了的来源（按日期倒序）。"""
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT r.path, r.title, r.date, COALESCE(r.content_hash, '') AS content_hash"
            " FROM reports r LEFT JOIN wiki_source_note n ON n.source_path = r.path"
            " WHERE n.source_path IS NULL OR n.content_hash != COALESCE(r.content_hash, '')"
            " ORDER BY r.date DESC, r.path LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------- runs


def create_wiki_run(
    kind: str,
    article_slug: str = "",
    total: int = 0,
    budget_tokens: int = 0,
    stage: str = "",
) -> int:
    now = _now()
    conn = connect()
    try:
        cursor = conn.execute(
            "INSERT INTO wiki_run (kind, article_slug, state, stage, done, total,"
            " budget_tokens, spent_input, spent_output, detail, error, started_at, finished_at)"
            " VALUES (?, ?, 'running', ?, 0, ?, ?, 0, 0, '{}', '', ?, '')",
            (str(kind or ""), str(article_slug or ""), str(stage or ""), int(total or 0),
             max(0, int(budget_tokens or 0)), now),
        )
        conn.commit()
        return int(cursor.lastrowid)
    finally:
        conn.close()


def update_wiki_run(run_id: int, **fields) -> None:
    allowed = {"state", "stage", "done", "total", "error", "detail", "spent_input", "spent_output"}
    updates = []
    for key in allowed:
        if key not in fields:
            continue
        value = fields[key]
        if key == "detail" and not isinstance(value, str):
            value = json.dumps(value or {}, ensure_ascii=False)
        updates.append((key, value))
    if not updates:
        return
    assignments = ", ".join(f"{key} = ?" for key, _ in updates)
    conn = connect()
    try:
        conn.execute(
            f"UPDATE wiki_run SET {assignments} WHERE id = ?",
            [*(value for _, value in updates), int(run_id)],
        )
        conn.commit()
    finally:
        conn.close()


def add_wiki_run_usage(run_id: int, input_tokens: int, output_tokens: int, stage: str = "") -> None:
    conn = connect()
    try:
        conn.execute(
            "UPDATE wiki_run SET spent_input = spent_input + ?, spent_output = spent_output + ?,"
            " stage = CASE WHEN ? != '' THEN ? ELSE stage END WHERE id = ?",
            (max(0, int(input_tokens)), max(0, int(output_tokens)), str(stage or ""),
             str(stage or ""), int(run_id)),
        )
        conn.commit()
    finally:
        conn.close()


def finish_wiki_run(
    run_id: int,
    state: str,
    error: str = "",
    detail: dict | None = None,
) -> None:
    conn = connect()
    try:
        if detail is None:
            conn.execute(
                "UPDATE wiki_run SET state = ?, error = ?, finished_at = ? WHERE id = ?",
                (str(state), str(error or "")[:1000], _now(), int(run_id)),
            )
        else:
            conn.execute(
                "UPDATE wiki_run SET state = ?, error = ?, detail = ?, finished_at = ? WHERE id = ?",
                (
                    str(state), str(error or "")[:1000],
                    json.dumps(detail, ensure_ascii=False), _now(), int(run_id),
                ),
            )
        conn.commit()
    finally:
        conn.close()


def _run_row(row) -> dict:
    item = dict(row)
    item["detail"] = _load_json(item.get("detail"), {})
    return item


def wiki_runs(limit: int = 20, kind: str = "", article_slug: str = "") -> list[dict]:
    clauses, params = [], []
    if kind:
        clauses.append("kind = ?")
        params.append(kind)
    if article_slug:
        clauses.append("article_slug = ?")
        params.append(article_slug)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    conn = connect()
    try:
        rows = conn.execute(
            f"SELECT * FROM wiki_run {where} ORDER BY id DESC LIMIT ?",
            [*params, max(1, int(limit))],
        ).fetchall()
    finally:
        conn.close()
    return [_run_row(row) for row in rows]


def wiki_run(run_id: int) -> dict | None:
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM wiki_run WHERE id = ?", (int(run_id),)).fetchone()
    finally:
        conn.close()
    return _run_row(row) if row else None


# --------------------------------------------------------- verification


def wiki_verification(article_slug: str) -> dict | None:
    conn = connect()
    try:
        row = conn.execute(
            "SELECT * FROM wiki_verification WHERE article_slug = ?", (article_slug,)
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def save_wiki_verification(
    article_slug: str,
    source_hash: str,
    model: str,
    issues: int,
    summary: str,
) -> None:
    conn = connect()
    try:
        conn.execute(
            "INSERT INTO wiki_verification"
            " (article_slug, source_hash, verified_at, model, issues, summary)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(article_slug) DO UPDATE SET source_hash = excluded.source_hash,"
            " verified_at = excluded.verified_at, model = excluded.model,"
            " issues = excluded.issues, summary = excluded.summary",
            (
                article_slug, str(source_hash or ""), _now(), str(model or ""),
                max(0, int(issues or 0)), str(summary or "")[:2000],
            ),
        )
        conn.commit()
    finally:
        conn.close()


# --------------------------------------------------------------- stats


def wiki_ext_stats(article_slug: str = "") -> dict:
    clauses, params = [], []
    if article_slug:
        clauses.append("article_slug = ?")
        params.append(article_slug)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    conn = connect()
    try:
        active_facts = conn.execute(
            f"SELECT COUNT(*) FROM wiki_fact {where}" + (" AND " if where else "WHERE ") + "status = 'active'",
            params,
        ).fetchone()[0]
        open_questions = conn.execute(
            f"SELECT COUNT(*) FROM wiki_question {where}" + (" AND " if where else "WHERE ") + "status IN ('open','unresolvable')",
            params,
        ).fetchone()[0]
        open_conflicts = conn.execute(
            f"SELECT COUNT(*) FROM wiki_conflict {where}" + (" AND " if where else "WHERE ") + "status = 'open'",
            params,
        ).fetchone()[0]
        notes = conn.execute("SELECT COUNT(*) FROM wiki_source_note").fetchone()[0]
        runs = conn.execute("SELECT COUNT(*) FROM wiki_run").fetchone()[0]
    finally:
        conn.close()
    return {
        "facts": int(active_facts or 0),
        "questions": int(open_questions or 0),
        "conflicts": int(open_conflicts or 0),
        "notes": int(notes or 0),
        "runs": int(runs or 0),
    }
