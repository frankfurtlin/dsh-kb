"""LLM Wiki 文章：列表、详情、写入、归档。"""

from __future__ import annotations

import re

from .reports import overview
from .db import _like, _now, connect

__all__ = [
    "wiki_article_stats",
    "wiki_article_list",
    "wiki_article_detail",
    "save_wiki_article",
    "mark_wiki_article_stale",
    "archive_wiki_article",
    "delete_wiki_article",
    "wiki_articles_live",
    "record_wiki_job",
]

def _article_row(row, sources=None) -> dict:
    item = {
        "slug": row["slug"],
        "title": row["title"],
        "kind": row["kind"],
        "subject": row["subject"],
        "overview": row["overview"],
        "body_md": row["body_md"],
        "source_hash": row["source_hash"],
        "state": row["state"],
        "model": row["model"],
        "takeaway_count": row["takeaway_count"],
        "source_count": row["source_count"],
        "generated_at": row["generated_at"],
        "updated_at": row["updated_at"],
    }
    if sources is not None:
        item["sources"] = sources
    return item


def wiki_article_stats() -> dict:
    conn = connect()
    try:
        # 跟列表口径对齐：归档的文章不算「在库篇数」，否则页面头说 260、列表只有 86。
        row = conn.execute(
            "SELECT COUNT(*) AS total, SUM(state='stale') AS stale, "
            "SUM(source_count) AS sources FROM wiki_article WHERE state != 'archived'"
        ).fetchone()
        jobs = conn.execute(
            "SELECT COUNT(*) AS n FROM wiki_article_job WHERE status IN ('pending','running')"
        ).fetchone()
        return {
            "articles": row["total"] or 0,
            "stale": row["stale"] or 0,
            "sources": row["sources"] or 0,
            "pending_jobs": jobs["n"] or 0,
        }
    finally:
        conn.close()


def wiki_article_list(
    kind: str = "", q: str = "", limit: int = 50, offset: int = 0, include_archived: bool = False
) -> dict:
    """文章列表。默认不含 archived：归档是「收起来」，不该继续占索引页。"""
    clauses, params = [], []
    if not include_archived:
        clauses.append("state != 'archived'")
    if kind:
        clauses.append("kind = ?")
        params.append(kind)
    if q:
        clauses.append("(title LIKE ? ESCAPE '\\' OR subject LIKE ? ESCAPE '\\' OR overview LIKE ? ESCAPE '\\')")
        like = f"%{_like(q)}%"
        params += [like, like, like]
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    conn = connect()
    try:
        total = conn.execute(f"SELECT COUNT(*) AS n FROM wiki_article {where}", params).fetchone()["n"]
        rows = conn.execute(
            f"SELECT * FROM wiki_article {where} ORDER BY source_count DESC, updated_at DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        items = []
        for row in rows:
            item = _article_row(row)
            # 索引页只用来扫标题和状态：overview 截到 140 字，50 条的响应从 329KB 降到 ~40KB。
            # 完整 overview 由 /api/wiki/article/{slug} 给。
            if len(item.get("overview") or "") > 140:
                item["overview"] = item["overview"][:140].rstrip() + "…"
            item.pop("body_md", None)
            items.append(item)
        return {
            "total": total,
            "items": items,
            "limit": limit,
            "offset": offset,
            "mode": "ai",
        }
    finally:
        conn.close()


def _date_from_path(path: str) -> str:
    """报告路径以 20260101/... 开头时，退化为从路径取日期（索引未写 date 的兜底）。"""
    match = re.match(r"^(\d{4})(\d{2})(\d{2})/", str(path or ""))
    return f"{match.group(1)}-{match.group(2)}-{match.group(3)}" if match else ""


def wiki_article_detail(slug: str) -> dict | None:
    conn = connect()
    try:
        row = conn.execute("SELECT * FROM wiki_article WHERE slug = ?", (slug,)).fetchone()
        if not row:
            return None
        sources = [
            {
                "n": item["position"],
                "path": item["path"],
                "title": item["title"],
                "date": item["date"] or _date_from_path(item["path"]),
                "url": f"reports/{item['path']}",
            }
            for item in conn.execute(
                "SELECT s.path, s.position, s.title, r.date AS date FROM wiki_article_source s"
                " LEFT JOIN reports r ON r.path = s.path"
                " WHERE s.article_id = ? ORDER BY s.position",
                (row["id"],),
            ).fetchall()
        ]
        related = [
            {
                "slug": item["slug"],
                "title": item["title"],
                "kind": item["kind"],
                "shared": item["shared"],
                "url": f"wiki/{item['slug']}",
            }
            for item in conn.execute(
                "SELECT a.slug, a.title, a.kind, COUNT(*) AS shared"
                " FROM wiki_article_source s1"
                " JOIN wiki_article_source s2 ON s2.path = s1.path AND s2.article_id != s1.article_id"
                " JOIN wiki_article a ON a.id = s2.article_id"
                " WHERE s1.article_id = ?"
                " GROUP BY a.id ORDER BY shared DESC, a.updated_at DESC LIMIT 6",
                (row["id"],),
            ).fetchall()
        ]
        timeline = sorted(
            (s for s in sources if s["date"]),
            key=lambda item: item["date"],
        )
        detail = _article_row(row, sources)
        detail["related"] = related
        detail["timeline"] = timeline
        return detail
    finally:
        conn.close()


def save_wiki_article(
    slug: str,
    *,
    title: str,
    kind: str,
    subject: str,
    overview: str,
    body_md: str,
    source_hash: str,
    sources: list[dict],
    model: str,
    takeaways: int = 0,
) -> str:
    """写入/更新一篇文章（含来源引用）；返回 generated_at。"""
    now = _now()
    conn = connect()
    try:
        conn.execute(
            """
            INSERT INTO wiki_article (slug, title, kind, subject, overview, body_md, source_hash,
                                     state, model, takeaway_count, source_count, generated_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'live', ?, ?, ?, ?, ?)
            ON CONFLICT(slug) DO UPDATE SET
                title=excluded.title, kind=excluded.kind, subject=excluded.subject,
                overview=excluded.overview, body_md=excluded.body_md,
                source_hash=excluded.source_hash, state='live', model=excluded.model,
                takeaway_count=excluded.takeaway_count, source_count=excluded.source_count,
                generated_at=excluded.generated_at, updated_at=excluded.updated_at
            """,
            (slug, title, kind, subject, overview, body_md, source_hash, model,
             takeaways, len(sources), now, now),
        )
        article_id = conn.execute("SELECT id FROM wiki_article WHERE slug = ?", (slug,)).fetchone()["id"]
        conn.execute("DELETE FROM wiki_article_source WHERE article_id = ?", (article_id,))
        conn.executemany(
            "INSERT INTO wiki_article_source (article_id, path, position, title) VALUES (?, ?, ?, ?)",
            [(article_id, item["path"], index + 1, item.get("title") or item["path"])
             for index, item in enumerate(sources)],
        )
        conn.execute(
            "INSERT INTO wiki_article_job (slug, status, attempts, error, created_at, updated_at) "
            "VALUES (?, 'done', 1, '', ?, ?) "
            "ON CONFLICT(slug) DO UPDATE SET status='done', attempts=attempts+1, error='', updated_at=excluded.updated_at",
            (slug, now, now),
        )
        conn.commit()
        return now
    finally:
        conn.close()


def mark_wiki_article_stale(slug: str) -> None:
    conn = connect()
    try:
        conn.execute("UPDATE wiki_article SET state='stale', updated_at=? WHERE slug=?", (_now(), slug))
        conn.commit()
    finally:
        conn.close()


def archive_wiki_article(slug: str) -> bool:
    """把文章标成 archived（保留内容，可恢复）——来源数量掉到阈值以下时用。"""
    conn = connect()
    try:
        row = conn.execute("SELECT id FROM wiki_article WHERE slug = ?", (slug,)).fetchone()
        if not row:
            return False
        conn.execute("UPDATE wiki_article SET state='archived', updated_at=? WHERE slug=?", (_now(), slug))
        conn.commit()
        return True
    finally:
        conn.close()


def delete_wiki_article(slug: str) -> bool:
    conn = connect()
    try:
        row = conn.execute("SELECT id FROM wiki_article WHERE slug = ?", (slug,)).fetchone()
        if not row:
            return False
        conn.execute("DELETE FROM wiki_article_source WHERE article_id = ?", (row["id"],))
        conn.execute("DELETE FROM wiki_article WHERE id = ?", (row["id"],))
        conn.commit()
        return True
    finally:
        conn.close()


def wiki_articles_live() -> list[dict]:
    conn = connect()
    try:
        rows = conn.execute("SELECT * FROM wiki_article ORDER BY source_count DESC, updated_at DESC").fetchall()
        return [_article_row(row) for row in rows]
    finally:
        conn.close()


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
