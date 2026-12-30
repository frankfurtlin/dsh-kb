"""标签：归一化、重建关系表、高频词表。"""

from __future__ import annotations

import json
import sqlite3

from .db import _connect, _like, _now

__all__ = [
    "normalize_tag",
    "tags_overview",
]

def normalize_tag(raw: str) -> str:
    """标签规范化：去 #、折叠空白、去掉控制字符，长度收敛到 48 字。"""
    value = str(raw or "").strip().lstrip("#").strip()
    value = " ".join(value.split())
    value = "".join(ch for ch in value if ch.isprintable())
    return value[:48]


def _normalize_tags(values) -> list[str]:
    """标签数组规范化 + 去重（保持首次出现顺序）。"""
    seen: list[str] = []
    for value in values or []:
        tag = normalize_tag(value)
        if tag and tag not in seen:
            seen.append(tag)
    return seen


def _tag_list(raw: str) -> list[str]:
    """把库里的 tags JSON 还原成去重后的规范化标签列表。"""
    try:
        values = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(values, list):
        return []
    return _normalize_tags(values)


def _rebuild_report_tags(conn: sqlite3.Connection, path: str, raw_tags: str = "", source: str = "ai") -> None:
    """把一篇报告的标签 JSON 落到 tags/report_tags（只改差异，幂等）。"""
    row = conn.execute("SELECT id, tags FROM reports WHERE path = ?", (path,)).fetchone()
    if row is None:
        return
    tags = _tag_list(raw_tags if raw_tags else row["tags"])
    now = _now()
    desired: dict[int, str] = {}
    for tag in tags:
        conn.execute(
            "INSERT INTO tags (name, created_at, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT(name) DO UPDATE SET updated_at = excluded.updated_at",
            (tag, now, now),
        )
        tag_id = conn.execute("SELECT id FROM tags WHERE name = ?", (tag,)).fetchone()["id"]
        desired[int(tag_id)] = source
    existing = {
        int(item["tag_id"]): str(item["source"] or "")
        for item in conn.execute(
            "SELECT tag_id, source FROM report_tags WHERE report_id = ?", (row["id"],)
        ).fetchall()
    }
    for tag_id in existing:
        if tag_id not in desired:
            conn.execute(
                "DELETE FROM report_tags WHERE report_id = ? AND tag_id = ?",
                (row["id"], tag_id),
            )
    for tag_id, tag_source in desired.items():
        if tag_id not in existing:
            conn.execute(
                "INSERT OR IGNORE INTO report_tags (report_id, tag_id, source, created_at)"
                " VALUES (?, ?, ?, ?)",
                (row["id"], tag_id, tag_source, now),
            )
        elif existing[tag_id] != tag_source:
            conn.execute(
                "UPDATE report_tags SET source = ? WHERE report_id = ? AND tag_id = ?",
                (tag_source, row["id"], tag_id),
            )


def _refresh_tag_counts(conn: sqlite3.Connection) -> None:
    conn.execute(
        "UPDATE tags SET reports = (SELECT COUNT(*) FROM report_tags WHERE report_tags.tag_id = tags.id)"
    )
    conn.execute("DELETE FROM tags WHERE reports = 0")


def tags_overview(keyword: str = "", limit: int = 200) -> list[dict]:
    """标签列表（按报告数倒序）；keyword 做前缀/包含匹配。"""
    conn = _connect()
    try:
        if keyword.strip():
            rows = conn.execute(
                "SELECT name, reports, updated_at FROM tags WHERE name LIKE ? ESCAPE '\\'"
                " ORDER BY reports DESC, name ASC LIMIT ?",
                (_like(keyword.strip()) + "%", int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT name, reports, updated_at FROM tags ORDER BY reports DESC, name ASC LIMIT ?",
                (int(limit),),
            ).fetchall()
    finally:
        conn.close()
    return [
        {"name": row["name"], "reports": int(row["reports"] or 0), "updated_at": row["updated_at"] or ""}
        for row in rows
        if int(row["reports"] or 0) > 0
    ]
