"""分类治理：主题轴与渠道轴分开之后的行为。"""

from __future__ import annotations

from app.services import kb_index, kb_store


def test_channel_for_maps_prefixes_and_sources():
    cases = [
        ("20260328/blog-llm-token-interview-guide.html", "legacy-import", "博客"),
        ("20261119/clip-全球唯一.html", "legacy-import", "剪藏"),
        ("doc/6b0da3a28bb02c71.html", "clip", "剪藏"),
        ("doc/6b0e9d9e37ab6c40.html", "paste", "剪藏"),
        ("20261122/digest-weekly-20261122.html", "legacy-import", "周报"),
        ("doc/6b0a280716a22489.html", "digest", "周报"),
        ("doc/6b06df33a756504f.html", "pipeline", "情报流"),
        ("20261201/a-share-market-overview.html", "legacy-import", ""),
    ]
    for rel, source, expected in cases:
        assert kb_index.channel_for(rel, source) == expected, rel


def test_categories_are_topics_only():
    # 来源词不许再出现在主题枚举里（2026-12 之前的分类法把两轴混在一起）
    for word in ("博客", "剪藏", "周度推送", "资讯日报"):
        assert word not in kb_index.CATEGORIES
    assert "剪藏" in kb_index.CHANNELS


def test_tree_exposes_channels(client):
    tree = client.get("/api/kb/tree").json()
    assert isinstance(tree["channels"], list)


def test_clip_document_lands_in_topic_and_channel(client):
    doc = kb_store.create_document(
        title="渠道轴验收：剪藏一篇",
        body="剪藏正文" * 20,
        source="clip",
        content_hash="taxonomy-channel-test",
    )
    assert doc["category"] in kb_index.CATEGORIES
    assert doc["channel"] == "剪藏"

    listed = client.get("/api/kb", params={"channel": "剪藏"}).json()
    assert listed["total"] >= 1
    assert all(item["channel"] == "剪藏" for item in listed["items"])
    paths = [item["path"] for item in listed["items"]]
    assert doc["path"] in paths


def test_migrate_taxonomy_is_idempotent(client):
    conn = kb_store._connect()
    try:
        kb_store._migrate_taxonomy(conn)
        kb_store._migrate_taxonomy(conn)
        row = conn.execute("SELECT value FROM setting WHERE key = 'taxonomy_v2'").fetchone()
        assert row is not None and row["value"] == "1"
        legacy = conn.execute(
            "SELECT COUNT(*) AS n FROM reports WHERE category IN ('博客', '剪藏', '周度推送', '资讯日报')"
        ).fetchone()["n"]
        assert legacy == 0
    finally:
        conn.close()
