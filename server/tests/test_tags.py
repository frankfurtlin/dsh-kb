"""标签合并：建议分组、落库合并、幂等与别名撤销。"""

from __future__ import annotations

from app.services import kb_store, kb_tags

A_SHARE = "20260101/a-share-report.html"
XHS = "20260115/xhs-note.html"
STOCK = "20251231/stock-601800.html"


def _seed(tags_by_path: dict[str, list[str]]) -> None:
    """用 set_ai 造人可控的标签集合（否则测试库里没有标签）。"""
    for path, tags in tags_by_path.items():
        kb_store.set_ai(path, {"summary_ai": f"{path} 的摘要", "tags": tags})


def _overview() -> dict[str, int]:
    return {row["name"]: row["reports"] for row in kb_store.tags_overview(limit=500)}


def _canonical_report_count(name: str) -> int:
    conn = kb_store._connect()
    try:
        return conn.execute(
            "SELECT COUNT(*) AS n FROM report_tags rt JOIN tags t ON t.id = rt.tag_id"
            " WHERE t.name = ?",
            (name,),
        ).fetchone()["n"]
    finally:
        conn.close()


def test_suggest_merges_groups_near_duplicates(client):
    _seed(
        {
            A_SHARE: ["A股收盘", "半导体", "A股市场", "小红书爆款"],
            XHS: ["A股收盘", "AI写作", "半导体", "跨市场", "小红书爆款"],
            STOCK: ["收盘", "A股", "半导体", "小红书爆款笔记", "跨市场研究"],
        }
    )

    groups = kb_tags.suggest_merges()

    first = groups[0]
    assert first["canonical"] == "A股收盘"
    assert {item["name"] for item in first["aliases"]} == {"收盘", "A股"}
    assert first["reason"] == "包含关系"
    assert first["score"] == 0.9

    # 单例「跨市场 / 跨市场研究」不许互相凑对；「AI写作」没有近似项。
    grouped_names = [
        {group["canonical"], *(item["name"] for item in group["aliases"])}
        for group in groups
    ]
    assert not any({"跨市场", "跨市场研究"} <= names for names in grouped_names)
    assert all("AI写作" not in names for names in grouped_names)
    assert all(
        "半导体" not in {item["name"] for item in group["aliases"]} for group in groups
    )

    # 组按组内总篇数降序；limit 生效。
    assert kb_tags.suggest_merges(limit=1) == groups[:1]
    assert kb_tags.suggest_merges(limit=0) == []


def test_apply_merge_moves_reports_and_records_alias(client):
    _seed(
        {
            A_SHARE: ["A股收盘", "收盘"],
            XHS: ["收盘", "AI写作"],
            STOCK: ["A股收盘"],
        }
    )

    result = kb_tags.apply_merge("A股收盘", ["收盘"])

    assert result["ok"] is True
    assert result["merged"] == 1
    # A_SHARE 本来就同时带两名，靠主键 ignore 掉；只有 XHS 那行真正改挂。
    assert result["moved"] == 1
    assert result["skipped"] == []

    overview = _overview()
    assert "收盘" not in overview
    assert overview["A股收盘"] == 3
    assert _canonical_report_count("A股收盘") == 3

    aliases = kb_tags.list_aliases()
    assert [(item["alias"], item["canonical"]) for item in aliases] == [("收盘", "A股收盘")]
    assert aliases[0]["created_at"]

    conn = kb_store._connect()
    try:
        alias_row = conn.execute(
            "SELECT canonical_id FROM tag_aliases WHERE alias = '收盘'"
        ).fetchone()
        canonical_id = conn.execute(
            "SELECT id FROM tags WHERE name = 'A股收盘'"
        ).fetchone()["id"]
    finally:
        conn.close()
    assert alias_row is not None
    assert alias_row["canonical_id"] == canonical_id


def test_apply_merge_is_idempotent(client):
    _seed({A_SHARE: ["A股收盘", "收盘"], XHS: ["收盘"], STOCK: ["A股收盘"]})

    assert kb_tags.apply_merge("A股收盘", ["收盘"])["merged"] == 1

    again = kb_tags.apply_merge("A股收盘", ["收盘"])

    assert again["ok"] is True
    assert again["merged"] == 0
    assert again["moved"] == 0
    assert any(item["alias"] == "收盘" for item in again["skipped"])
    assert _overview()["A股收盘"] == 3
    assert _canonical_report_count("A股收盘") == 3
    assert len(kb_tags.list_aliases()) == 1


def test_apply_merge_reports_bad_input(client):
    _seed({A_SHARE: ["A股收盘"], XHS: ["收盘"], STOCK: ["A股收盘"]})

    empty = kb_tags.apply_merge("", ["收盘"])
    assert empty["ok"] is False
    assert empty["error"]
    assert empty["merged"] == 0

    same = kb_tags.apply_merge("A股收盘", ["A股收盘"])
    assert same["ok"] is True and same["merged"] == 0
    assert any("相同" in item["reason"] for item in same["skipped"])

    missing = kb_tags.apply_merge("A股收盘", ["根本没有的标签"])
    assert missing["ok"] is True and missing["merged"] == 0
    assert [item["alias"] for item in missing["skipped"]] == ["根本没有的标签"]
    assert "不存在" in missing["skipped"][0]["reason"]


def test_apply_merge_repoints_child_aliases(client):
    _seed({A_SHARE: ["A股收盘"], XHS: ["收盘"], STOCK: ["收盘价"]})
    assert kb_tags.apply_merge("收盘", ["收盘价"])["ok"] is True
    assert _overview()["收盘"] == 2

    # 「收盘」自己也是规范标签：把它并入 A股收盘 时，它的子别名要一起改挂，
    # 否则 tag_aliases 里会留下指向已删除 tags 行的 canonical_id。
    result = kb_tags.apply_merge("A股收盘", ["收盘"])
    assert result["ok"] is True and result["merged"] == 1

    mapping = {item["alias"]: item["canonical"] for item in kb_tags.list_aliases()}
    assert mapping == {"收盘": "A股收盘", "收盘价": "A股收盘"}
    assert _canonical_report_count("A股收盘") == 3
    assert "收盘" not in _overview() and "收盘价" not in _overview()


def test_apply_merge_refuses_alias_as_canonical(client):
    _seed({A_SHARE: ["A股收盘"], XHS: ["收盘"], STOCK: ["A股收盘"]})
    assert kb_tags.apply_merge("A股收盘", ["收盘"])["ok"] is True

    # 一个标签不能既是别名又是规范名，否则 tag_aliases 自相矛盾。
    folded = kb_tags.apply_merge("收盘", ["A股收盘"])
    assert folded["ok"] is False
    assert "别名" in folded["error"]
    assert _overview()["A股收盘"] == 3


def test_remove_alias(client):
    _seed({A_SHARE: ["A股收盘"], XHS: ["收盘"], STOCK: ["A股收盘"]})
    kb_tags.apply_merge("A股收盘", ["收盘"])
    assert len(kb_tags.list_aliases()) == 1

    assert kb_tags.remove_alias("收盘") is True
    assert kb_tags.list_aliases() == []
    assert kb_tags.remove_alias("收盘") is False

    # 撤销只删映射，报告关系仍挂在规范标签上。
    assert _canonical_report_count("A股收盘") == 3


def test_suggest_skips_registered_alias(client):
    _seed({A_SHARE: ["A股收盘"], XHS: ["收盘"], STOCK: ["A股收盘"]})
    kb_tags.apply_merge("A股收盘", ["收盘"])

    # 重新抽取会按自由标签把别名写回 tags 表；它已在 tag_aliases 里，不该再被建议。
    kb_store.set_ai(XHS, {"summary_ai": "重抽", "tags": ["收盘"]})
    assert "收盘" in _overview()

    mentioned = set()
    for group in kb_tags.suggest_merges():
        mentioned.add(group["canonical"])
        mentioned.update(item["name"] for item in group["aliases"])
    assert "收盘" not in mentioned

    # 写回来的别名仍可重新合并，报告关系不会丢。
    recovered = kb_tags.apply_merge("A股收盘", ["收盘"])
    assert recovered["ok"] is True and recovered["merged"] == 1
    assert _overview()["A股收盘"] == 3
