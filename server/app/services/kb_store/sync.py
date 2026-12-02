"""增量同步：把 reports/ 目录里的文件扫进索引库。"""

from __future__ import annotations

import hashlib
import html
import re
import time
from pathlib import Path

from app.services import kb_index

from . import db
from .tags import _rebuild_report_tags, _refresh_tag_counts
from .core import _BODY_LIMIT, _SUMMARY_LIMIT
from .db import _connect, _now, _record_event, _write_lock

__all__ = [
    "sync",
]

def _content_hash(path: Path) -> str:
    """报告文件内容指纹（sha1），供节点增量编译判断「这篇报告变没变」。"""
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _extract_text(path: Path) -> tuple[str, str]:
    """返回 (summary, body)：summary 优先取第一个有内容的 <p>，body 为全文纯文本。"""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "", ""
    paragraphs = []
    for match in re.finditer(r"(?is)<p[^>]*>(.*?)</p>", raw):
        text = re.sub(r"(?s)<[^>]+>", " ", match.group(1))
        text = html.unescape(re.sub(r"\s+", " ", text)).strip()
        if len(text) >= 40:
            paragraphs.append(text)
        if len(paragraphs) >= 3:
            break
    body = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", raw)
    body = re.sub(r"(?s)<!--.*?-->", " ", body)
    body = re.sub(r"(?s)<[^>]+>", " ", body)
    body = html.unescape(re.sub(r"\s+", " ", body)).strip()
    summary = paragraphs[0] if paragraphs else body[:_SUMMARY_LIMIT]
    return summary[:_SUMMARY_LIMIT], body[:_BODY_LIMIT]


def sync(force: bool = False) -> dict:
    """把扫描结果增量同步进索引库；返回 {indexed, removed, total}。

    变更判定分两类，避免把「AI 改过分类」误判成文件变化：

    - 内容变化（size/mtime）：重读正文，旧 AI sidecar 与 AI 分类全部失效并回落规则值；
    - 元数据变化（标题/日期/规则分类/系列）：只更新规则基线与展示字段，AI 结论保留。

    之前这里直接比较生效列 `category/series`，AI 分类写回后每次同步都会被当成
    「规则变了」而清空 AI 结果，R1 联调时踩过，回归用例见 tests/test_classify.py。
    """
    items = kb_index.cached_scan(force=force)
    incoming = {item["path"]: item for item in items}
    indexed = removed = 0
    with _write_lock:
        conn = _connect()
        try:
            existing = {
                row["path"]: row
                for row in conn.execute(
                    "SELECT path, size, mtime, title, category, series, category_rule, series_rule, date,"
                    " content_hash, category_pinned"
                    " FROM reports WHERE COALESCE(doc_kind, 'file') = 'file'"
                )
            }
            changed: list[str] = []
            now = _now()
            for path, item in incoming.items():
                pinned = 1 if kb_index._read_category_override(kb_index.REPORTS_DIR / path) else 0
                stat_key = (int(item["size"]), int(item["mtime"]))
                row = existing.get(path)
                content_changed = row is None or (row["size"], row["mtime"]) != stat_key
                rules_changed = row is not None and (
                    (row["category_rule"] or ""),
                    (row["series_rule"] or ""),
                ) != (item["category"], item["series"])
                meta_changed = row is not None and (
                    (row["title"], row["date"]) != (item["title"], item["date"]) or rules_changed
                )
                if row is not None and not content_changed and not (row["content_hash"] or ""):
                    # 旧库升级：补算内容指纹（不触发 AI 失效，只补 hash）。
                    conn.execute(
                        "UPDATE reports SET content_hash=? WHERE path=?",
                        (_content_hash(kb_index.REPORTS_DIR / path), path),
                    )
                if row is not None and int(row["category_pinned"] or 0) != pinned:
                    # 老库没有这个列（或标记被挪进 64KB 窗外）时补写一次，不改其它字段。
                    conn.execute(
                        "UPDATE reports SET category_pinned=?,"
                        " category=CASE WHEN ? = 1 THEN ? ELSE category END WHERE path=?",
                        (pinned, pinned, item["category"], path),
                    )
                if not content_changed and not meta_changed:
                    continue

                if content_changed:
                    report_file = kb_index.REPORTS_DIR / path
                    summary, body = _extract_text(report_file)
                    chash = _content_hash(report_file)
                    conn.execute(
                        """
                        INSERT INTO reports
                            (path, title, category, series, category_rule, series_rule,
                             date, published_at, size, mtime, summary, body, content_hash,
                             created_at, updated_at, category_pinned, channel)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(path) DO UPDATE SET
                            title=excluded.title,
                            date=excluded.date, published_at=excluded.published_at,
                            size=excluded.size, mtime=excluded.mtime,
                            summary=excluded.summary, body=excluded.body,
                            content_hash=excluded.content_hash,
                            category_rule=excluded.category_rule,
                            series_rule=excluded.series_rule,
                            -- 正文变化 → AI 分类失效，生效值回落规则值。
                            category=excluded.category_rule,
                            series=excluded.series_rule,
                            category_pinned=excluded.category_pinned,
                            updated_at=excluded.updated_at,
                            summary_ai='', key_points='[]', entities='[]', tags='[]',
                            ai_version=0, ai_at='', ai_error='',
                            category_ai='', series_ai='',
                            classify_version=0, classify_at='', classify_error=''
                        -- v1.0：迁移后的 DB 文档与历史文件路径可能重名，sync 不得把文档
                        -- 当成「文件变化」重置它的 AI 结果。
                        WHERE COALESCE(reports.doc_kind, 'file') = 'file'
                        """,
                        (
                            path,
                            item["title"],
                            item["category"],
                            item["series"],
                            item["category"],
                            item["series"],
                            item["date"],
                            item.get("published_at") or item["date"],
                            stat_key[0],
                            stat_key[1],
                            summary,
                            body,
                            chash,
                            now,
                            now,
                            pinned,
                            item.get("channel") or kb_index.channel_for(path, "legacy-import"),
                        ),
                    )
                else:
                    # 元数据变化：AI 结论仍在，生效值优先用 AI 结论。
                    conn.execute(
                        """
                        UPDATE reports SET
                            title=?, date=?, published_at=?, category_rule=?, series_rule=?,
                            category=CASE WHEN category_pinned = 1 THEN ? WHEN category_ai != '' THEN category_ai ELSE ? END,
                            series=CASE WHEN category_pinned = 1 THEN ? WHEN category_ai != '' THEN series_ai ELSE ? END,
                            category_pinned=?,
                            updated_at=?
                        WHERE path=?
                        """,
                        (
                            item["title"],
                            item["date"],
                            item.get("published_at") or item["date"],
                            item["category"],
                            item["series"],
                            item["category"],
                            item["category"],
                            item["series"],
                            item["series"],
                            pinned,
                            now,
                            path,
                        ),
                    )
                changed.append(path)
                if row is None:
                    _record_event(
                        conn,
                        path,
                        "ingest",
                        {
                            "title": item["title"],
                            "category": item["category"],
                            "series": item["series"],
                            "date": item["date"],
                        },
                    )
                    indexed += 1
                else:
                    refreshed = conn.execute(
                        "SELECT category, series FROM reports WHERE path=?", (path,)
                    ).fetchone()
                    if (row["category"], row["series"]) != (
                        refreshed["category"] if refreshed else item["category"],
                        refreshed["series"] if refreshed else item["series"],
                    ):
                        _record_event(
                            conn,
                            path,
                            "reclassify",
                            {
                                "from": {"category": row["category"], "series": row["series"]},
                                "to": {
                                    "category": refreshed["category"] if refreshed else item["category"],
                                    "series": refreshed["series"] if refreshed else item["series"],
                                },
                                "source": "rule",
                            },
                        )
                    indexed += 1
            removed_paths: list[str] = []
            for path in existing.keys() - incoming.keys():
                _record_event(conn, path, "remove", {"reason": "file-missing"})
                conn.execute("DELETE FROM reports WHERE path = ?", (path,))
                removed_paths.append(path)
                removed += 1
            # 有标签的报告重建标签关系；被删除的报告由计数刷新兜底清掉。
            for path in changed:
                _rebuild_report_tags(conn, path)
            if changed or removed_paths:
                _refresh_tag_counts(conn)
            conn.commit()
            total = conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
        finally:
            conn.close()
    db._indexed_at = time.time()
    synced_at = _now()
    db._LAST_SYNC_AT = synced_at
    return {
        "indexed": indexed,
        "removed": removed,
        "total": total,
        "scan_total": len(items),
        "synced_at": synced_at,
    }
