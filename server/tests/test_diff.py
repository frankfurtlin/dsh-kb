"""两期报告差异对比：段落切分、改写配对、数值概览与同系列邻居。

夹具里的 3 篇合成报告之外，用 `kb_store.create_document` 造一对「同系列、日期相邻、
正文六成重合」的文档：B 是 A 的修改版——3 段原样保留、3 段改写、2 段新增、2 段删除，
还有一行过短的「备注」专门用来验证噪声过滤。新增/删除/改写的条数与顺序都能对着正文
数出来，不用猜。
"""

from __future__ import annotations

from app.services import kb_diff, kb_store

_SERIES = "A股市场全景分析报告"

# 上一期（A）：8 个正常段落。
_BODY_A = """
2026年1月1日A股收盘，上证指数上涨0.86%报3612.44点，深证成指上涨1.02%，创业板指上涨1.31%，两市成交额1.42万亿元。
北向资金全天净流入38.6亿元，其中沪股通净流入21.2亿元，深股通净流入17.4亿元，连续三个交易日保持净买入。
板块层面半导体、通信设备领涨，银行、煤炭走弱；涨停86家、跌停11家，市场情绪中性偏暖。
两融余额报1.86万亿元，较前一交易日增加42亿元，杠杆资金活跃度小幅回升，但仍低于去年四季度的高点。
从估值看，沪深300市盈率12.4倍，处于近十年42%分位；创业板指市盈率31.8倍，处于近十年18%分位。
宏观数据方面，12月制造业PMI回升至50.3，重回扩张区间，新订单指数51.1，生产指数51.6。
风险提示：外部流动性收紧、行业政策变化与业绩预告不及预期可能带来波动。
策略上建议关注高股息与景气度上行的科技制造两条主线，控制仓位在六成左右。
"""

# 这一期（B）：保留 1/3/6 段，改写 2/4/5 段，新增两段，删掉风险提示与策略两段。
_BODY_B = """
2026年1月1日A股收盘，上证指数上涨0.86%报3612.44点，深证成指上涨1.02%，创业板指上涨1.31%，两市成交额1.42万亿元。
北向资金全天净流入52.8亿元，其中沪股通净流入30.1亿元，深股通净流入22.7亿元，连续四个交易日保持净买入。
板块层面半导体、通信设备领涨，银行、煤炭走弱；涨停86家、跌停11家，市场情绪中性偏暖。
两融余额报1.88万亿元，较前一交易日增加58亿元，杠杆资金活跃度继续回升，已接近去年四季度的高点。
从估值看，沪深300市盈率12.6倍，处于近十年45%分位；创业板指市盈率32.4倍，处于近十年20%分位。
宏观数据方面，12月制造业PMI回升至50.3，重回扩张区间，新订单指数51.1，生产指数51.6。
新增关注：工信部发布算力基础设施新政，明确2027年智能算力规模目标，通信设备与光模块方向受益。
资金面观察：本周将有4200亿元逆回购到期，叠加税期，短端利率可能上行，需留意流动性边际变化。
备注：短
"""


def _create(title: str, body: str, day: str) -> dict:
    """造一篇同系列报告（正文走 DB 型文档，没有块索引 → 比对时走正文切段）。"""
    return kb_store.create_document(
        title=title,
        body=body,
        summary=title,
        published_at=day,
        category="市场全景",
        series=_SERIES,
    )


def test_diff_counts_and_shape(client):
    a = _create("A股市场全景分析报告 2026-01-01", _BODY_A, "2026-01-01")
    b = _create("A股市场全景分析报告 2026-01-02", _BODY_B, "2026-01-02")

    result = kb_diff.diff_reports(a["path"], b["path"])

    assert result["ok"] is True
    assert result["a"] == {
        "path": a["path"],
        "title": "A股市场全景分析报告 2026-01-01",
        "date": "2026-01-01",
        "series": _SERIES,
    }
    assert result["b"]["date"] == "2026-01-02"

    stats = result["stats"]
    assert stats["added"] == 2  # 工信部新政 + 逆回购到期
    assert stats["removed"] == 2  # 风险提示 + 策略建议
    assert stats["changed"] == 3  # 北向资金 / 两融余额 / 估值
    assert 0.2 < stats["similarity"] < 0.95
    # 合成文档没有块索引（没有原文 blob），只能按正文切段。
    assert stats["basis"] == "body"


def test_diff_items_are_ordered_filtered_and_bounded(client):
    a = _create("A股市场全景分析报告 2026-01-01", _BODY_A, "2026-01-01")
    b = _create("A股市场全景分析报告 2026-01-02", _BODY_B, "2026-01-02")

    result = kb_diff.diff_reports(a["path"], b["path"])
    added = [item["text"] for item in result["added"]]
    removed = [item["text"] for item in result["removed"]]

    # added / removed 按"在正文里出现的顺序"，不是按长度或分数。
    assert added[0].startswith("新增关注")
    assert added[1].startswith("资金面观察")
    assert removed[0].startswith("风险提示")
    assert removed[1].startswith("策略上建议")

    # 过短的段落（"备注：短"）不该混进差异列表。
    assert all("备注" not in text for text in added + removed)
    # 单条不超 200 字；本次正文本来就短，所以不截断。
    assert all(len(text) <= 200 for text in added + removed)


def test_diff_changed_pairs_are_rewrites_of_the_same_paragraph(client):
    a = _create("A股市场全景分析报告 2026-01-01", _BODY_A, "2026-01-01")
    b = _create("A股市场全景分析报告 2026-01-02", _BODY_B, "2026-01-02")

    changed = kb_diff.diff_reports(a["path"], b["path"])["changed"]

    scores = [item["score"] for item in changed]
    assert scores == sorted(scores, reverse=True)  # 按分数降序
    assert all(0.6 <= score < 1.0 for score in scores)  # 门槛 0.6，完全相同的不算改写

    # 配对必须配到"同一段被改写"，不能乱点鸳鸯：找北向资金那一段。
    northbound = next(item for item in changed if "38.6亿元" in item["before"]["text"])
    assert "52.8亿元" in northbound["after"]["text"]
    assert northbound["before"]["text"].startswith("北向资金")
    assert northbound["after"]["text"].startswith("北向资金")
    # 三段改写一一配对，没有一段被重复使用。
    befores = [item["before"]["text"] for item in changed]
    afters = [item["after"]["text"] for item in changed]
    assert len(set(befores)) == len(befores) == 3
    assert len(set(afters)) == len(afters) == 3


def test_diff_numbers_overview_is_compact(client):
    a = _create("A股市场全景分析报告 2026-01-01", _BODY_A, "2026-01-01")
    b = _create("A股市场全景分析报告 2026-01-02", _BODY_B, "2026-01-02")

    numbers = kb_diff.diff_reports(a["path"], b["path"])["numbers"]

    assert "3612.44" in numbers["a"]
    assert "0.86%" in numbers["a"]  # 百分号跟着数值，不拆成两个 token
    assert "52.8" in numbers["b"]
    assert numbers["diff"] >= 1  # 北向资金、两融、估值这几处数字都变了
    assert len(numbers["a"]) <= 10 and len(numbers["b"]) <= 10  # 概览不是长列表


def test_identical_report_has_no_differences(client):
    a = _create("A股市场全景分析报告 2026-01-01", _BODY_A, "2026-01-01")

    result = kb_diff.diff_reports(a["path"], a["path"])

    assert result["ok"] is True
    assert result["stats"]["added"] == 0
    assert result["stats"]["removed"] == 0
    assert result["stats"]["changed"] == 0
    assert result["stats"]["similarity"] == 1.0
    assert result["added"] == [] and result["removed"] == [] and result["changed"] == []


def test_diff_missing_path_returns_error_instead_of_raising(client):
    a = _create("A股市场全景分析报告 2026-01-01", _BODY_A, "2026-01-01")

    result = kb_diff.diff_reports("20260101/does-not-exist.html", a["path"])

    assert result["ok"] is False
    assert "不存在" in result["error"]
    assert result["missing"] == ["20260101/does-not-exist.html"]
    # 失败时不给半成品差异，调用方不必判断 ok 之外的东西。
    assert set(result) == {"ok", "error", "missing"}

    empty = kb_diff.diff_reports("", a["path"])
    assert empty["ok"] is False and empty["error"]


def test_neighbors_follow_series(client):
    older = _create("A股市场全景分析报告 2026-01-01", _BODY_A, "2026-01-01")
    newer = _create("A股市场全景分析报告 2026-01-02", _BODY_B, "2026-01-02")

    assert older["series"] == newer["series"] == _SERIES
    got = kb_diff.neighbors(older["path"])

    assert [item["path"] for item in got] == [newer["path"]]  # 同系列另一篇，且只有它
    assert set(got[0]) == {"path", "title", "date"}
    assert got[0]["date"] == "2026-01-02"
    # 反过来也找得到（前一期的方向）。
    assert kb_diff.neighbors(newer["path"], limit=1)[0]["path"] == older["path"]


def test_neighbors_fall_back_to_category_when_series_empty(client):
    first = kb_store.create_document(
        title="读书笔记：系统之美（上）",
        body="存量与流量是理解系统行为的起点。水库的存量决定出流，出流的阀门决定下游的节奏。" * 2,
        published_at="2026-02-01",
        category="其他",
    )
    second = kb_store.create_document(
        title="读书笔记：系统之美（下）",
        body="增强回路与调节回路的组合方式，决定了系统是自我强化还是自我收敛。" * 2,
        published_at="2026-02-05",
        category="其他",
    )
    assert first["series"] == "" and second["series"] == ""

    got = kb_diff.neighbors(first["path"])

    assert [item["path"] for item in got] == [second["path"]]


def test_neighbors_missing_path_is_empty(client):
    assert kb_diff.neighbors("20260101/does-not-exist.html") == []
    assert kb_diff.neighbors("") == []


def _fake_blocks(texts):
    """把段落列表伪装成 kb_block.blocks_for() 的返回（块索引只读 seam）。"""
    return [{"ord": index, "kind": "p", "heading": "", "text": text} for index, text in enumerate(texts)]


def test_diff_uses_block_index_when_both_sides_have_it(client, monkeypatch):
    a = _create("A股市场全景分析报告 2026-01-01", _BODY_A, "2026-01-01")
    b = _create("A股市场全景分析报告 2026-01-02", _BODY_B, "2026-01-02")
    blocks = {
        a["path"]: _fake_blocks(kb_diff._split_text(_BODY_A)),
        b["path"]: _fake_blocks(kb_diff._split_text(_BODY_B)),
    }
    monkeypatch.setattr(kb_diff.kb_block, "blocks_for", lambda path: blocks.get(path, []))

    result = kb_diff.diff_reports(a["path"], b["path"])

    # 两边都有块索引 → 按块比对，结论与正文切段一致（块就是段落时不该有额外噪声）。
    assert result["stats"]["basis"] == "block"
    assert (result["stats"]["added"], result["stats"]["removed"], result["stats"]["changed"]) == (2, 2, 3)


def test_diff_falls_back_to_body_when_one_side_lacks_block_index(client, monkeypatch):
    a = _create("A股市场全景分析报告 2026-01-01", _BODY_A, "2026-01-01")
    b = _create("A股市场全景分析报告 2026-01-02", _BODY_B, "2026-01-02")
    blocks_a = _fake_blocks(kb_diff._split_text(_BODY_A))
    monkeypatch.setattr(
        kb_diff.kb_block, "blocks_for", lambda path: blocks_a if path == a["path"] else []
    )

    result = kb_diff.diff_reports(a["path"], b["path"])

    # 只有一边有块：粒度不一致会错配，统一退回正文切段。
    assert result["stats"]["basis"] == "body"
    assert result["stats"]["added"] == 2 and result["stats"]["changed"] == 3


def test_diff_falls_back_to_body_when_block_index_is_stale(client, monkeypatch):
    a = _create("A股市场全景分析报告 2026-01-01", _BODY_A, "2026-01-01")
    b = _create("A股市场全景分析报告 2026-01-02", _BODY_B, "2026-01-02")
    stale = {"ord": 0, "kind": "p", "heading": "", "text": "旧版正文只剩这一块，远少于现在的正文长度。"}
    blocks_a = _fake_blocks(kb_diff._split_text(_BODY_A))
    monkeypatch.setattr(
        kb_diff.kb_block,
        "blocks_for",
        lambda path: [stale] if path == b["path"] else blocks_a,
    )

    result = kb_diff.diff_reports(a["path"], b["path"])

    # B 的块索引明显落后于正文（块文本远少于正文）→ 不能拿它比，退回正文切段。
    assert result["stats"]["basis"] == "body"


def test_diff_with_empty_body_report(client):
    a = _create("A股市场全景分析报告 2026-01-01", _BODY_A, "2026-01-01")
    blank = kb_store.create_document(
        title="A股市场全景分析报告（正文抽取为空）",
        body="",
        published_at="2026-01-02",
        category="市场全景",
        series=_SERIES,
    )

    result = kb_diff.diff_reports(a["path"], blank["path"])

    # 报告存在但正文为空：不是错误，但要给真实结论，不能除零崩掉。
    assert result["ok"] is True
    assert result["stats"]["added"] == 0  # B 侧没有任何段落
    assert result["stats"]["removed"] > 0  # A 的段落相对 B 全算"删掉"
    assert result["stats"]["similarity"] == 0.0
    assert result["numbers"]["b"] == []
