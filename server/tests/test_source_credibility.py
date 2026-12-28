"""来源可信度 / 适用范围：字段、接口、筛选与审计。"""

from __future__ import annotations

from app.services import kb_search, kb_store

A_SHARE = "20260101/a-share-report.html"
XHS = "20260115/xhs-note.html"
STOCK = "20251231/stock-601800.html"


def _post_meta(client, path: str, **fields):
    return client.post("/api/kb/source-meta", json={"path": path, **fields})


def _item(client, path: str) -> dict:
    return client.get(f"/api/kb/report/{path}").json()["item"]


def test_source_credibility_defaults_to_unknown(client):
    listed = client.get("/api/kb").json()["items"]
    assert listed
    assert all(item["source_credibility"] == "unknown" for item in listed)
    assert all(item["source_scope"] == "" for item in listed)
    tree = client.get("/api/kb/tree").json()
    assert {row["name"]: row["count"] for row in tree["credibilities"]} == {
        "high": 0, "medium": 0, "low": 0, "unknown": 3,
    }


def test_set_source_meta_roundtrip_and_event(client):
    response = _post_meta(client, A_SHARE, source_credibility="high", source_scope="仅用于 2026-01 A股复盘")
    assert response.status_code == 200
    body = response.json()
    assert body == {
        "ok": True,
        "path": A_SHARE,
        "source_credibility": "high",
        "source_scope": "仅用于 2026-01 A股复盘",
    }

    item = _item(client, A_SHARE)
    assert item["source_credibility"] == "high"
    assert item["source_scope"] == "仅用于 2026-01 A股复盘"

    events = kb_store.events_for(path=A_SHARE, limit=10)
    meta_events = [event for event in events if event["kind"] == "source_meta"]
    assert len(meta_events) == 1
    payload = meta_events[0]["payload"]
    assert payload["from"] == {"source_credibility": "unknown", "source_scope": ""}
    assert payload["to"] == {"source_credibility": "high", "source_scope": "仅用于 2026-01 A股复盘"}


def test_source_meta_validates_fields_and_path(client):
    invalid = _post_meta(client, A_SHARE, source_credibility="authoritative")
    assert invalid.status_code == 400
    assert "source_credibility" in invalid.json()["error"]

    missing_fields = client.post("/api/kb/source-meta", json={"path": A_SHARE})
    assert missing_fields.status_code == 400

    missing_path = _post_meta(client, "20260101/no-such.html", source_credibility="high")
    assert missing_path.status_code == 404

    cleared = _post_meta(client, A_SHARE, source_credibility="unknown", source_scope="")
    assert cleared.status_code == 200
    item = _item(client, A_SHARE)
    assert item["source_credibility"] == "unknown"
    assert item["source_scope"] == ""


def test_scope_is_trimmed_and_bounded(client):
    long_scope = "  适用：A 股主板；仅 2026 年 1 月前两周的复盘。  " + "x" * 300
    response = _post_meta(client, A_SHARE, source_scope=long_scope)
    assert response.status_code == 200
    saved = _item(client, A_SHARE)["source_scope"]
    assert len(saved) == 160
    assert saved.startswith("适用：A 股主板；仅 2026 年 1 月前两周的复盘。")


def test_filter_by_credibility_and_tree_counts(client):
    assert _post_meta(client, A_SHARE, source_credibility="high").status_code == 200
    assert _post_meta(client, XHS, source_credibility="low").status_code == 200

    high = client.get("/api/kb", params={"credibility": "high"}).json()
    assert high["total"] == 1
    assert [item["path"] for item in high["items"]] == [A_SHARE]

    tree = client.get("/api/kb/tree", params={"credibility": "high"}).json()
    assert tree["total"] == 1
    assert {row["name"]: row["count"] for row in tree["credibilities"]} == {
        "high": 1, "medium": 0, "low": 1, "unknown": 1,
    }

    # 未知值不当作过滤条件；无效值也不会让筛选变空。
    bogus = client.get("/api/kb", params={"credibility": "bogus"}).json()
    assert bogus["total"] == 3

    # 列表视图累计变化保留人工值。
    synced = client.get("/api/kb/tree", params={"refresh": "1"}).json()
    assert synced["total"] == 3
    assert _item(client, A_SHARE)["source_credibility"] == "high"


def test_search_filter_carries_credibility(client):
    assert _post_meta(client, A_SHARE, source_credibility="high").status_code == 200
    assert _post_meta(client, STOCK, source_credibility="low").status_code == 200

    unknown_hit = client.get("/api/kb/search", params={"q": "铝业", "credibility": "unknown"}).json()
    assert unknown_hit["total"] == 0

    high = client.get("/api/kb/search", params={"q": "铝业", "credibility": "high"}).json()
    assert high["total"] == 0

    low = client.get("/api/kb/search", params={"q": "铝业", "credibility": "low"}).json()
    assert low["total"] == 1
    assert low["items"][0]["path"] == STOCK

    assert kb_search.normalize_filters({"credibility": "high"}).get("credibility") == "high"
    assert "credibility" not in kb_search.normalize_filters({"credibility": ""})


def test_source_preview_exposes_credibility(client):
    assert _post_meta(
        client, A_SHARE, source_credibility="medium", source_scope="仅市场全景，不代表个股建议"
    ).status_code == 200
    preview = client.get("/api/kb/source", params={"path": A_SHARE}).json()
    source = preview["source"]
    assert source["credibility"] == "medium"
    assert source["scope"] == "仅市场全景，不代表个股建议"
