"""LLM Wiki v2：交叉引用、生命周期、索引日志、探索回流。

对照的三份一手材料：Karpathy 原版（index.md/log.md + 交叉引用）、
Rohit 的 V2（置信度 / supersession / 自愈 lint / 质量分 / 遗忘曲线）。
这里只测「机制存在且行为正确」，不测模型输出好坏。
"""

from __future__ import annotations

import json

import pytest

from app.services import kb_store, kb_wiki


def _doc(conn_path: str, title: str, date: str, body: str = "") -> str:
    result = kb_store.create_document(
        title=title,
        path=conn_path,
        body=body or f"{title} 的正文，用来做 wiki 来源。",
        category="话题精读",
        date=date,
        source="test",
    )
    return result["path"] if isinstance(result, dict) else conn_path


def _seed_article(client, slug="topic-test", source_paths=None):
    sources = [{"path": p, "title": f"来源 {i}", "n": i + 1} for i, p in enumerate(source_paths or [])]
    return kb_store.save_wiki_article(
        slug,
        title="测试文章",
        kind="topic",
        subject="测试",
        overview="总览",
        body_md="# 测试文章\n\n## 小节\n\n正文 [1] 引用。\n",
        source_hash="hash-1",
        sources=sources,
        model="test",
        takeaways=1,
    )


# ---------- P0-2：交叉引用 ----------


def test_normalize_links_rewrites_known_slugs_only():
    catalog = [{"slug": "topic-a", "title": "主题 A"}, {"slug": "entity-b", "title": "实体 B"}]
    body = "见 [[topic-a]] 与 [[entity-b|模型写错的别名]]，不存在的 [[topic-x]] 保持文字。"
    out, used = kb_wiki.normalize_links(body, catalog, "topic-self")
    assert "[[wiki:topic-a|主题 A]]" in out
    # 链接文字以目录标题为准：模型给的 label 经常和目标页标题对不上
    assert "[[wiki:entity-b|实体 B]]" in out
    assert "模型写错的别名" not in out
    assert "topic-x" not in out.split("不存在的")[1].split("保持")[0] or "topic-x" in out
    assert used == ["topic-a", "entity-b"]


def test_normalize_links_drops_self_reference():
    catalog = [{"slug": "topic-a", "title": "主题 A"}]
    out, used = kb_wiki.normalize_links("自引用 [[topic-a]]", catalog, "topic-a")
    assert used == []
    assert "[[wiki:" not in out


def test_article_links_roundtrip(client):
    _seed_article(client, slug="topic-1")
    _seed_article(client, slug="topic-2")
    kb_store.set_wiki_body("topic-1", "# 测试文章\n\n## 小节\n\n见 [[wiki:topic-2|主题 2]]\n", links=["topic-2"])
    assert kb_store.wiki_outgoing_links("topic-1") == ["topic-2"]
    backlinks = [item["slug"] for item in kb_store.wiki_backlinks("topic-2")]
    assert "topic-1" in backlinks


# ---------- P1-4：版本与 supersession ----------


def test_rewrite_archives_previous_version(client):
    _seed_article(client, slug="topic-diff")
    before = kb_store.wiki_article_detail("topic-diff")["body_md"]
    _seed_article(client, slug="topic-diff")
    # 内容不变不产生版本
    assert kb_store.wiki_article_versions("topic-diff") == []

    kb_store.save_wiki_article(
        "topic-diff", title="第二版", kind="topic", subject="测试", overview="新总览",
        body_md="# 第二版\n\n## 新小节\n\n换了内容 [1]。\n", source_hash="hash-2",
        sources=[{"path": "doc/x.html", "title": "来源"}], model="test", quality=0.8,
        changes=["补了 11-30 的数据"],
    )
    versions = kb_store.wiki_article_versions("topic-diff")
    assert len(versions) == 1
    assert versions[0]["body_md"] == before
    detail = kb_store.wiki_article_detail("topic-diff")
    assert detail["quality"] == pytest.approx(0.8)
    assert json.loads(detail["changes"]) == ["补了 11-30 的数据"]


def test_version_history_keeps_at_most_five(client):
    for index in range(8):
        kb_store.save_wiki_article(
            "topic-roll", title=f"第{index}版", kind="topic", subject="测试", overview="o",
            body_md=f"# 第{index}版\n\n## 小节\n\n内容 {index} [1]。\n", source_hash=f"h{index}",
            sources=[{"path": "doc/x.html", "title": "来源"}], model="test",
        )
    assert len(kb_store.wiki_article_versions("topic-roll")) == 5


# ---------- P1-5 / P1-6：质量分与置信度 ----------


def test_quality_score_penalises_missing_citations():
    strong = {
        "sections": [{"body": "有引用 [1]"}, {"body": "也有 [2]"}],
        "body_md": "# t\n\n## a\n\n有引用 [1]\n\n## b\n\n也有 [2]\n" + "字" * 1600,
    }
    weak = {"sections": [{"body": "没有引用"}, {"body": "也没有"}], "body_md": "# t\n\n## a\n\n没有引用\n"}
    sources = [{"path": "a"}, {"path": "b"}]
    good = kb_wiki.quality_score(strong, sources, [])
    bad = kb_wiki.quality_score(weak, sources, [])
    assert good["score"] > bad["score"]
    assert good["coverage"] == 1.0 and bad["coverage"] == 0.0


def test_quality_score_flags_unmapped_citation():
    article = {"sections": [{"body": "引用 [9]"}], "body_md": "# t\n\n## a\n\n引用 [9]\n"}
    result = kb_wiki.quality_score(article, [{"path": "a"}], [])
    assert result["mapped"] == 0.0


# ---------- P0-1：index.md / log.md ----------


def test_index_markdown_lists_articles(client):
    _seed_article(client, slug="topic-index")
    text = kb_wiki.index_markdown()
    assert "# LLM Wiki 索引" in text
    assert "topic-index" in text
    assert "## 主题" in text


def test_log_markdown_is_append_only(client):
    _seed_article(client, slug="topic-log")
    text = kb_wiki.log_markdown(limit=20)
    assert "topic-log" in text
    assert text.count("## [") >= 1


# ---------- P0-3：自愈 lint ----------


def test_lint_fix_archives_article_without_sources(client):
    kb_store.save_wiki_article(
        "topic-orphan", title="孤儿", kind="topic", subject="测试", overview="o",
        body_md="# 孤儿\n", source_hash="h", sources=[], model="test",
    )
    report = kb_wiki.lint(fix=True)
    slugs = [item["slug"] for item in report["fixed"]]
    assert "topic-orphan" in slugs
    detail = kb_store.wiki_article_detail("topic-orphan")
    assert detail["state"] == "archived"


# ---------- P2-8：衰减与排序 ----------


def test_retention_decays_and_reinforcement_resets():
    old = {"generated_at": "2020-01-01T00:00:00", "views": 0, "quality": 0.5}
    fresh = {"generated_at": kb_store._now(), "views": 0, "quality": 0.5}
    assert kb_wiki.retention(old) < kb_wiki.retention(fresh)
    reinforced = dict(old, last_viewed_at=kb_store._now())
    assert kb_wiki.retention(reinforced) > kb_wiki.retention(old)


def test_page_score_prefers_high_quality():
    base = {"generated_at": kb_store._now(), "views": 0, "source_count": 6}
    low = kb_wiki.page_score(dict(base, quality=0.1))
    high = kb_wiki.page_score(dict(base, quality=0.95))
    assert high > low


# ---------- P2-7：探索回流 ----------


def test_save_answer_creates_article(client):
    report = kb_wiki.save_answer(
        "两融余额现在什么水平？",
        "2.1–2.3 万亿高位[1]。",
        [{"n": 1, "path": "doc/6b0fc6b07cc357d2.html", "title": "A股全景"}],
        model="test",
    )
    detail = kb_store.wiki_article_detail(report["slug"])
    assert detail is not None
    assert detail["kind"] == "answer"
    assert "两融余额" in detail["title"]
    assert len(detail["sources"]) == 1


def test_save_answer_rejects_empty(client):
    with pytest.raises(kb_wiki.WikiError):
        kb_wiki.save_answer("", "", [], model="test")


# ---------- v0.31：lint 只看 live / 质量门槛 ----------


def test_lint_ignores_archived_articles(client):
    kb_store.save_wiki_article(
        "topic-archived", title="已归档", kind="topic", subject="x", overview="o",
        body_md="# 已归档\n", source_hash="h", sources=[], model="test",
    )
    kb_store.archive_wiki_article("topic-archived")
    report = kb_wiki.lint()
    assert "topic-archived" not in [item["slug"] for item in report["empty"]]
    assert report["checked"] == len([i for i in kb_store.wiki_articles_live() if i["state"] == "live"])


def test_ranked_articles_deprioritises_low_quality(client):
    base = dict(kind="topic", subject="x", overview="o", model="test",
                sources=[{"path": "doc/x.html", "title": "来源"}], source_hash="h")
    kb_store.save_wiki_article("topic-good", title="好", body_md="# 好\n", quality=0.9, **base)
    kb_store.save_wiki_article("topic-mid", title="中", body_md="# 中\n", quality=0.6, **base)
    kb_store.save_wiki_article("topic-bad", title="差", body_md="# 差\n", quality=0.2, **base)
    ranked = {item["slug"]: item for item in kb_wiki.ranked_articles(limit=50)}
    assert ranked["topic-good"]["score"] > ranked["topic-bad"]["score"]
    assert ranked["topic-mid"]["needs_review"] is True
    assert ranked["topic-bad"]["needs_review"] is False
