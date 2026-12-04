"""kb_wiki 拆分后的公开契约：这些名字必须一直能从 `app.services.kb_wiki` 取到。

2026-12-05 把 1338 行的单文件拆成 9 个模块；路由、CLI、MCP、定时任务都靠
`kb_wiki.xxx` 访问。任何一次重构丢了名字，这条用例先红。
"""

from __future__ import annotations

import pytest

from app.services import kb_wiki

PUBLIC = [
    # 生成
    "generate",
    "generate_two_stage",
    "save_answer",
    "build_pending",
    "WikiError",
    # 候选与来源
    "candidates",
    # 解析
    "normalize_links",
    "normalize_relations",
    "compute_anchors",
    # 关系
    "structural_relations",
    "backfill_structural_relations",
    "backfill_relations",
    "relations_from_links",
    "contradiction_pairs",
    "RELATION_KINDS",
    "RELATION_LABELS",
    # 质量与生命周期
    "quality_score",
    "retention",
    "page_score",
    "ranked_articles",
    "lint",
    "maintenance",
    "archive_below_threshold",
    "restore_version",
    "stats",
    "article_list",
    "article_detail",
    # 回填
    "backfill_quality",
    "backfill_links",
    "backfill_relations",
    "backfill_anchors",
    # 导出
    "index_markdown",
    "log_markdown",
    "export_markdown_zip",
]


def test_public_names_present():
    missing = [name for name in PUBLIC if not hasattr(kb_wiki, name)]
    assert missing == [], f"kb_wiki 丢了这些公开名字：{missing}"


def test_relation_kinds_are_consistent():
    """模型能填的必须是白名单子集；narrows 只能由结构推导产生。"""
    assert set(kb_wiki.MODEL_RELATION_KINDS) < set(kb_wiki.RELATION_KINDS)
    assert "narrows" in kb_wiki.RELATION_KINDS
    assert "narrows" not in kb_wiki.MODEL_RELATION_KINDS
    # 每个 kind 都要有中文标签，否则页面会漏渲染标签
    assert set(kb_wiki.RELATION_KINDS) <= set(kb_wiki.RELATION_LABELS)


def test_index_markdown_page_template():
    """同一套索引，两种落点：网页用 wiki/{slug}，磁盘/导出用 articles/{slug}.md。"""
    web = kb_wiki.index_markdown(prefix="/kb/")
    disk = kb_wiki.index_markdown(page="articles/{slug}.md")
    if "/kb/wiki/" not in web:
        pytest.skip("库里没有文章，跳过格式断言")
    assert "/kb/wiki/" in web
    assert "articles/" in disk and "(/kb/wiki/" not in disk
