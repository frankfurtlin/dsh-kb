"""LLM Wiki 文章：作业、版本、变更日志、互链、关系与锚点。"""

from __future__ import annotations

import datetime as _dt
import json
import re

from .reports import overview
from .db import _like, _now, connect

# 这些动作是回填/维护产生的簿记，不是「这一页发生过什么」；
# 一次回填能写 400+ 条（563 条里 418 条是 relation），会把时间线冲淡。
_MAINTENANCE_ACTIONS = ("relation", "link")

__all__ = [
    "record_wiki_job",
    "wiki_reset_stale_jobs",
    "wiki_prune_jobs",
    "wiki_prune_change_log",
    "wiki_article_versions",
    "wiki_bump_view",
    "wiki_change_log",
    "wiki_log_change",
    "wiki_backlinks",
    "wiki_outgoing_links",
    "set_wiki_quality",
    "set_wiki_body",
    "wiki_relations_bulk",
    "wiki_relations",
    "set_wiki_relations",
    "set_wiki_anchors",]

def record_wiki_job(slug: str, status: str, error: str = "") -> None:
    now = _now()
    conn = connect()
    try:
        conn.execute(
            "INSERT INTO wiki_article_job (slug, status, attempts, error, created_at, updated_at) "
            "VALUES (?, ?, 1, ?, ?, ?) "
            "ON CONFLICT(slug) DO UPDATE SET status=excluded.status, attempts=attempts+1, "
            "error=excluded.error, updated_at=excluded.updated_at",
            (slug, status, error[:500], now, now),
        )
        conn.commit()
    finally:
        conn.close()


def wiki_reset_stale_jobs(older_than_seconds: int = 1800) -> int:
    """把卡在 running 的作业复位为 failed。

    进程被杀（重启、OOM）时 `running` 会永远留着——实测有一条从 12-03 挂到现在。
    启动时调用一次即可。
    """
    cutoff = (_dt.datetime.now() - _dt.timedelta(seconds=older_than_seconds)).strftime("%Y-%m-%dT%H:%M:%S")
    conn = connect()
    try:
        cursor = conn.execute(
            "UPDATE wiki_article_job SET status = 'failed', error = '进程中断（重启复位）', updated_at = ?"
            " WHERE status = 'running' AND updated_at < ?",
            (_now(), cutoff),
        )
        conn.commit()
        return cursor.rowcount or 0
    finally:
        conn.close()


def wiki_prune_jobs(keep: int = 200) -> int:
    """清理作业表：先删掉文章已不存在的 done 行，再按上限只留最近的。

    表主键是 slug（一个 slug 一行），所以 618 条 done 其实是 618 个历史 slug。
    failed / running 一律保留——那是排障线索。
    """
    removed = 0
    conn = connect()
    try:
        removed += conn.execute(
            "DELETE FROM wiki_article_job WHERE status = 'done'"
            " AND slug NOT IN (SELECT slug FROM wiki_article)"
        ).rowcount or 0
        removed += conn.execute(
            "DELETE FROM wiki_article_job WHERE status = 'done' AND slug NOT IN"
            " (SELECT slug FROM wiki_article_job WHERE status = 'done'"
            "  ORDER BY updated_at DESC LIMIT ?)",
            (max(0, keep),),
        ).rowcount or 0
        conn.commit()
        return removed
    finally:
        conn.close()


def wiki_prune_change_log(
    per_slug: int = 20, global_cap: int = 2000, maintenance_keep: int = 2
) -> int:
    """裁剪变更日志，三步：
    1. 维护类动作（relation / link）每页只留最近 `maintenance_keep` 条；
    2. 每页总量不超过 `per_slug`（保留最近的）；
    3. 全表不超过 `global_cap`。
    """
    marks = ",".join("?" for _ in _MAINTENANCE_ACTIONS)
    conn = connect()
    try:
        removed = conn.execute(
            f"DELETE FROM wiki_change_log WHERE action IN ({marks}) AND id NOT IN"
            " (SELECT c1.id FROM wiki_change_log c1 WHERE c1.slug = wiki_change_log.slug"
            f"   AND c1.action IN ({marks}) ORDER BY c1.id DESC LIMIT ?)",
            (*_MAINTENANCE_ACTIONS, *_MAINTENANCE_ACTIONS, max(0, maintenance_keep)),
        ).rowcount or 0
        removed += conn.execute(
            "DELETE FROM wiki_change_log WHERE id NOT IN"
            " (SELECT c1.id FROM wiki_change_log c1 WHERE c1.slug = wiki_change_log.slug"
            "  ORDER BY c1.id DESC LIMIT ?)",
            (max(1, per_slug),),
        ).rowcount or 0
        removed += conn.execute(
            "DELETE FROM wiki_change_log WHERE id NOT IN"
            " (SELECT id FROM wiki_change_log ORDER BY id DESC LIMIT ?)",
            (max(1, global_cap),),
        ).rowcount or 0
        conn.commit()
        return removed
    finally:
        conn.close()


def wiki_article_versions(slug: str, limit: int = 5) -> list[dict]:
    """历史版本（最新在前）——重写前的旧稿，用于「上一版」与回滚。"""
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT id, slug, title, overview, body_md, source_hash, source_count, quality,"
            " model, generated_at, archived_at FROM wiki_article_version"
            " WHERE slug = ? ORDER BY id DESC LIMIT ?",
            (slug, max(1, limit)),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def wiki_bump_view(slug: str) -> None:
    """记一次阅读：衰减排序（forgetting curve）靠它。"""
    conn = connect()
    try:
        conn.execute(
            "UPDATE wiki_article SET views = views + 1, last_viewed_at = ? WHERE slug = ?",
            (_now(), slug),
        )
        conn.commit()
    finally:
        conn.close()


def wiki_change_log(limit: int = 200, slug: str = "") -> list[dict]:
    """变更日志（最新在前）：generate / rewrite / lint / archive / answer。"""
    conn = connect()
    try:
        if slug:
            rows = conn.execute(
                "SELECT * FROM wiki_change_log WHERE slug = ? ORDER BY id DESC LIMIT ?",
                (slug, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM wiki_change_log ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def wiki_log_change(slug: str, action: str, detail: str = "") -> None:
    conn = connect()
    try:
        conn.execute(
            "INSERT INTO wiki_change_log (slug, action, detail, created_at) VALUES (?, ?, ?, ?)",
            (slug, action, detail[:400], _now()),
        )
        conn.commit()
    finally:
        conn.close()


def wiki_backlinks(slug: str, limit: int = 12) -> list[dict]:
    """哪些文章在正文里引用了这一篇。"""
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT a.slug, a.title, a.kind FROM wiki_article_link l"
            " JOIN wiki_article a ON a.id = l.article_id"
            " WHERE l.target_slug = ? AND a.state != 'archived'"
            " ORDER BY a.updated_at DESC LIMIT ?",
            (slug, limit),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def wiki_outgoing_links(slug: str) -> list[str]:
    conn = connect()
    try:
        row = conn.execute("SELECT id FROM wiki_article WHERE slug = ?", (slug,)).fetchone()
        if not row:
            return []
        return [
            item["target_slug"]
            for item in conn.execute(
                "SELECT target_slug FROM wiki_article_link WHERE article_id = ?", (row["id"],)
            )
        ]
    finally:
        conn.close()


def set_wiki_quality(slug: str, quality: float, links: int = 0) -> None:
    """回填质量分（也给旧文章补算用）。"""
    conn = connect()
    try:
        conn.execute(
            "UPDATE wiki_article SET quality = ?, updated_at = ? WHERE slug = ?",
            (float(quality or 0), _now(), slug),
        )
        conn.commit()
    finally:
        conn.close()


def set_wiki_body(slug: str, body_md: str, links: list[str] | None = None) -> bool:
    """只改正文与出链（回填互链用，不动来源与版本）。"""
    conn = connect()
    try:
        row = conn.execute("SELECT id FROM wiki_article WHERE slug = ?", (slug,)).fetchone()
        if not row:
            return False
        conn.execute(
            "UPDATE wiki_article SET body_md = ?, updated_at = ? WHERE slug = ?",
            (body_md, _now(), slug),
        )
        if links is not None:
            conn.execute("DELETE FROM wiki_article_link WHERE article_id = ?", (row["id"],))
            for target in sorted(set(links)):
                conn.execute(
                    "INSERT OR IGNORE INTO wiki_article_link (article_id, target_slug) VALUES (?, ?)",
                    (row["id"], target),
                )
        conn.commit()
        return True
    finally:
        conn.close()


def wiki_relations_bulk() -> dict[str, list[dict]]:
    """一次取回所有出边，按 source_slug 分组（导出用，避免逐篇查）。"""
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT r.*, a.title AS target_title FROM wiki_relation r"
            " LEFT JOIN wiki_article a ON a.slug = r.target_slug"
            " ORDER BY r.source_slug, r.confidence DESC, r.created_at DESC"
        ).fetchall()
    finally:
        conn.close()
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        item = dict(row)
        grouped.setdefault(item["source_slug"], []).append(item)
    return grouped


def wiki_relations(slug: str, incoming: bool = False) -> list[dict]:
    """有类型的关系：默认出边（这篇指向谁），incoming=True 时返回入边。"""
    conn = connect()
    try:
        if incoming:
            rows = conn.execute(
                "SELECT r.*, a.title AS source_title FROM wiki_relation r"
                " LEFT JOIN wiki_article a ON a.slug = r.source_slug"
                " WHERE r.target_slug = ? ORDER BY r.confidence DESC, r.created_at DESC",
                (slug,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT r.*, a.title AS target_title FROM wiki_relation r"
                " LEFT JOIN wiki_article a ON a.slug = r.target_slug"
                " WHERE r.source_slug = ? ORDER BY r.confidence DESC, r.created_at DESC",
                (slug,),
            ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def set_wiki_relations(slug: str, relations: list[dict]) -> None:
    """整体替换某个页面的关系行（回填用）。"""
    conn = connect()
    try:
        row = conn.execute("SELECT id FROM wiki_article WHERE slug = ?", (slug,)).fetchone()
        if not row:
            return
        conn.execute("DELETE FROM wiki_relation WHERE source_slug = ?", (slug,))
        now = _now()
        for rel in relations:
            target = (rel.get("target") or "").strip()
            if not target or target == slug:
                continue
            conn.execute(
                "INSERT OR REPLACE INTO wiki_relation"
                " (source_slug, target_slug, kind, confidence, evidence, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (slug, target, rel.get("kind") or "related", float(rel.get("confidence") or 0.5),
                 (rel.get("evidence") or "")[:200], now),
            )
        conn.commit()
    finally:
        conn.close()


def set_wiki_anchors(slug: str, anchors: dict) -> None:
    """回填引用锚点（不触发重写）。"""
    conn = connect()
    try:
        conn.execute(
            "UPDATE wiki_article SET citation_anchors = ? WHERE slug = ?",
            (json.dumps(anchors or {}, ensure_ascii=False), slug),
        )
        conn.commit()
    finally:
        conn.close()
