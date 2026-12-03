"""建表、列迁移与历史数据回填。"""

from __future__ import annotations

import sqlite3

from app.services import kb_index

from .tags import _rebuild_report_tags, _refresh_tag_counts
from .db import _connect, _now

__all__ = [
    "CLASSIFY_VERSION",
    "EMBED_COLUMNS",
    "PUBLIC_COLUMNS",
    "META_COLUMNS",
    "CLASSIFY_COLUMNS",
    "LATER_COLUMNS",
    "CHANNEL_COLUMNS",
    "LEGACY_CATEGORY_MAP",
    "PIN_COLUMNS",
    "WIKI_COLUMNS",
    "DOC_COLUMNS",
    "AI_COLUMNS",
    "WIKI_EMBED_COLUMNS",
    "migrate",
]

CLASSIFY_VERSION = 1  # AI 分类提示词/规则版本：升级会让所有报告重新分类


_BODY_LIMIT = 20000


_SUMMARY_LIMIT = 180


_SNIPPET_LIMIT = 160


_SCHEMA = """
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    series TEXT NOT NULL DEFAULT '',
    date TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    mtime INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    read INTEGER NOT NULL DEFAULT 0,
    starred INTEGER NOT NULL DEFAULT 0,
    later INTEGER NOT NULL DEFAULT 0,
    later_at TEXT NOT NULL DEFAULT '',
    summary_ai TEXT NOT NULL DEFAULT '',
    key_points TEXT NOT NULL DEFAULT '[]',
    entities TEXT NOT NULL DEFAULT '[]',
    tags TEXT NOT NULL DEFAULT '[]',
    ai_version INTEGER NOT NULL DEFAULT 0,
    ai_at TEXT NOT NULL DEFAULT '',
    ai_error TEXT NOT NULL DEFAULT '',
    public INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_reports_date ON reports(date);
CREATE INDEX IF NOT EXISTS idx_reports_category ON reports(category);
CREATE INDEX IF NOT EXISTS idx_reports_series ON reports(series);

-- 标签关系表：标签从「JSON 文本」升级为一等公民。
CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    reports INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS report_tags (
    report_id INTEGER NOT NULL,
    tag_id INTEGER NOT NULL,
    source TEXT NOT NULL DEFAULT 'ai',
    created_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (report_id, tag_id)
);
CREATE INDEX IF NOT EXISTS idx_report_tags_tag ON report_tags(tag_id);
CREATE TABLE IF NOT EXISTS tag_aliases (
    alias TEXT PRIMARY KEY,
    canonical_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT ''
);
-- 变更轨迹：AI 重分类/改标签、人工覆盖、状态变更都留痕（append-only）。
CREATE TABLE IF NOT EXISTS report_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    model TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_report_events_path ON report_events(path, id);

-- P10：知识图谱 + LLM Wiki。wiki 页是 reports 与 AI 实体的派生产物，
-- 这里只存索引与引用关系；正文 markdown 同时写到 GRAPH_DIR/pages/<slug>.md。
CREATE TABLE IF NOT EXISTS wiki_page (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'entity',       -- entity | topic | query
    title TEXT NOT NULL,
    entity_type TEXT NOT NULL DEFAULT '',
    body_md TEXT NOT NULL DEFAULT '',
    source_hash TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'live',        -- live | stale | archived
    report_count INTEGER NOT NULL DEFAULT 0,
    generated_by TEXT NOT NULL DEFAULT 'deterministic',
    model TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_wiki_page_kind ON wiki_page(kind, state);

-- 页内出链：target_slug 指向另一张 wiki 页（[[slug|label]]）。
CREATE TABLE IF NOT EXISTS wiki_link (
    page_id INTEGER NOT NULL,
    target_slug TEXT NOT NULL,
    PRIMARY KEY (page_id, target_slug)
);
CREATE INDEX IF NOT EXISTS idx_wiki_link_target ON wiki_link(target_slug);

-- 页的来源报告（反向引用）：删除/更新报告时靠它定位要重建的页。
CREATE TABLE IF NOT EXISTS wiki_source (
    page_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    contribution TEXT NOT NULL DEFAULT 'entity',
    PRIMARY KEY (page_id, path)
);
CREATE INDEX IF NOT EXISTS idx_wiki_source_path ON wiki_source(path);

-- P11：实体共现边（多行关系）。weight = 同篇报告共同出现的篇数；
-- 无向边按 (source_slug < target_slug) 规范化，kind 预留 cooccur/related/manual。
CREATE TABLE IF NOT EXISTS entity_edges (
    source_slug TEXT NOT NULL,
    target_slug TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'cooccur',
    weight INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (source_slug, target_slug, kind)
);
CREATE INDEX IF NOT EXISTS idx_entity_edges_source ON entity_edges(source_slug);
CREATE INDEX IF NOT EXISTS idx_entity_edges_target ON entity_edges(target_slug);

-- 增量编译台账：hash 命中即跳过，失败可重试。
CREATE TABLE IF NOT EXISTS compile_job (
    report_path TEXT NOT NULL,
    page_slug TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',    -- pending | done | failed
    attempts INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (report_path, page_slug)
);

-- P13：LLM Wiki 文章（模型撰写，带 [n] 来源引用；与图谱节点分表分目录）。
CREATE TABLE IF NOT EXISTS wiki_article (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'topic',        -- topic | entity | overview | answer
    subject TEXT NOT NULL DEFAULT '',
    overview TEXT NOT NULL DEFAULT '',
    body_md TEXT NOT NULL DEFAULT '',
    source_hash TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'live',        -- live | stale | archived
    model TEXT NOT NULL DEFAULT '',
    takeaway_count INTEGER NOT NULL DEFAULT 0,
    source_count INTEGER NOT NULL DEFAULT 0,
    quality REAL NOT NULL DEFAULT 0,           -- 确定性质量分 0-1（引用覆盖、来源数、长度）
    views INTEGER NOT NULL DEFAULT 0,          -- 被打开次数，参与衰减排序
    last_viewed_at TEXT NOT NULL DEFAULT '',
    changes TEXT NOT NULL DEFAULT '[]',        -- 最近一次重写相对上一版的变化说明
    citation_anchors TEXT NOT NULL DEFAULT '{}', -- 引用 [n] → 来源块 {n: {path, ord}}
    source_hashes TEXT NOT NULL DEFAULT '{}',    -- 每篇来源的指纹，用于章节级增量更新
    generated_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_wiki_article_state ON wiki_article(state, updated_at);

-- 历史版本：每次重写前把上一版存下来，只留最近 5 版（V2 的 supersession 落地）
CREATE TABLE IF NOT EXISTS wiki_article_version (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    overview TEXT NOT NULL DEFAULT '',
    body_md TEXT NOT NULL DEFAULT '',
    source_hash TEXT NOT NULL DEFAULT '',
    source_count INTEGER NOT NULL DEFAULT 0,
    quality REAL NOT NULL DEFAULT 0,
    model TEXT NOT NULL DEFAULT '',
    generated_at TEXT NOT NULL DEFAULT '',
    archived_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_wiki_version_slug ON wiki_article_version(slug, id DESC);

-- 页与页之间的出链：正文里的 [[wiki:slug|label]]
CREATE TABLE IF NOT EXISTS wiki_article_link (
    article_id INTEGER NOT NULL,
    target_slug TEXT NOT NULL,
    PRIMARY KEY (article_id, target_slug)
);
CREATE INDEX IF NOT EXISTS idx_wiki_article_link_target ON wiki_article_link(target_slug);

-- 有类型的语义关系（v0.31）：uses / depends_on / contradicts / supersedes / related。
-- 与 entity_edges 的区别：这里是「模型在正文里写了依据」的关系，带 evidence，可直接用于推理展示；
-- entity_edges 是共现统计，只用于检索排序与画布。
CREATE TABLE IF NOT EXISTS wiki_relation (
    source_slug TEXT NOT NULL,
    target_slug TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'related',
    confidence REAL NOT NULL DEFAULT 0.5,
    evidence TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (source_slug, target_slug, kind)
);
CREATE INDEX IF NOT EXISTS idx_wiki_relation_target ON wiki_relation(target_slug);

-- 变更日志：index.md / log.md 与审计轨迹的数据源
CREATE TABLE IF NOT EXISTS wiki_change_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL DEFAULT '',          -- generate | rewrite | lint | archive | answer
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_wiki_change_log_time ON wiki_change_log(created_at DESC);

CREATE TABLE IF NOT EXISTS wiki_article_source (
    article_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,       -- 正文里的引用编号 [n]
    title TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (article_id, path)
);
CREATE INDEX IF NOT EXISTS idx_wiki_article_source_path ON wiki_article_source(path);

-- 生成队列：手动/后台排队的文章；状态 pending | running | done | failed。
CREATE TABLE IF NOT EXISTS wiki_article_job (
    slug TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
"""


EMBED_COLUMNS = {
    "embedding": "BLOB",
    "embed_model": "TEXT NOT NULL DEFAULT ''",
    "embed_at": "TEXT NOT NULL DEFAULT ''",
}


PUBLIC_COLUMNS = {
    "public": "INTEGER NOT NULL DEFAULT 0",
}


META_COLUMNS = {
    "created_at": "TEXT NOT NULL DEFAULT ''",
    "updated_at": "TEXT NOT NULL DEFAULT ''",
    "read_at": "TEXT NOT NULL DEFAULT ''",
    "starred_at": "TEXT NOT NULL DEFAULT ''",
    "public_at": "TEXT NOT NULL DEFAULT ''",
    "ai_model": "TEXT NOT NULL DEFAULT ''",
}


CLASSIFY_COLUMNS = {
    "category_rule": "TEXT NOT NULL DEFAULT ''",
    "series_rule": "TEXT NOT NULL DEFAULT ''",
    "category_ai": "TEXT NOT NULL DEFAULT ''",
    "series_ai": "TEXT NOT NULL DEFAULT ''",
    "classify_version": "INTEGER NOT NULL DEFAULT 0",
    "classify_at": "TEXT NOT NULL DEFAULT ''",
    "classify_model": "TEXT NOT NULL DEFAULT ''",
    "classify_error": "TEXT NOT NULL DEFAULT ''",
}


LATER_COLUMNS = {
    "later": "INTEGER NOT NULL DEFAULT 0",
    "later_at": "TEXT NOT NULL DEFAULT ''",
}


CHANNEL_COLUMNS = {
    "channel": "TEXT NOT NULL DEFAULT ''",
}


LEGACY_CATEGORY_MAP = {
    "博客": ("话题精读", "博客"),
    "剪藏": ("话题精读", "剪藏"),
    "周度推送": ("市场全景", "周报"),
    "资讯日报": ("市场全景", "情报流"),
}


PIN_COLUMNS = {
    "category_pinned": "INTEGER NOT NULL DEFAULT 0",
}


# v0.30：wiki 生命周期（质量分 / 访问计数 / 变更说明）
WIKI_V2_COLUMNS = {
    "quality": "REAL NOT NULL DEFAULT 0",
    "citation_anchors": "TEXT NOT NULL DEFAULT '{}'",
    "source_hashes": "TEXT NOT NULL DEFAULT '{}'",
    "views": "INTEGER NOT NULL DEFAULT 0",
    "last_viewed_at": "TEXT NOT NULL DEFAULT ''",
    "changes": "TEXT NOT NULL DEFAULT '[]'",
}

WIKI_COLUMNS = {
    "content_hash": "TEXT NOT NULL DEFAULT ''",
}


DOC_COLUMNS = {
    "uid": "TEXT NOT NULL DEFAULT ''",
    "doc_kind": "TEXT NOT NULL DEFAULT 'file'",
    "mime": "TEXT NOT NULL DEFAULT ''",
    "blob_sha": "TEXT NOT NULL DEFAULT ''",
    "thumb_sha": "TEXT NOT NULL DEFAULT ''",
    "published_at": "TEXT NOT NULL DEFAULT ''",
    "source": "TEXT NOT NULL DEFAULT 'file'",
    "storage_tier": "TEXT NOT NULL DEFAULT 'local'",
    # 剪藏/导入类文档的来源链接：同一条链接重复剪藏走「更新」而不是新建副本。
    "source_url": "TEXT NOT NULL DEFAULT ''",
}


AI_COLUMNS = {
    "summary_ai": "TEXT NOT NULL DEFAULT ''",
    "key_points": "TEXT NOT NULL DEFAULT '[]'",
    "entities": "TEXT NOT NULL DEFAULT '[]'",
    "tags": "TEXT NOT NULL DEFAULT '[]'",
    "ai_version": "INTEGER NOT NULL DEFAULT 0",
    "ai_at": "TEXT NOT NULL DEFAULT ''",
    "ai_error": "TEXT NOT NULL DEFAULT ''",
}


WIKI_EMBED_COLUMNS = {
    "embedding": "BLOB",
    "embed_model": "TEXT NOT NULL DEFAULT ''",
    "embed_at": "TEXT NOT NULL DEFAULT ''",
}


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
