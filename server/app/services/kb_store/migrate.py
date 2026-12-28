"""索引迁移与历史回填：启动时跑一次，不在每个请求里空转。

`_connect()` 每次连接都会 `executescript(_SCHEMA)` 建表、补齐列、回填历史——
这些是幂等的，但没必要在每次连接时都做一遍；显式迁移只有 `migrate()` 一条路。
"""

from __future__ import annotations

import sqlite3

from app.services import kb_index

from .db import _connect, _now
from .schema import (
    AI_COLUMNS,
    CHANNEL_COLUMNS,
    CLASSIFY_COLUMNS,
    DOC_COLUMNS,
    EMBED_COLUMNS,
    LATER_COLUMNS,
    LEGACY_CATEGORY_MAP,
    META_COLUMNS,
    PIN_COLUMNS,
    PUBLIC_COLUMNS,
    SOURCE_COLUMNS,
    WIKI_COLUMNS,
    WIKI_EMBED_COLUMNS,
    WIKI_V2_COLUMNS,
)
from .tags import _rebuild_report_tags, _refresh_tag_counts

def migrate() -> None:
    """显式迁移入口：启动时调一次，不在每次 _connect() 里空转。

    之前挂在 _connect() 上是为了让老库「打开就对」，代价是每个请求都要查一次
    setting 表；迁移全量跑过一次之后，这个代价没有必要。
    """
    conn = _connect()
    try:
        _migrate_taxonomy(conn)
    finally:
        conn.close()


def _migrate_taxonomy(conn: sqlite3.Connection) -> None:
    """v0.19 一次性迁移：把来源值从分类轴挪到 channel 轴，并补齐渠道。

    只跑一次（setting.taxonomy_v2 记账）；之后的新文档在写入时就带 channel。
    """
    done = conn.execute("SELECT value FROM setting WHERE key = 'taxonomy_v2'").fetchone()
    if done is not None:
        return
    now = _now()
    for old, (new, channel) in LEGACY_CATEGORY_MAP.items():
        conn.execute(
            "UPDATE reports SET"
            " category = CASE WHEN category = ? THEN ? ELSE category END,"
            " category_rule = CASE WHEN category_rule = ? THEN ? ELSE category_rule END,"
            " category_ai = CASE WHEN category_ai = ? THEN ? ELSE category_ai END,"
            " channel = ?"
            " WHERE category = ? OR category_rule = ? OR category_ai = ?",
            (old, new, old, new, old, new, channel, old, old, old),
        )
    rows = conn.execute(
        "SELECT path, source FROM reports WHERE channel = ''"
    ).fetchall()
    for row in rows:
        channel = kb_index.channel_for(row["path"], row["source"] or "")
        if channel:
            conn.execute("UPDATE reports SET channel = ? WHERE path = ?", (channel, row["path"]))
    conn.execute(
        "INSERT INTO setting (key, value, updated_at) VALUES ('taxonomy_v2', '1', ?)"
        " ON CONFLICT(key) DO UPDATE SET value = '1', updated_at = excluded.updated_at",
        (now,),
    )
    conn.commit()


def _ensure_columns(conn: sqlite3.Connection) -> None:
    """给旧索引库补齐 P1 新增的 AI 列（幂等）。"""
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(reports)")}
    for column, definition in {
        **AI_COLUMNS,
        **EMBED_COLUMNS,
        **PUBLIC_COLUMNS,
        **META_COLUMNS,
        **CLASSIFY_COLUMNS,
        **PIN_COLUMNS,
        **WIKI_COLUMNS,
        **DOC_COLUMNS,
        **CHANNEL_COLUMNS,
        **LATER_COLUMNS,
        **SOURCE_COLUMNS,
    }.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE reports ADD COLUMN {column} {definition}")
    # v0.9：私有 blob 台账（内容寻址 + COS 加密镜像状态）。
    conn.execute(
        "CREATE TABLE IF NOT EXISTS blob ("
        " sha TEXT PRIMARY KEY,"
        " size INTEGER NOT NULL DEFAULT 0,"
        " mime TEXT NOT NULL DEFAULT '',"
        " name TEXT NOT NULL DEFAULT '',"
        " tier TEXT NOT NULL DEFAULT 'local',"
        " mirrored INTEGER NOT NULL DEFAULT 0,"
        " mirror_at TEXT NOT NULL DEFAULT '',"
        " created_at TEXT NOT NULL DEFAULT '',"
        " error TEXT NOT NULL DEFAULT ''"
        ")"
    )
    # 插件级设置（键值对）：目前用于记录用户选定的模型 provider/model。
    conn.execute(
        "CREATE TABLE IF NOT EXISTS setting ("
        " key TEXT PRIMARY KEY,"
        " value TEXT NOT NULL DEFAULT '',"
        " updated_at TEXT NOT NULL DEFAULT ''"
        ")"
    )
    # v1.0：报告附件（历史图片/CSS/数据文件）也进内容寻址存储，按原路径索引。
    conn.execute(
        "CREATE TABLE IF NOT EXISTS asset ("
        " path TEXT PRIMARY KEY,"
        " sha TEXT NOT NULL,"
        " mime TEXT NOT NULL DEFAULT '',"
        " size INTEGER NOT NULL DEFAULT 0,"
        " created_at TEXT NOT NULL DEFAULT ''"
        ")"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_asset_sha ON asset(sha)")
    # v0.14：块级索引（检索结果连回原文的锚点层）。内容来自 blob 里的原始 HTML，
    # 不依赖 reports.body；block_index 记录每篇的解析覆盖率与源指纹，用于增量重建。
    conn.execute(
        "CREATE TABLE IF NOT EXISTS block ("
        " path TEXT NOT NULL,"
        " ord INTEGER NOT NULL,"
        " kind TEXT NOT NULL DEFAULT 'p',"
        " heading TEXT NOT NULL DEFAULT '',"
        " text TEXT NOT NULL DEFAULT '',"
        " table_id INTEGER NOT NULL DEFAULT 0,"
        " chars INTEGER NOT NULL DEFAULT 0,"
        " embed BLOB,"
        " embed_model TEXT NOT NULL DEFAULT '',"
        " updated_at TEXT NOT NULL DEFAULT '',"
        " PRIMARY KEY (path, ord)"
        ")"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_block_path ON block(path)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS block_index ("
        " path TEXT PRIMARY KEY,"
        " source_hash TEXT NOT NULL DEFAULT '',"
        " blocks INTEGER NOT NULL DEFAULT 0,"
        " chars INTEGER NOT NULL DEFAULT 0,"
        " coverage REAL NOT NULL DEFAULT 0,"
        " at TEXT NOT NULL DEFAULT ''"
        ")"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_uid ON reports(uid)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_blob ON reports(blob_sha)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_kind ON reports(doc_kind)")
    conn.commit()


def _ensure_wiki_columns(conn: sqlite3.Connection) -> None:
    """给旧库的 wiki_page / wiki_article 表补齐向量列（幂等）。"""
    for table in ("wiki_page", "wiki_article"):
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        for column, definition in WIKI_EMBED_COLUMNS.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    # v0.30：文章的生命周期列（质量分 / 访问计数 / 变更说明）
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(wiki_article)")}
    for column, definition in WIKI_V2_COLUMNS.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE wiki_article ADD COLUMN {column} {definition}")
    conn.commit()


def _backfill_meta(conn: sqlite3.Connection) -> None:
    """给旧库补 v0.3 的时间戳与标签关系（幂等，只在确实缺数据时跑）。

    已有行没有「入库时间」，只能用文件 mtime 近似（写进 created_at）；新行由 sync()
    写入真实入库时间。标签关系从各行的 tags JSON 重建一次。
    """
    missing_time = conn.execute(
        "SELECT COUNT(*) AS n FROM reports WHERE created_at = ''"
    ).fetchone()["n"]
    if missing_time:
        conn.execute(
            "UPDATE reports SET created_at = strftime('%Y-%m-%dT%H:%M:%S', mtime, 'unixepoch', 'localtime')"
            " WHERE created_at = '' AND mtime > 0"
        )
        conn.execute("UPDATE reports SET created_at = ? WHERE created_at = ''", (_now(),))
    conn.execute("UPDATE reports SET updated_at = created_at WHERE updated_at = ''")
    conn.execute("UPDATE reports SET category_rule = category WHERE category_rule = ''")
    conn.execute("UPDATE reports SET series_rule = series WHERE series_rule = ''")
    links = conn.execute("SELECT COUNT(*) AS n FROM report_tags").fetchone()["n"]
    tagged = conn.execute(
        "SELECT COUNT(*) AS n FROM reports WHERE tags != '' AND tags != '[]'"
    ).fetchone()["n"]
    if not links and tagged:
        for row in conn.execute("SELECT path FROM reports").fetchall():
            _rebuild_report_tags(conn, row["path"])
        _refresh_tag_counts(conn)
    conn.commit()
