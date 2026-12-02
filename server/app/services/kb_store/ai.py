"""AI sidecar：摘要/标签/实体的补全队列与分类进度。"""

from __future__ import annotations

import json

from .tags import _normalize_tags, _rebuild_report_tags, _refresh_tag_counts, _tag_list
from .core import CLASSIFY_VERSION
from .db import _connect, _now, _record_event

__all__ = [
    "AI_VERSION",
    "ai_stats",
    "next_pending",
    "set_ai",
    "set_ai_error",
    "classify_stats",
    "next_pending_classify",
    "set_classify",
    "set_classify_error",
]

AI_VERSION = 1


def ai_stats() -> dict:
    """AI 抽取进度：已生成/待处理/失败/总数。"""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS total,"
            " SUM(CASE WHEN ai_version >= ? THEN 1 ELSE 0 END) AS enriched,"
            " SUM(CASE WHEN ai_version < ? AND ai_error != '' THEN 1 ELSE 0 END) AS failed"
            " FROM reports",
            (AI_VERSION, AI_VERSION),
        ).fetchone()
    finally:
        conn.close()
    total = int(row["total"] or 0)
    enriched = int(row["enriched"] or 0)
    failed = int(row["failed"] or 0)
    return {
        "total": total,
        "enriched": enriched,
        "failed": failed,
        "pending": max(0, total - enriched - failed),
        "version": AI_VERSION,
    }


def next_pending(limit: int = 3, *, include_failed: bool = False) -> list[dict]:
    """取一批待抽取的报告（含正文/摘要），失败记录默认跳过，避免反复重试。"""
    if limit <= 0:
        return []
    clause = "ai_version < ?" + ("" if include_failed else " AND ai_error = ''")
    conn = _connect()
    try:
        rows = conn.execute(
            f"SELECT path, title, category, series, date, summary, body FROM reports"
            f" WHERE {clause} ORDER BY ai_at ASC, mtime DESC LIMIT ?",
            [AI_VERSION, int(limit)],
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def set_ai(path: str, payload: dict, model: str = "") -> None:
    """写入抽取结果；调用方保证 payload 已清洗。同时落标签关系与变更轨迹。"""
    tags_json = json.dumps(_normalize_tags(payload.get("tags")), ensure_ascii=False)
    now = _now()
    conn = _connect()
    try:
        conn.execute(
            "UPDATE reports SET summary_ai = ?, key_points = ?, entities = ?, tags = ?,"
            " ai_version = ?, ai_at = ?, ai_model = ?, ai_error = '', updated_at = ? WHERE path = ?",
            (
                str(payload.get("summary_ai") or "")[:400],
                json.dumps(payload.get("key_points") or [], ensure_ascii=False),
                json.dumps(payload.get("entities") or [], ensure_ascii=False),
                tags_json,
                int(payload.get("ai_version") or AI_VERSION),
                now,
                str(model or "")[:120],
                now,
                path,
            ),
        )
        _rebuild_report_tags(conn, path, tags_json)
        _refresh_tag_counts(conn)
        _record_event(
            conn,
            path,
            "ai_enrich",
            {
                "tags": _tag_list(tags_json),
                "summary_len": len(str(payload.get("summary_ai") or "")),
                "ai_version": int(payload.get("ai_version") or AI_VERSION),
            },
            model=model,
        )
        conn.commit()
    finally:
        conn.close()


def set_ai_error(path: str, message: str) -> None:
    conn = _connect()
    try:
        conn.execute(
            "UPDATE reports SET ai_error = ?, ai_at = ?, updated_at = ? WHERE path = ?",
            (str(message)[:300], _now(), _now(), path),
        )
        _record_event(conn, path, "ai_error", {"error": str(message)[:300]})
        conn.commit()
    finally:
        conn.close()


def classify_stats() -> dict:
    """AI 分类进度。"""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS total,"
            " SUM(CASE WHEN classify_version >= ? THEN 1 ELSE 0 END) AS classified,"
            " SUM(CASE WHEN classify_version < ? AND classify_error != '' THEN 1 ELSE 0 END) AS failed"
            " FROM reports",
            (CLASSIFY_VERSION, CLASSIFY_VERSION),
        ).fetchone()
    finally:
        conn.close()
    total = int(row["total"] or 0)
    classified = int(row["classified"] or 0)
    failed = int(row["failed"] or 0)
    return {
        "total": total,
        "classified": classified,
        "failed": failed,
        "pending": max(0, total - classified - failed),
        "version": CLASSIFY_VERSION,
    }


def next_pending_classify(limit: int = 3, *, include_failed: bool = False) -> list[dict]:
    """取一批待分类报告；给模型只需标题/日期/规则分类/标签/摘要，不用全文。"""
    if limit <= 0:
        return []
    clause = (
        "classify_version < ? AND category_pinned = 0"
        + ("" if include_failed else " AND classify_error = ''")
    )
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT path, title, date, category, series, category_rule, series_rule,"
            " tags, summary_ai, summary FROM reports"
            f" WHERE {clause} ORDER BY classify_at ASC, mtime DESC LIMIT ?",
            [CLASSIFY_VERSION, int(limit)],
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def set_classify(path: str, payload: dict, model: str = "") -> dict | None:
    """写入 AI 分类并把 category/series 切到生效值（人工覆盖尚未实现，AI 优先于规则）。"""
    from app.services import kb_index

    category = str(payload.get("category") or "").strip()
    if category not in kb_index.CATEGORIES:
        raise ValueError(f"分类不在允许枚举内：{category!r}")
    series = " ".join(str(payload.get("series") or "").split())[:40]
    reason = " ".join(str(payload.get("reason") or "").split())[:60]
    now = _now()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT category, series FROM reports WHERE path = ?", (path,)
        ).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE reports SET category = ?, series = ?, category_ai = ?, series_ai = ?,"
            " classify_version = ?, classify_at = ?, classify_model = ?, classify_error = '',"
            " updated_at = ? WHERE path = ?",
            (category, series, category, series, CLASSIFY_VERSION, now, str(model or "")[:120], now, path),
        )
        before = {"category": row["category"], "series": row["series"]}
        after = {"category": category, "series": series}
        if before != after:
            _record_event(
                conn,
                path,
                "classify",
                {"from": before, "to": after, "reason": reason, "source": "ai"},
                model=model,
            )
        conn.commit()
    finally:
        conn.close()
    return {"path": path, "category": category, "series": series}


def set_classify_error(path: str, message: str) -> None:
    conn = _connect()
    try:
        conn.execute(
            "UPDATE reports SET classify_error = ?, classify_at = ?, updated_at = ? WHERE path = ?",
            (str(message)[:300], _now(), _now(), path),
        )
        _record_event(conn, path, "classify_error", {"error": str(message)[:300]})
        conn.commit()
    finally:
        conn.close()
