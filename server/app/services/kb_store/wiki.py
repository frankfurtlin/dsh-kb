"""LLM Wiki 文章：列表、详情、写入、归档。"""

from __future__ import annotations

import datetime as _dt
import json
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
    "wiki_articles_all",
    "wiki_articles_bulk",
    "record_wiki_job",
    "wiki_reset_stale_jobs",
    "wiki_prune_jobs",
    "wiki_article_versions",
    "wiki_bump_view",
    "wiki_change_log",
    "wiki_log_change",
    "wiki_backlinks",
    "wiki_outgoing_links",
    "set_wiki_quality",
    "set_wiki_body",
    "wiki_relations",
    "wiki_relations_bulk",
    "set_wiki_relations",
    "set_wiki_anchors",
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
        "quality": float(row["quality"] or 0) if "quality" in row.keys() else 0.0,
        "views": int(row["views"] or 0) if "views" in row.keys() else 0,
        "last_viewed_at": row["last_viewed_at"] if "last_viewed_at" in row.keys() else "",
        "changes": row["changes"] if "changes" in row.keys() else "[]",
        "citation_anchors": row["citation_anchors"] if "citation_anchors" in row.keys() else "{}",
        "source_hashes": row["source_hashes"] if "source_hashes" in row.keys() else "{}",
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
    quality: float = 0.0,
    changes: list[str] | None = None,
    links: list[str] | None = None,
    relations: list[dict] | None = None,
    citation_anchors: dict | None = None,
    source_hashes: dict | None = None,
) -> str:
    """写入/更新一篇文章。

    重写时先把上一版存进 wiki_article_version（只留最近 5 版），
    再写正文、来源、出链与变更日志——这样"新结论覆盖旧结论"是可追溯的。
    """
    now = _now()
    conn = connect()
    try:
        existing = conn.execute(
            "SELECT * FROM wiki_article WHERE slug = ?", (slug,)
        ).fetchone()
        if existing and existing["body_md"] and existing["body_md"] != body_md:
            conn.execute(
                "INSERT INTO wiki_article_version (slug, title, overview, body_md, source_hash,"
                " source_count, quality, model, generated_at, archived_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (slug, existing["title"], existing["overview"], existing["body_md"],
                 existing["source_hash"], existing["source_count"], existing["quality"] or 0,
                 existing["model"], existing["generated_at"], now),
            )
            conn.execute(
                "DELETE FROM wiki_article_version WHERE slug = ? AND id NOT IN ("
                " SELECT id FROM wiki_article_version WHERE slug = ? ORDER BY id DESC LIMIT 5)",
                (slug, slug),
            )
        conn.execute(
            """
            INSERT INTO wiki_article (slug, title, kind, subject, overview, body_md, source_hash,
                                     state, model, takeaway_count, source_count, quality, changes,
                                     citation_anchors, source_hashes, generated_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'live', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(slug) DO UPDATE SET
                title=excluded.title, kind=excluded.kind, subject=excluded.subject,
                overview=excluded.overview, body_md=excluded.body_md,
                source_hash=excluded.source_hash, state='live', model=excluded.model,
                takeaway_count=excluded.takeaway_count, source_count=excluded.source_count,
                quality=excluded.quality, changes=excluded.changes,
                citation_anchors=excluded.citation_anchors, source_hashes=excluded.source_hashes,
                generated_at=excluded.generated_at, updated_at=excluded.updated_at
            """,
            (slug, title, kind, subject, overview, body_md, source_hash, model,
             takeaways, len(sources), float(quality or 0), json.dumps(changes or [], ensure_ascii=False),
             json.dumps(citation_anchors or {}, ensure_ascii=False),
             json.dumps(source_hashes or {}, ensure_ascii=False), now, now),
        )
        article_id = conn.execute("SELECT id FROM wiki_article WHERE slug = ?", (slug,)).fetchone()["id"]
        # 出链：模型写进正文的 [[wiki:slug|label]]
        conn.execute("DELETE FROM wiki_article_link WHERE article_id = ?", (article_id,))
        for target in sorted(set(links or [])):
            if target and target != slug:
                conn.execute(
                    "INSERT OR IGNORE INTO wiki_article_link (article_id, target_slug) VALUES (?, ?)",
                    (article_id, target),
                )
        # 有类型的语义关系（uses / depends_on / contradicts / supersedes / related）
        conn.execute("DELETE FROM wiki_relation WHERE source_slug = ?", (slug,))
        for rel in relations or []:
            target = (rel.get("target") or "").strip()
            if not target or target == slug:
                continue
            conn.execute(
                "INSERT OR REPLACE INTO wiki_relation"
                " (source_slug, target_slug, kind, confidence, evidence, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (slug, target, rel.get("kind") or "related",
                 float(rel.get("confidence") or 0.5), (rel.get("evidence") or "")[:200], now),
            )
        # 变更日志：index.md / log.md 与审计轨迹都读它
        conn.execute(
            "INSERT INTO wiki_change_log (slug, action, detail, created_at) VALUES (?, ?, ?, ?)",
            (slug, "rewrite" if existing else "generate",
             ("；".join(changes or []) or f"{len(sources)} 篇来源")[:400], now),
        )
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
    """只返回 live 的文章。

    名字以前在说谎：实现返回**全部**行（含 archived/stale），调用方却按 live 用，
    `archive_below_threshold` 的 checked 因此报 260（实际 live 90）。现在行为与名字一致，
    需要全量请用 `wiki_articles_all()`。
    """
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT * FROM wiki_article WHERE state = 'live' ORDER BY source_count DESC, updated_at DESC"
        ).fetchall()
        return [_article_row(row) for row in rows]
    finally:
        conn.close()


def wiki_articles_all() -> list[dict]:
    """全部文章（含 archived / stale）。"""
    conn = connect()
    try:
        rows = conn.execute("SELECT * FROM wiki_article ORDER BY source_count DESC, updated_at DESC").fetchall()
        return [_article_row(row) for row in rows]
    finally:
        conn.close()


def wiki_articles_bulk(states: tuple[str, ...] = ("live",)) -> list[dict]:
    """一次取回一批文章及其来源路径与被引用次数。

    lint / 导出 / 矛盾扫描要遍历全部文章；逐篇调 `wiki_article_detail()` 是 N+1
    （实测 lint 901 条 SELECT、3.3 秒）。这里用 3 条查询拿齐所需字段。
    """
    if not states:
        return []
    marks = ",".join("?" for _ in states)
    conn = connect()
    try:
        rows = conn.execute(
            f"SELECT * FROM wiki_article WHERE state IN ({marks}) ORDER BY id", list(states)
        ).fetchall()
        if not rows:
            return []
        ids = [row["id"] for row in rows]
        id_marks = ",".join("?" for _ in ids)
        source_map: dict[int, list[str]] = {}
        for item in conn.execute(
            "SELECT article_id, path FROM wiki_article_source"
            f" WHERE article_id IN ({id_marks}) ORDER BY article_id, position",
            ids,
        ):
            source_map.setdefault(item["article_id"], []).append(item["path"])
        backlinks: dict[str, int] = {}
        for item in conn.execute(
            "SELECT l.target_slug AS target, COUNT(*) AS n FROM wiki_article_link l"
            " JOIN wiki_article a ON a.id = l.article_id"
            f" WHERE a.state != 'archived' AND l.target_slug IN"
            f" (SELECT slug FROM wiki_article WHERE id IN ({id_marks}))"
            " GROUP BY l.target_slug",
            ids,
        ):
            backlinks[item["target"]] = int(item["n"] or 0)
        out = []
        for row in rows:
            item = _article_row(row)
            item["source_paths"] = source_map.get(row["id"], [])
            item["backlink_count"] = backlinks.get(row["slug"], 0)
            out.append(item)
        return out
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
