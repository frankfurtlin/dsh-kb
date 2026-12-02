"""回顾接口：往年今天 / 还没读 / 随便翻翻 三组，同一天结果稳定。"""

from __future__ import annotations


def test_review_returns_three_groups(client):
    # 夹具只有 3 篇，limit=1 才能让三组都拿到货；limit 大时后面的组允许被前面的组吃空。
    body = client.get("/api/kb/review", params={"today": "2027-01-01", "limit": 1}).json()
    assert body["ok"] is True
    keys = [group["key"] for group in body["groups"]]
    assert keys == ["on_this_day", "unread", "wander"]

    day_group = body["groups"][0]
    assert day_group["items"], "往年今天应该有 2026-01-01 那篇"
    assert all(item["date"][5:] == "01-01" and item["date"] < "2027-01-01" for item in day_group["items"])
    assert day_group["items"][0]["reason"] == "on_this_day"
    assert "年前" in day_group["items"][0]["reason_note"]

    wander = body["groups"][2]
    assert wander["items"] and all(item["reason"] == "wander" for item in wander["items"])


def test_review_does_not_repeat_reports(client):
    body = client.get("/api/kb/review", params={"today": "2027-01-01", "limit": 3}).json()
    paths = [item["path"] for group in body["groups"] for item in group["items"]]
    assert len(paths) == len(set(paths)), "同一篇不该在两组里重复出现"


def test_review_is_stable_within_a_day(client):
    first = client.get("/api/kb/review", params={"today": "2027-01-01"}).json()
    second = client.get("/api/kb/review", params={"today": "2027-01-01"}).json()
    first_paths = [item["path"] for group in first["groups"] for item in group["items"]]
    second_paths = [item["path"] for group in second["groups"] for item in group["items"]]
    assert first_paths == second_paths
