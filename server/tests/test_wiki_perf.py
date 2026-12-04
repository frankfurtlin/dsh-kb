"""性能护栏：遍历类操作不许退化成 N+1。

背景（2026-12-05）：`lint` 逐篇调 `wiki_article_detail()` / `_candidate()`，
90 篇跑出 **901 条 SELECT / 3.3 秒**；导出 389 条、矛盾配对 272 条。
改成批量查询后分别是 7 / 7 / 3 条。这里把上限钉住，谁再写成 N+1 就红。

数的是 SQL 语句条数，不是耗时——耗时随机器波动，条数是确定的。
"""

from __future__ import annotations

import pytest

from app.services import kb_store, kb_wiki
from app.services.kb_store import db

# 语句预算：留一点余量（多一篇少一篇不该红），但远小于 N+1 的量级。
BUDGET = {
    "lint": 20,
    "export": 20,
    "contradiction_pairs": 10,
    "index_markdown": 6,
}


@pytest.fixture()
def sql_counter(monkeypatch):
    """统计 SELECT 条数。"""
    counter = {"n": 0}
    original = db._connect

    def counting():
        conn = original()

        def on_sql(statement):
            if statement.strip().upper().startswith("SELECT"):
                counter["n"] += 1

        conn.set_trace_callback(on_sql)
        return conn

    monkeypatch.setattr(db, "_connect", counting)
    monkeypatch.setattr(kb_store, "_connect", counting)
    return counter


def _run(counter, fn):
    counter["n"] = 0
    fn()
    return counter["n"]


def test_lint_is_not_n_plus_one(sql_counter):
    total = _run(sql_counter, kb_wiki.lint)
    assert total <= BUDGET["lint"], f"lint 发了 {total} 条 SELECT（上限 {BUDGET['lint']}），是不是又逐篇查了？"


def test_export_is_not_n_plus_one(sql_counter):
    total = _run(sql_counter, kb_wiki.export_markdown_zip)
    assert total <= BUDGET["export"], f"导出发了 {total} 条 SELECT（上限 {BUDGET['export']}）"


def test_contradiction_pairs_is_not_n_plus_one(sql_counter):
    total = _run(sql_counter, lambda: kb_wiki.contradiction_pairs(20, 3))
    assert total <= BUDGET["contradiction_pairs"], f"矛盾配对发了 {total} 条 SELECT"


def test_index_markdown_is_cheap(sql_counter):
    total = _run(sql_counter, kb_wiki.index_markdown)
    assert total <= BUDGET["index_markdown"], f"index_markdown 发了 {total} 条 SELECT"


def test_bulk_helpers_agree_with_single_article_path(client):
    """批量接口与逐篇接口必须给出同一份数据，否则「快」就没有意义。"""
    kb_store.save_wiki_article(
        "topic-bulk",
        title="批量一致性",
        kind="topic",
        subject="批量一致性",
        overview="总览",
        body_md="# 批量一致性\n\n## 小节一\n\n正文 [1]。\n\n## 小节二\n\n正文 [1]。\n",
        source_hash="h1",
        sources=[{"path": "doc/bulk.html", "title": "来源", "n": 1}],
        model="test",
        quality=0.9,
    )
    articles = kb_store.wiki_articles_bulk(("live",))
    assert articles, "库里没有 live 文章"
    sample = next(item for item in articles if item["slug"] == "topic-bulk")
    detail = kb_store.wiki_article_detail(sample["slug"]) or {}
    assert sample["source_paths"] == [src["path"] for src in detail.get("sources") or []]
    assert sample["body_md"] == detail.get("body_md")


def test_sync_dir_refuses_to_wipe_on_empty_db(client, monkeypatch, tmp_path):
    """空库时不许清目录——否则「指错数据目录」会把别人的 wiki 删光。

    真实事故：验收脚本用临时数据目录起实例，启动自维护把仓库里 260 个页面删了。
    """
    import pathlib as _p

    from app.services.kb_wiki import render

    victim = tmp_path / "articles"
    victim.mkdir()
    (victim / "topic-old.md").write_text("旧页面", encoding="utf-8")
    monkeypatch.setattr("app.services.kb_wiki.render.config.WIKI_DIR", str(tmp_path))
    monkeypatch.setattr(render.kb_store, "wiki_articles_bulk", lambda states=("live",): [])

    result = render._sync_wiki_dir(dry_run=False)
    assert result.get("skipped") == "empty-db"
    assert (victim / "topic-old.md").exists(), "空库时不该删除任何文件"
