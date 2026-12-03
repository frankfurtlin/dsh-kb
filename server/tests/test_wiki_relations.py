"""有类型的语义关系（v0.31）：uses / depends_on / contradicts / supersedes / related。

原则：没有依据就不连。目标必须在已有页面目录里、kind 必须在枚举里、必须带 evidence。
"""

from __future__ import annotations

import pytest

from app.services import kb_store, kb_wiki

CATALOG = [
    {"slug": "entity-半导体", "title": "半导体"},
    {"slug": "topic-两融", "title": "两融"},
]


def test_relation_requires_known_target():
    out = kb_wiki.normalize_relations(
        [{"target": "entity-不存在", "kind": "uses", "evidence": "正文说用了"}], CATALOG, "topic-x"
    )
    assert out == []


def test_relation_requires_evidence():
    out = kb_wiki.normalize_relations([{"target": "entity-半导体", "kind": "uses"}], CATALOG, "topic-x")
    assert out == []


def test_relation_kind_alias_and_whitelist():
    out = kb_wiki.normalize_relations(
        [
            {"target": "entity-半导体", "kind": "depends on", "evidence": "依赖半导体出货"},
            {"target": "topic-两融", "kind": "随便写的", "evidence": "x"},
        ],
        CATALOG,
        "topic-x",
    )
    assert [item["kind"] for item in out] == ["depends_on"]


def test_relation_drops_self_and_caps_six():
    catalog = [{"slug": f"entity-{i}", "title": f"实体{i}"} for i in range(9)]
    payload = [{"target": f"entity-{i}", "kind": "uses", "evidence": f"依据{i}"} for i in range(9)]
    payload.append({"target": "topic-x", "kind": "related", "evidence": "自引用"})
    out = kb_wiki.normalize_relations(payload, catalog + [{"slug": "topic-x", "title": "自己"}], "topic-x")
    assert len(out) == 6
    assert all(item["target"] != "topic-x" for item in out)


def test_relation_dedupes_same_target_and_kind():
    payload = [{"target": "entity-半导体", "kind": "uses", "evidence": f"依据{i}"} for i in range(3)]
    out = kb_wiki.normalize_relations(payload, CATALOG, "topic-x")
    assert len(out) == 1


def test_relation_confidence_clamped():
    out = kb_wiki.normalize_relations(
        [{"target": "entity-半导体", "kind": "uses", "evidence": "e", "confidence": 5}], CATALOG, "topic-x"
    )
    assert out[0]["confidence"] == pytest.approx(0.9)


def test_relations_roundtrip_in_store(client):
    kb_store.save_wiki_article(
        "topic-rel", title="关系页", kind="topic", subject="关系", overview="o",
        body_md="# 关系页\n\n## 小节\n\n正文 [1]。\n", source_hash="h1",
        sources=[{"path": "doc/x.html", "title": "来源"}], model="test",
        relations=[{"target": "entity-半导体", "kind": "uses", "confidence": 0.6, "evidence": "用了半导体数据"}],
    )
    out = kb_store.wiki_relations("topic-rel")
    assert len(out) == 1
    assert out[0]["kind"] == "uses"
    assert out[0]["evidence"] == "用了半导体数据"


def test_relations_replaced_on_rewrite(client):
    base = dict(title="关系页", kind="topic", subject="关系", overview="o",
                sources=[{"path": "doc/x.html", "title": "来源"}], model="test")
    kb_store.save_wiki_article("topic-rel2", body_md="# v1\n", source_hash="h1",
                               relations=[{"target": "entity-半导体", "kind": "uses", "evidence": "旧"}], **base)
    kb_store.save_wiki_article("topic-rel2", body_md="# v2\n", source_hash="h2",
                               relations=[{"target": "topic-两融", "kind": "contradicts", "evidence": "新"}], **base)
    out = kb_store.wiki_relations("topic-rel2")
    assert [(item["target_slug"], item["kind"]) for item in out] == [("topic-两融", "contradicts")]


def test_article_page_renders_relation_block(client):
    kb_store.save_wiki_article(
        "topic-page-rel", title="关系渲染", kind="topic", subject="关系", overview="o",
        body_md="# 关系渲染\n\n## 小节\n\n正文 [1]。\n", source_hash="h", 
        sources=[{"path": "doc/x.html", "title": "来源"}], model="test",
        relations=[{"target": "entity-半导体", "kind": "depends_on", "evidence": "结论依赖半导体"}],
    )
    html = client.get("/wiki/topic-page-rel").text
    assert "关系" in html
    assert "依赖" in html
    assert "结论依赖半导体" in html


def test_relations_from_links_fallback():
    catalog = [{"slug": "entity-半导体", "title": "半导体"}, {"slug": "topic-两融", "title": "两融"}]
    typed = [{"target": "topic-两融", "kind": "uses", "confidence": 0.6, "evidence": "用了两融数据"}]
    out = kb_wiki.relations_from_links(["topic-两融", "entity-半导体"], catalog, typed)
    kinds = {item["target"]: item["kind"] for item in out}
    assert kinds == {"topic-两融": "uses", "entity-半导体": "related"}


def test_relation_target_accepts_title_or_subject():
    catalog = [{"slug": "entity-半导体", "title": "半导体"}, {"slug": "topic-两融", "title": "两融观察"}]
    out = kb_wiki.normalize_relations(
        [
            {"target": "半导体", "kind": "uses", "evidence": "按标题写"},
            {"target": "两融", "kind": "depends_on", "evidence": "按主题名写"},
        ],
        catalog,
        "topic-x",
    )
    assert {item["target"] for item in out} == {"entity-半导体", "topic-两融"}


# ---------- 质量守卫与回滚 ----------


def test_restore_version_brings_back_previous_body(client):
    base = dict(kind="topic", subject="回滚", overview="o", model="test",
                sources=[{"path": "doc/x.html", "title": "来源"}])
    kb_store.save_wiki_article("topic-rollback", title="好版本", body_md="# 好版本\n\n## 小节\n\n内容 [1]。\n",
                               source_hash="h1", quality=0.9, **base)
    good_id = kb_store.wiki_article_versions("topic-rollback")
    kb_store.save_wiki_article("topic-rollback", title="坏版本", body_md="# 坏\n", source_hash="h2",
                               quality=0.2, **base)
    assert kb_store.wiki_article_detail("topic-rollback")["title"] == "坏版本"
    result = kb_wiki.restore_version("topic-rollback")
    assert result["ok"] is True
    detail = kb_store.wiki_article_detail("topic-rollback")
    assert detail["title"] == "好版本"
    assert detail["quality"] == pytest.approx(0.9)


def test_restore_without_history_raises(client):
    kb_store.save_wiki_article("topic-fresh", title="新页", kind="topic", subject="新", overview="o",
                               body_md="# 新\n", source_hash="h", sources=[], model="test")
    with pytest.raises(kb_wiki.WikiError):
        kb_wiki.restore_version("topic-fresh")
