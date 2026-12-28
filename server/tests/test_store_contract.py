"""kb_store 的公共契约。

拆分模块（kb_store 从单文件拆成包）之后，这些名字必须仍然可用——它们是
routes / 其它 service / 测试直接调用的面。行为由各自的用例覆盖，这里只钉接口。
"""

from __future__ import annotations

PUBLIC = {
    # 连接与迁移
    "connect", "_connect", "migrate", "_migrate_taxonomy", "sync", "_now",
    # 报告
    "list_reports", "recent_reports", "tree", "review", "get_row", "get_report",
    "set_state", "bulk_update", "set_source_meta", "public_paths", "overview",
    "normalize_credibility", "CREDIBILITY_LEVELS",
    "all_paths", "existing_paths", "doc_stats", "backfill_published", "_row_to_item",
    "_filter_clause", "_load_json", "_norm_date", "_new_uid",
    # 检索
    "search", "hybrid_search", "vectors_snapshot", "_lexical_score", "_centered_cosine",
    "embed_stats", "next_pending_embedding", "set_embedding",
    "node_embed_stats", "article_embed_stats",
    # AI sidecar
    "AI_VERSION", "ai_stats", "set_ai", "set_ai_error",
    "classify_stats", "set_classify", "set_classify_error",
    "next_pending", "next_pending_classify",
    # 标签
    "normalize_tag", "tags_overview", "_rebuild_report_tags", "_refresh_tag_counts",
    # 图
    "graph_data", "invalidate_graph_cache", "replace_entity_edges",
    "personalized_pagerank", "ppr_report_boost",
    # Wiki
    "wiki_article_stats", "wiki_article_list", "wiki_article_detail",
    "save_wiki_article", "mark_wiki_article_stale", "archive_wiki_article",
    "delete_wiki_article", "wiki_articles_live", "wiki_articles_all",
    "wiki_articles_bulk", "record_wiki_job",
    # 文档与附件
    "get_document", "create_document", "update_document", "find_document_by_source_url",
    "put_asset", "get_asset", "asset_exists", "list_assets", "asset_stats",
    "count_reports_by_blob", "get_setting", "set_setting", "events_for",
    # 常量
    "_BODY_LIMIT", "CLASSIFY_VERSION",
}


def test_public_surface_exists():
    from app.services import kb_store

    missing = sorted(name for name in PUBLIC if not hasattr(kb_store, name))
    assert not missing, f"kb_store 少了这些名字：{missing}"


def test_core_helpers_are_callable():
    from app.services import kb_store

    assert callable(kb_store.connect)
    assert callable(kb_store.list_reports)
    assert callable(kb_store.create_document)
    assert kb_store._BODY_LIMIT > 0
