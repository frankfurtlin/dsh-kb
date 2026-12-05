"""dsh-kb 知识图谱：读侧：页详情、列表、邻居、相关报告、统计与自检。"""

from __future__ import annotations

import json

from app import config
from app.services import kb_store
from .build import _hash


def page_detail(slug: str) -> dict | None:
    conn = kb_store.connect()
    try:
        row = conn.execute("SELECT * FROM wiki_page WHERE slug=?", (slug,)).fetchone()
        if not row:
            return None
        links = [
            {"slug": link["target_slug"]}
            for link in conn.execute(
                "SELECT target_slug FROM wiki_link WHERE page_id=? ORDER BY target_slug",
                (row["id"],),
            )
        ]
        titles = {
            item["slug"]: conn.execute(
                "SELECT title FROM wiki_page WHERE slug=?", (item["slug"],)
            ).fetchone()
            for item in links
        }
        for item in links:
            found = titles.get(item["slug"])
            item["title"] = found[0] if found else item["slug"]
            item["exists"] = bool(found)
        sources = [
            {"path": src["path"]}
            for src in conn.execute(
                "SELECT path FROM wiki_source WHERE page_id=? ORDER BY path", (row["id"],)
            )
        ]
        report_rows = {
            item["path"]: conn.execute(
                "SELECT title, date, category FROM reports WHERE path=?", (item["path"],)
            ).fetchone()
            for item in sources
        }
        for item in sources:
            found = report_rows.get(item["path"])
            item["title"] = found["title"] if found else item["path"]
            item["date"] = (found["date"] or "") if found else ""
            item["category"] = found["category"] if found else ""
        return {
            "slug": row["slug"],
            "kind": row["kind"],
            "title": row["title"],
            "entity_type": row["entity_type"],
            "body_md": row["body_md"],
            "state": row["state"],
            "report_count": row["report_count"],
            "generated_by": row["generated_by"],
            "model": row["model"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "links": links,
            "sources": sources,
        }
    finally:
        conn.close()


def page_list(kind: str = "", state: str = "", q: str = "", limit: int = 50, offset: int = 0) -> dict:
    conn = kb_store.connect()
    try:
        where, params = ["1=1"], []
        if kind:
            where.append("kind=?")
            params.append(kind)
        if state:
            where.append("state=?")
            params.append(state)
        if q:
            where.append("(title LIKE ? OR slug LIKE ?)")
            like = f"%{q}%"
            params.extend([like, like])
        clause = " AND ".join(where)
        total = conn.execute(f"SELECT COUNT(*) FROM wiki_page WHERE {clause}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT slug, title, kind, entity_type, state, report_count, updated_at"
            f" FROM wiki_page WHERE {clause} ORDER BY report_count DESC, title ASC"
            f" LIMIT ? OFFSET ?",
            params + [limit, offset],
        ).fetchall()
        return {
            "total": total,
            "items": [dict(row) for row in rows],
            "limit": limit,
            "offset": offset,
        }
    finally:
        conn.close()


def stats() -> dict:
    conn = kb_store.connect()
    try:
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(report_count),0) FROM wiki_page"
        ).fetchone()
        states = {
            r["state"]: r["n"]
            for r in conn.execute("SELECT state, COUNT(*) AS n FROM wiki_page GROUP BY state")
        }
        links = conn.execute("SELECT COUNT(*) FROM wiki_link").fetchone()[0]
        sources = conn.execute("SELECT COUNT(*) FROM wiki_source").fetchone()[0]
        edges = conn.execute("SELECT COUNT(*) FROM entity_edges").fetchone()[0]
        topics = conn.execute("SELECT COUNT(*) FROM wiki_page WHERE kind='topic'").fetchone()[0]
        entities = conn.execute("SELECT COUNT(*) FROM wiki_page WHERE kind='entity'").fetchone()[0]
        return {
            "pages": row[0],
            "entities": entities,
            "topics": topics,
            "total_report_links": row[1],
            "states": states,
            "links": links,
            "edges": edges,
            "sources": sources,
            "min_reports": config.GRAPH_MIN_REPORTS,
            "topic_min_reports": config.GRAPH_TOPIC_MIN_REPORTS,
        }
    finally:
        conn.close()


def lint() -> dict:
    """只读体检：孤儿页、断链、过期页、高频无页实体。"""
    conn = kb_store.connect()
    try:
        orphans = [
            dict(row)
            for row in conn.execute(
                "SELECT p.slug, p.title FROM wiki_page p"
                " WHERE NOT EXISTS (SELECT 1 FROM wiki_source s WHERE s.page_id = p.id)"
                " ORDER BY p.slug LIMIT 50"
            )
        ]
        broken = [
            dict(row)
            for row in conn.execute(
                "SELECT p.slug AS page, p.title, l.target_slug AS target FROM wiki_link l"
                " JOIN wiki_page p ON p.id = l.page_id"
                " WHERE NOT EXISTS (SELECT 1 FROM wiki_page t WHERE t.slug = l.target_slug)"
                " ORDER BY p.slug LIMIT 50"
            )
        ]
        # 过期页：页的 source_hash 与来源报告当前 content_hash 不一致。
        stale = []
        for page in conn.execute(
            "SELECT p.id, p.slug, p.source_hash FROM wiki_page p LIMIT 500"
        ).fetchall():
            parts = [
                f"{row['path']}:{row['content_hash']}"
                for row in conn.execute(
                    "SELECT r.path, r.content_hash FROM wiki_source s JOIN reports r ON r.path = s.path"
                    " WHERE s.page_id=?",
                    (page["id"],),
                )
            ]
            if parts and _hash(parts) != page["source_hash"]:
                stale.append({"slug": page["slug"]})
        high = [
            dict(row)
            for row in conn.execute(
                "SELECT name, reports FROM tags WHERE reports >= 8 AND name NOT IN"
                " (SELECT title FROM wiki_page) ORDER BY reports DESC LIMIT 20"
            )
        ]
        return {
            "ok": True,
            "counts": {
                "orphan_pages": len(orphans),
                "broken_links": len(broken),
                "stale_pages": len(stale),
                "unpaged_tags": len(high),
            },
            "orphans": orphans,
            "broken_links": broken,
            "stale_pages": stale,
            "unpaged_tags": high,
        }
    finally:
        conn.close()


def neighbors(slug: str, *, limit: int = 20) -> dict:
    """节点的一跳邻居：共现边（权重高的优先）+ 互链。"""
    conn = kb_store.connect()
    try:
        row = conn.execute("SELECT slug, title, kind, entity_type, report_count FROM wiki_page WHERE slug=?", (slug,)).fetchone()
        if not row:
            return {"ok": False, "error": "节点不存在"}
        edges = conn.execute(
            "SELECT CASE WHEN source_slug=? THEN target_slug ELSE source_slug END AS other, weight"
            " FROM entity_edges WHERE source_slug=? OR target_slug=? ORDER BY weight DESC LIMIT ?",
            (slug, slug, slug, limit),
        ).fetchall()
        titles = {}
        for edge in edges:
            info = conn.execute("SELECT title, entity_type FROM wiki_page WHERE slug=?", (edge["other"],)).fetchone()
            titles[edge["other"]] = info
        links = conn.execute(
            "SELECT l.target_slug AS other FROM wiki_link l JOIN wiki_page p ON p.id=l.page_id WHERE p.slug=? LIMIT ?",
            (slug, limit),
        ).fetchall()
        return {
            "ok": True,
            "slug": slug,
            "title": row["title"],
            "kind": row["kind"],
            "entity_type": row["entity_type"],
            "report_count": row["report_count"],
            "edges": [
                {"slug": edge["other"], "weight": edge["weight"],
                 "title": (titles.get(edge["other"]) or {})["title"] if titles.get(edge["other"]) else edge["other"],
                 "entity_type": (titles.get(edge["other"]) or {})["entity_type"] if titles.get(edge["other"]) else ""}
                for edge in edges
            ],
            "links": [{"slug": item["other"]} for item in links],
        }
    finally:
        conn.close()


def related_reports(slug: str, *, limit: int = 20) -> dict:
    """节点直接引用的报告（wiki_source），日期倒序。"""
    conn = kb_store.connect()
    try:
        page = conn.execute("SELECT id, title FROM wiki_page WHERE slug=?", (slug,)).fetchone()
        if not page:
            return {"ok": False, "error": "节点不存在"}
        rows = conn.execute(
            "SELECT s.path, r.title, r.date, r.category FROM wiki_source s"
            " LEFT JOIN reports r ON r.path = s.path WHERE s.page_id=? ORDER BY r.date DESC LIMIT ?",
            (page["id"], limit),
        ).fetchall()
        return {"ok": True, "slug": slug, "title": page["title"],
                "items": [{"path": item["path"], "title": item["title"] or item["path"],
                           "date": item["date"] or "", "category": item["category"] or ""} for item in rows]}
    finally:
        conn.close()


def slugs_for_paths(paths: list[str], *, limit: int = 40) -> list[dict]:
    """一批报告 → 引用它们的图谱节点（按引用篇数排序）。追溯页点亮画布用。"""
    paths = [str(item) for item in paths if item]
    if not paths:
        return []
    conn = kb_store.connect()
    try:
        marks = ",".join("?" * len(paths))
        rows = conn.execute(
            f"SELECT p.slug, p.title, p.kind, COUNT(*) AS weight FROM wiki_source s"
            f" JOIN wiki_page p ON p.id = s.page_id AND p.state = 'live'"
            f" WHERE s.path IN ({marks}) GROUP BY p.slug"
            f" ORDER BY weight DESC, p.report_count DESC LIMIT ?",
            [*paths, max(1, int(limit))],
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def graph_stats() -> dict:
    """图统计：节点/边/互链。"""
    base = stats()
    conn = kb_store.connect()
    try:
        edges = conn.execute("SELECT COUNT(*) FROM entity_edges").fetchone()[0]
        top = conn.execute(
            "SELECT CASE WHEN source_slug < target_slug THEN source_slug ELSE target_slug END AS a,"
            " CASE WHEN source_slug < target_slug THEN target_slug ELSE source_slug END AS b, weight"
            " FROM entity_edges ORDER BY weight DESC, a LIMIT 10"
        ).fetchall()
        return {**base, "edges": edges,
                "top_edges": [{"source": row["a"], "target": row["b"], "weight": row["weight"]} for row in top]}
    finally:
        conn.close()
