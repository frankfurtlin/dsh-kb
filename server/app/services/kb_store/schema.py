"""索引库的形状：建表 SQL、加的列、索引。改动全在这里，迁移逻辑在 `migrate`。

2026-12-05 从 `core.py` 拆出——一个 532 行的文件里同时装着建表语句、列清单和
五段迁移逻辑，改表结构得先翻过几十行 ALTER 的上下文。
"""

from __future__ import annotations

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

-- LLM Wiki v3（2026-12-28）：事实/缺口/冲突/来源笔记/运行账本/回验记录。
-- 事实带出处与有效区间；冲突与缺口是一等对象；来源笔记按 source_path 单写者。
CREATE TABLE IF NOT EXISTS wiki_fact (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    article_slug TEXT NOT NULL,
    fact_key TEXT NOT NULL,
    claim TEXT NOT NULL DEFAULT '',
    value TEXT NOT NULL DEFAULT '',
    unit TEXT NOT NULL DEFAULT '',
    basis TEXT NOT NULL DEFAULT '',
    period TEXT NOT NULL DEFAULT '',
    source_path TEXT NOT NULL DEFAULT '',
    source_title TEXT NOT NULL DEFAULT '',
    as_of TEXT NOT NULL DEFAULT '',
    valid_from TEXT NOT NULL DEFAULT '',
    valid_to TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',    -- active | superseded | conflict
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_wiki_fact_article ON wiki_fact(article_slug, status);

CREATE TABLE IF NOT EXISTS wiki_question (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    article_slug TEXT NOT NULL DEFAULT '',
    source_path TEXT NOT NULL DEFAULT '',
    question TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',      -- open | resolved | unresolvable
    answer TEXT NOT NULL DEFAULT '',
    answer_sources TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    UNIQUE(article_slug, question)
);
CREATE INDEX IF NOT EXISTS idx_wiki_question_status ON wiki_question(status);

CREATE TABLE IF NOT EXISTS wiki_conflict (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    article_slug TEXT NOT NULL DEFAULT '',
    other_slug TEXT NOT NULL DEFAULT '',
    topic TEXT NOT NULL DEFAULT '',
    claim_a TEXT NOT NULL DEFAULT '',
    claim_b TEXT NOT NULL DEFAULT '',
    source_a TEXT NOT NULL DEFAULT '',
    source_b TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',      -- open | resolved | ignored
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_wiki_conflict_status ON wiki_conflict(status);

CREATE TABLE IF NOT EXISTS wiki_source_note (
    source_path TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '{}',       -- JSON: facts / questions / relations
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS wiki_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL DEFAULT '',
    article_slug TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'running',    -- running | done | failed | budget_exceeded | partial
    stage TEXT NOT NULL DEFAULT '',
    done INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    budget_tokens INTEGER NOT NULL DEFAULT 0,
    spent_input INTEGER NOT NULL DEFAULT 0,
    spent_output INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_wiki_run_started ON wiki_run(started_at DESC);

CREATE TABLE IF NOT EXISTS wiki_verification (
    article_slug TEXT PRIMARY KEY,
    source_hash TEXT NOT NULL DEFAULT '',
    verified_at TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    issues INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT ''
);

-- v0.40：多轮问答（qa_turn）、问答卡/查询缓存（qa_card）、召回测试与评测题。
-- 知识版本计数器：由下方触发器在知识字段变化时原子递增；问答缓存指纹只读它。
CREATE TABLE IF NOT EXISTS knowledge_version (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    version INTEGER NOT NULL DEFAULT 0
);

-- 报告阅读状态版本：仅 read / starred / later / public 变化时递增；
-- 带 view 筛选的问答缓存用「知识版本 + 状态版本」做指纹，避免已读后命中旧答案。
CREATE TABLE IF NOT EXISTS state_version (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    version INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS qa_turn (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL DEFAULT '',
    question TEXT NOT NULL DEFAULT '',
    answer TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT 'all',
    filters TEXT NOT NULL DEFAULT '{}',
    citations TEXT NOT NULL DEFAULT '[]',
    assembly TEXT NOT NULL DEFAULT '{}',
    trace TEXT NOT NULL DEFAULT '{}',
    citation_check TEXT NOT NULL DEFAULT '{}',
    model TEXT NOT NULL DEFAULT '',
    cached INTEGER NOT NULL DEFAULT 0,
    cache_kind TEXT NOT NULL DEFAULT '',
    feedback INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_qa_turn_session ON qa_turn(session_id, id);

CREATE TABLE IF NOT EXISTS qa_card (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL DEFAULT 'faq',
    cache_key TEXT NOT NULL DEFAULT '',
    question TEXT NOT NULL DEFAULT '',
    answer TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT 'all',
    filters TEXT NOT NULL DEFAULT '{}',
    citations TEXT NOT NULL DEFAULT '[]',
    assembly TEXT NOT NULL DEFAULT '{}',
    trace TEXT NOT NULL DEFAULT '{}',
    citation_check TEXT NOT NULL DEFAULT '{}',
    stamp TEXT NOT NULL DEFAULT '',
    hits INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    UNIQUE(kind, cache_key)
);
CREATE INDEX IF NOT EXISTS idx_qa_card_kind ON qa_card(kind, id);

CREATE TABLE IF NOT EXISTS recall_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    q TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'auto',
    scope TEXT NOT NULL DEFAULT 'all',
    limit_n INTEGER NOT NULL DEFAULT 6,
    semantic_weight REAL NOT NULL DEFAULT 0.62,
    min_score REAL NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    returned INTEGER NOT NULL DEFAULT 0,
    elapsed_ms INTEGER NOT NULL DEFAULT 0,
    top_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS recall_case (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    q TEXT NOT NULL DEFAULT '',
    expected TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'auto',
    scope TEXT NOT NULL DEFAULT 'all',
    limit_n INTEGER NOT NULL DEFAULT 6,
    semantic_weight REAL NOT NULL DEFAULT 0.62,
    min_score REAL NOT NULL DEFAULT 0,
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

# 来源可信度（人工维护）：unknown 是未标；scope 是这份材料适用的边界。
SOURCE_COLUMNS = {
    "source_credibility": "TEXT NOT NULL DEFAULT 'unknown'",
    "source_scope": "TEXT NOT NULL DEFAULT ''",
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


WIKI_V2_COLUMNS = {
    "quality": "REAL NOT NULL DEFAULT 0",
    "citation_anchors": "TEXT NOT NULL DEFAULT '{}'",
    "source_hashes": "TEXT NOT NULL DEFAULT '{}'",
    "views": "INTEGER NOT NULL DEFAULT 0",
    "last_viewed_at": "TEXT NOT NULL DEFAULT ''",
    "changes": "TEXT NOT NULL DEFAULT '[]'",
}
