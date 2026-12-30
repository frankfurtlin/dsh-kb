"""DB 型文档与附件：投喂进来的内容主存（索引 + blob）。"""

from __future__ import annotations

import hashlib
import json
import time

from app.services import kb_index

from .tags import _normalize_tags, _rebuild_report_tags, _refresh_tag_counts
from .reports import _row_to_item
from .db import _connect, _new_uid, _now, _record_event, _write_lock

__all__ = [
    "get_document",
    "create_document",
    "find_document_by_source_url",
    "update_document",
    "put_asset",
    "get_asset",
    "asset_exists",
    "list_assets",
    "asset_stats",
    "count_reports_by_blob",
]

def get_document(uid: str) -> dict | None:
    """按 uid 取一条 DB 型文档。"""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM reports WHERE uid = ? AND doc_kind = 'doc'", (uid,)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    item = _row_to_item(row)
    item["preview"] = (row["body"] or "")[:1200]
    return item


def create_document(
    *,
    title: str,
    body: str,
    summary: str = "",
    mime: str = "",
    blob_sha: str = "",
    thumb_sha: str = "",
    size: int = 0,
    published_at: str = "",
    source: str = "ingest",
    category: str = "",
    series: str = "",
    tags: list[str] | None = None,
    storage_tier: str = "local",
    content_hash: str = "",
    source_url: str = "",
    channel: str = "",
) -> dict:
    """插入一条 DB 型文档；content_hash 相同则返回已有行（幂等，重复投喂不产生副本）。"""
    chash = content_hash or hashlib.sha1((body or "").encode("utf-8")).hexdigest()
    now = _now()
    title = (title or "").strip() or "未命名文档"
    pub = (published_at or "").strip()
    date = pub[:10] if len(pub) >= 10 else now[:10]
    cat = category or kb_index._category_for(title, "")
    ser = series or kb_index._series_for(title, "", cat)
    pinned = 1 if category else 0
    tag_list = _normalize_tags(tags or [])
    channel = channel or kb_index.channel_for("", source)
    with _write_lock:
        conn = _connect()
        try:
            dup = conn.execute(
                "SELECT * FROM reports WHERE doc_kind = 'doc' AND content_hash = ? LIMIT 1",
                (chash,),
            ).fetchone()
            if dup is not None:
                return _row_to_item(dup)

            uid = _new_uid()
            path = f"doc/{uid}.html"
            conn.execute(
                "INSERT INTO reports (path, title, category, series, category_rule, series_rule,"
                " date, size, mtime, summary, body, content_hash, created_at, updated_at,"
                " uid, doc_kind, mime, blob_sha, thumb_sha, published_at, source, storage_tier,"
                " tags, category_pinned, source_url, channel)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'doc', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    path,
                    title,
                    cat,
                    ser,
                    cat,
                    ser,
                    date,
                    int(size or len((body or "").encode("utf-8"))),
                    int(time.time()),
                    (summary or "")[:2000],
                    (body or "")[:20000],
                    chash,
                    now,
                    now,
                    uid,
                    mime or "",
                    blob_sha or "",
                    thumb_sha or "",
                    pub,
                    source or "ingest",
                    storage_tier or "local",
                    json.dumps(tag_list, ensure_ascii=False),
                    pinned,
                    (source_url or "").strip(),
                    channel,
                ),
            )
            _rebuild_report_tags(
                conn, path, json.dumps(tag_list, ensure_ascii=False), source="manual"
            )
            _refresh_tag_counts(conn)
            _record_event(
                conn,
                path,
                "ingest",
                {
                    "uid": uid,
                    "source": source or "ingest",
                    "mime": mime or "",
                    "blob": blob_sha or "",
                    "size": int(size or 0),
                    "tier": storage_tier or "local",
                },
            )
            conn.commit()
            row = conn.execute("SELECT * FROM reports WHERE path = ?", (path,)).fetchone()
        finally:
            conn.close()
    return _row_to_item(row)


def find_document_by_source_url(url: str) -> dict | None:
    """按来源链接找已有文档（剪藏的重复抓取用它判断该更新哪一条）。"""
    url = (url or "").strip()
    if not url:
        return None
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM reports WHERE doc_kind = 'doc' AND source_url = ?"
            " ORDER BY updated_at DESC LIMIT 1",
            (url,),
        ).fetchone()
    finally:
        conn.close()
    return _row_to_item(row) if row is not None else None


def update_document(
    uid: str,
    *,
    title: str | None = None,
    body: str | None = None,
    blob_sha: str | None = None,
    thumb_sha: str | None = None,
    size: int | None = None,
    published_at: str | None = None,
    storage_tier: str | None = None,
    mime: str | None = None,
    tags: list[str] | None = None,
) -> dict | None:
    """更新一条 DB 文档的内容字段；内容变了就把 ai_version 归零，等后台重新增强。"""
    row = get_document(uid)
    if row is None:
        return None
    sets: list[str] = []
    args: list[object] = []
    if title is not None:
        sets.append("title = ?")
        args.append(title.strip() or "未命名文档")
    if body is not None:
        capped = body[:20000]
        sets.append("body = ?")
        args.append(capped)
        sets.append("content_hash = ?")
        args.append(hashlib.sha1(capped.encode("utf-8")).hexdigest())
    if blob_sha is not None:
        sets.append("blob_sha = ?")
        args.append(blob_sha)
    if thumb_sha is not None:
        sets.append("thumb_sha = ?")
        args.append(thumb_sha)
    if size is not None:
        sets.append("size = ?")
        args.append(int(size))
    if mime is not None:
        sets.append("mime = ?")
        args.append(mime)
    if storage_tier is not None:
        sets.append("storage_tier = ?")
        args.append(storage_tier)
    if published_at:
        sets.extend(["published_at = ?", "date = ?"])
        args.extend([published_at, published_at[:10]])
    if tags is not None:
        sets.append("tags = ?")
        args.append(json.dumps(_normalize_tags(tags), ensure_ascii=False))
    if not sets:
        return row
    sets.extend(["ai_version = 0", "ai_error = ''", "updated_at = ?"])
    args.append(_now())
    args.append(uid)
    with _write_lock:
        conn = _connect()
        try:
            conn.execute(f"UPDATE reports SET {', '.join(sets)} WHERE uid = ?", args)
            _record_event(conn, row["path"], "doc_update", {"uid": uid, "blob": blob_sha or ""})
            conn.commit()
            fresh = conn.execute("SELECT * FROM reports WHERE uid = ?", (uid,)).fetchone()
        finally:
            conn.close()
    return _row_to_item(fresh) if fresh is not None else None


def put_asset(path: str, sha: str, mime: str, size: int) -> None:
    """登记一个附件路径 → blob 的映射（重复迁移幂等）。"""
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO asset (path, sha, mime, size, created_at) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(path) DO UPDATE SET sha = excluded.sha, mime = excluded.mime,"
            " size = excluded.size",
            (path, sha, mime, int(size), _now()),
        )
        conn.commit()
    finally:
        conn.close()


def get_asset(path: str) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM asset WHERE path = ?", (path.strip("/"),)).fetchone()
    finally:
        conn.close()
    return dict(row) if row is not None else None


def asset_exists(path: str) -> bool:
    return get_asset(path) is not None


def list_assets(prefix: str = "") -> list[dict]:
    """按路径前缀列附件（公开站按目录白名单时用）。"""
    prefix = (prefix or "").strip("/")
    conn = _connect()
    try:
        if prefix:
            rows = conn.execute(
                "SELECT * FROM asset WHERE path = ? OR path LIKE ? ORDER BY path",
                (prefix, prefix + "/%"),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM asset ORDER BY path").fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def asset_stats() -> dict:
    conn = _connect()
    try:
        row = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(size), 0) AS b FROM asset").fetchone()
    finally:
        conn.close()
    return {"assets": int(row["n"]), "bytes": int(row["b"])}


def count_reports_by_blob(sha: str) -> int:
    if not sha:
        return 0
    conn = _connect()
    try:
        return int(conn.execute("SELECT COUNT(*) FROM reports WHERE blob_sha = ?", (sha,)).fetchone()[0])
    finally:
        conn.close()
