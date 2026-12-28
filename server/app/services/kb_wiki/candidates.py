"""dsh-kb 的 LLM Wiki：候选页面与来源（主题=标签、实体=AI 抽取）。"""

from __future__ import annotations

import json
import hashlib
import re

from app import config
from app.services import kb_store
from .sources import source_text

def _slugify(text: str) -> str:
    text = (text or "").strip().lower()
    text = re.sub(r"[\s/\\]+", "-", text)
    text = re.sub(r"[^0-9a-z\u4e00-\u9fa5._-]+", "", text)
    return text.strip("-.") or "untitled"


def _entity_names(raw: str) -> set[str]:
    """把 reports.entities 的 JSON 解析成干净的实体名集合。"""
    try:
        items = json.loads(raw or "[]")
    except ValueError:
        return set()
    names = set()
    for item in items if isinstance(items, list) else []:
        name = (item.get("name") if isinstance(item, dict) else str(item)) or ""
        name = re.sub(r"\s+", " ", name).strip()
        if len(name) >= 2:
            names.add(name)
    return names


def _build_candidates() -> list[dict]:
    """从两份原始数据（标签归属 + 报告实体）算出候选；见 `_candidates()` 的缓存。"""
    conn = kb_store.connect()
    try:
        topic_rows = conn.execute(
            """
            SELECT t.name AS name, COUNT(*) AS n, MAX(r.date) AS latest
            FROM report_tags rt
            JOIN tags t ON t.id = rt.tag_id
            JOIN reports r ON r.id = rt.report_id
            GROUP BY t.name HAVING n >= ?
            ORDER BY n DESC, name
            """,
            (config.WIKI_MIN_REPORTS,),
        ).fetchall()
        # 不取 body：一份正文几十 KB，全量装进来只是为了让 lint 数一遍实体名。
        report_rows = conn.execute("SELECT path, date, entities FROM reports").fetchall()
    finally:
        conn.close()

    entities: dict[str, dict] = {}
    for row in report_rows:
        for name in _entity_names(row["entities"]):
            slot = entities.setdefault(name, {"name": name, "paths": [], "latest": ""})
            if row["path"] not in slot["paths"]:
                slot["paths"].append(row["path"])
            if row["date"] and row["date"] > slot["latest"]:
                slot["latest"] = row["date"]

    candidates = [
        {
            "slug": f"topic-{_slugify(row['name'])}",
            "kind": "topic",
            "subject": row["name"],
            "count": row["n"],
            "latest": row["latest"] or "",
        }
        for row in topic_rows
        if len(row["name"]) >= 2
    ]
    candidates += [
        {
            "slug": f"entity-{_slugify(item['name'])}",
            "kind": "entity",
            "subject": item["name"],
            "count": len(item["paths"]),
            "latest": item["latest"],
        }
        for item in entities.values()
        if len(item["paths"]) >= config.WIKI_MIN_REPORTS
    ]
    candidates.sort(key=lambda c: (-c["count"], c["subject"]))
    return candidates


def _candidates() -> list[dict]:
    """按覆盖报告数生成候选：主题（标签）与实体（AI 抽取）两类。

    一次两三条查询，但结果不小（全量报告 → 实体表）。**遍历时请用 `_candidate_map()`**：
    以前 lint 逐篇调 `_candidate()`，等于把这份聚合重算 90 遍（901 条 SELECT / 3.3 秒）。
    """
    return _build_candidates()


def _candidate_map() -> dict[str, dict]:
    """slug → 候选，一次构建，避免逐篇 `_candidate()` 重算。"""
    return {item["slug"]: item for item in _candidates()}


def _source_index() -> dict:
    """一次取回所有候选的来源指纹（path/title/date/content_hash），供 lint 比对。

    顺序必须与 `_source_rows()` 完全一致（date DESC, path，再截 WIKI_MAX_SOURCES），
    否则算出的 `_source_hash` 会变，历史文章会被误判成「来源内容已变化」。
    """
    conn = kb_store.connect()
    try:
        reports = conn.execute(
            "SELECT path, title, date, content_hash, entities FROM reports ORDER BY date DESC, path"
        ).fetchall()
        topic_rows = conn.execute(
            """
            SELECT t.name AS name, r.path AS path
            FROM report_tags rt
            JOIN tags t ON t.id = rt.tag_id
            JOIN reports r ON r.id = rt.report_id
            ORDER BY r.date DESC, r.path
            """
        ).fetchall()
    finally:
        conn.close()

    by_path = {row["path"]: row for row in reports}
    entities: dict[str, list[str]] = {}
    for row in reports:
        for name in _entity_names(row["entities"]):
            entities.setdefault(name, []).append(row["path"])
    topics: dict[str, list[str]] = {}
    for row in topic_rows:
        topics.setdefault(row["name"], []).append(row["path"])
    return {"by_path": by_path, "topics": topics, "entities": entities}


def _source_rows_from_index(candidate: dict, index: dict) -> list[dict]:
    """用 `_source_index()` 的现成数据拼出与 `_source_rows()` 等价的来源列表。"""
    bucket = (index["topics"] if candidate["kind"] == "topic" else index["entities"]).get(
        candidate["subject"], []
    )
    rows = []
    for path in bucket[: config.WIKI_MAX_SOURCES]:
        row = index["by_path"].get(path)
        if row is None:
            continue
        rows.append(
            {
                "path": path,
                "title": row["title"],
                "date": row["date"],
                "content_hash": row["content_hash"] or "",
            }
        )
    return rows


def candidates(limit: int = 20) -> list[dict]:
    return _candidates()[: max(1, limit)]


def _candidate(slug: str) -> dict | None:
    for item in _candidates():
        if item["slug"] == slug:
            return item
    return None


def _source_rows(candidate: dict) -> list[dict]:
    conn = kb_store.connect()
    try:
        if candidate["kind"] == "topic":
            rows = conn.execute(
                """
                SELECT r.path, r.title, r.date, r.category, r.summary, r.summary_ai, r.entities,
                       r.body, r.content_hash
                FROM report_tags rt
                JOIN tags t ON t.id = rt.tag_id
                JOIN reports r ON r.id = rt.report_id
                WHERE t.name = ?
                ORDER BY r.date DESC, r.path
                LIMIT ?
                """,
                (candidate["subject"], config.WIKI_MAX_SOURCES),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT path, title, date, category, summary, summary_ai, entities, body, content_hash "
                "FROM reports ORDER BY date DESC, path"
            ).fetchall()
    finally:
        conn.close()

    result = []
    needle = candidate["subject"]
    for row in rows:
        if candidate["kind"] == "entity":
            try:
                items = json.loads(row["entities"] or "[]")
            except ValueError:
                items = []
            names = {
                re.sub(r"\s+", " ", (item.get("name") if isinstance(item, dict) else str(item)) or "").strip()
                for item in (items if isinstance(items, list) else [])
            }
            if needle not in names:
                continue
        result.append(
            {
                "path": row["path"],
                "title": row["title"],
                "date": row["date"],
                "category": row["category"],
                "text": (
                    source_text(row["path"], candidate["subject"], config.WIKI_SOURCE_CHARS)
                    or (row["summary_ai"] or row["summary"] or row["body"] or "")
                    [: config.WIKI_SOURCE_CHARS]
                ),
                "content_hash": row["content_hash"] or "",
            }
        )
        if len(result) >= config.WIKI_MAX_SOURCES:
            break
    return result


def _source_hash(sources: list[dict]) -> str:
    payload = "\n".join(f"{src['path']}:{src['content_hash'] or src['title']}" for src in sources)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()
