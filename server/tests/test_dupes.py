"""近重复扫描：配对、不误配、单对解释、排序与计数。

夹具里的 3 篇合成报告之外，用 `kb_store.create_document` 造「同一篇内容、两种收录」
的文档：正文主体相同、尾注不同，所以 body 不同 → content_hash 不同，正是 hash 抓不到
而正文相似度能抓到的那类。
"""

from __future__ import annotations

from app.services import kb_dupes, kb_store

# 同一篇文章的两个收录版本共用的正文主体（转录版 / 剪藏版）。
_TPU_BODY = (
    "在大多数人的认知里，今天的人工智能行业有一个雷打不动的事实：不管是谁家的大模型，"
    "底层跑的都是英伟达的显卡。这个判断在九成的情况下都没错，但谷歌是个例外。"
    "它用自研的 TPU 训练出了 Gemini 系列模型，并且把训练和推理的成本压到了竞争对手"
    "难以复制的水平。这篇文章从芯片架构、互联方式、编译器栈三个层面拆解了谷歌的全栈"
    "策略：TPU 的脉动阵列适合矩阵乘法，代价是通用性不足；光交换网络让上万块芯片可以"
    "像一台机器一样协同；XLA 编译器把模型图直接降到硬件指令，绕开了 CUDA 生态的护城河。"
    "作者认为，谷歌真正的优势不是单块芯片的算力，而是把模型、编译器、网络和机房冷却"
    "一起优化的能力，这种能力很难被单独一块 GPU 复制。当然，这条路也有代价：生态封闭、"
    "迁移成本高，除了谷歌自己，很少有团队愿意把全部身家押在一套不开放的硬件上。"
)

# 只共享一半正文的一对（用于验证排序：分数要低于上面的近似全文重合）。
_TEAM_BODY = (
    "远程团队最容易低效的地方不是沟通太少，而是沟通没有节奏。我们试过每天站会、"
    "每周复盘、每月一对一，最后保留下来的是三项：每天用文字同步三件事——昨天做了什么、"
    "今天要做什么、卡在哪里；每周五花半小时把本周的决定写进决策日志，写清楚当时的假设"
    "和备选方案；每月一次不设议程的闲聊，只聊最近在学什么。这三项的成本很低，"
    "但把信息不对称和重复讨论压到了可以接受的水平。"
    "还有一个容易被忽略的细节：异步沟通不等于不沟通。把问题写清楚、把上下文补齐、"
    "把需要对方做什么写在第一句，这些习惯比换工具重要得多。我们后来把「先写文档再开会」"
    "当成默认规则，会议只用来做决定，不用来同步信息。"
    "复盘的时候我们只问三个问题：哪些决定事后看是错的、当时的假设错在哪、下次怎么"
    "更早发现。不追责，但要留下记录，否则同一个坑会踩第二次。"
)

# 与上面两篇完全无关的正文（同分类、同日期，确认不是靠分桶躲过去的）。
_CAKE_BODY = (
    "戚风蛋糕失败的原因通常只有几个：蛋白打发不到位、翻拌消泡、烤箱温度不准、"
    "出炉没有立刻倒扣。蛋白要打到硬性发泡，提起打蛋头有短小的尖角；翻拌用切拌加翻拌的"
    "手法，从底部抄起，动作要快但不能画圈；家用烤箱的实际温度往往比刻度低十到二十度，"
    "最好放一个温度计；出炉后立刻摔一下模具再倒扣，让内部蒸汽散掉，否则一定会回缩。"
    "配方只是起点，真正决定成败的是这几个动作有没有做到位。"
)


def _create(title: str, body: str, *, date: str = "2026-11-17", category: str = "话题精读") -> dict:
    return kb_store.create_document(
        title=title,
        body=body,
        published_at=date,
        category=category,
        source="clip",
    )


def _pair_for(pairs, path_a: str, path_b: str):
    wanted = {path_a, path_b}
    for item in pairs:
        if {item["a"]["path"], item["b"]["path"]} == wanted:
            return item
    return None


def test_find_duplicates_pairs_same_content_with_different_hash(client):
    doc_a = _create(
        "全球唯一：谷歌凭什么不买英伟达也能训练一流大模型 Gemini（转录 + 点评）",
        _TPU_BODY + "\n\n点评：全文转录自公众号「小风科技派」，文末标注了原文发布时间。",
        date="2026-11-17",
    )
    doc_b = _create(
        "全球唯一：谷歌凭什么不买英伟达也能训练一流大模型 Gemini",
        _TPU_BODY + "\n\n剪藏备注：收录时去掉了配图与广告，正文未删节。",
        date="2026-11-19",
    )
    hash_a = kb_store.get_row(doc_a["path"])["content_hash"]
    hash_b = kb_store.get_row(doc_b["path"])["content_hash"]
    assert hash_a and hash_b and hash_a != hash_b  # 正文有差异 → hash 抓不到，只能靠相似度

    pairs = kb_dupes.find_duplicates()
    matched = _pair_for(pairs, doc_a["path"], doc_b["path"])
    assert matched is not None, [(p["a"]["path"], p["b"]["path"], p["score"]) for p in pairs]
    assert matched["score"] >= 0.8
    assert matched["basis"] == "body"  # 两篇正文都够长，走正文 n-gram，不是标题兜底
    assert matched["reason"]
    # 分数必须能由返回的两个分量解释（前端展示「为什么判为重复」）。
    assert abs(matched["score"] - max(matched["jaccard"], matched["containment"])) < 1e-3
    # 扫描计数随 list 一起带出来。
    assert pairs.scanned >= 2
    assert pairs.pairs_checked >= 1


def test_unrelated_document_is_not_paired(client):
    doc_a = _create("谷歌 TPU 全栈解析（转录版）", _TPU_BODY + "\n\n点评：值得一读。")
    _create("谷歌 TPU 全栈解析（剪藏版）", _TPU_BODY + "\n\n剪藏备注：原文无配图。")
    other = _create("戚风蛋糕笔记：四个动作决定成败", _CAKE_BODY, date="2026-11-18")

    pairs = kb_dupes.find_duplicates()
    assert _pair_for(pairs, doc_a["path"], other["path"]) is None
    involved = {p["a"]["path"] for p in pairs} | {p["b"]["path"] for p in pairs}
    assert other["path"] not in involved


def test_compare_missing_path_returns_error_instead_of_raising(client):
    doc = _create("谷歌 TPU 全栈解析（转录版）", _TPU_BODY)
    result = kb_dupes.compare("20260101/does-not-exist.html", doc["path"])

    assert result["ok"] is False
    assert result["missing"] == ["20260101/does-not-exist.html"]
    assert "不存在" in result["error"]
    assert result["score"] == 0.0
    assert result["a"] is None and result["b"] is None


def test_compare_explains_both_sides(client):
    doc_a = _create("谷歌 TPU 全栈解析（转录版）", _TPU_BODY + "\n\n点评：值得一读。")
    doc_b = _create("谷歌 TPU 全栈解析（剪藏版）", _TPU_BODY + "\n\n剪藏备注：原文无配图。")
    other = _create("戚风蛋糕笔记：四个动作决定成败", _CAKE_BODY, date="2026-11-18")

    matched = kb_dupes.compare(doc_a["path"], doc_b["path"])
    assert matched["ok"] is True
    assert matched["score"] >= 0.8
    assert matched["basis"] == "body"
    assert {matched["a"]["path"], matched["b"]["path"]} == {doc_a["path"], doc_b["path"]}
    assert matched["a"]["title"] and matched["b"]["title"]
    assert matched["a"]["date"] and matched["b"]["date"]

    low = kb_dupes.compare(doc_a["path"], other["path"])
    assert low["ok"] is True
    assert low["score"] < 0.5


def test_results_are_sorted_by_score_desc(client):
    doc_a = _create(
        "谷歌 TPU 全栈解析（转录版）", _TPU_BODY + "\n\n点评：值得一读。", date="2026-11-17"
    )
    doc_b = _create(
        "谷歌 TPU 全栈解析（剪藏版）", _TPU_BODY + "\n\n剪藏备注：原文无配图。", date="2026-11-19"
    )
    doc_c = _create(
        "远程团队的沟通节奏（上）",
        _TEAM_BODY
        + "\n\n上篇补充：这一篇只讲节奏，具体做法包括每天三条文字同步、每周五的决策日志、"
        "每月一次不设议程的闲聊，以及复盘时只问三个问题。下一篇再讲工具选型，这里不展开。",
        date="2026-11-20",
    )
    doc_d = _create(
        "远程团队的沟通节奏（下）",
        _TEAM_BODY
        + "\n\n下篇补充：这一篇只讲工具，比较的是协作文档、任务看板和即时通讯三类工具的分工，"
        "以及迁移成本怎么估算。节奏部分见上篇，这里不重复，也不评价哪个工具更好用。",
        date="2026-11-21",
    )

    pairs = kb_dupes.find_duplicates(threshold=0.5)
    scores = [pair["score"] for pair in pairs]
    assert len(scores) >= 2, scores
    assert scores == sorted(scores, reverse=True)
    assert scores[0] > scores[-1]

    # 第二对不同到「几乎全文重合」，但也必须走正文相似度（不是短正文的标题兜底）。
    partial = _pair_for(pairs, doc_c["path"], doc_d["path"])
    assert partial is not None, scores
    assert partial["basis"] == "body"
    assert 0.5 <= partial["score"] < _pair_for(pairs, doc_a["path"], doc_b["path"])["score"]

    limited = kb_dupes.find_duplicates(threshold=0.5, limit=1)
    assert len(limited) == 1
    assert limited[0]["score"] == scores[0]


def test_stats_reports_scan_overview(client):
    _create("谷歌 TPU 全栈解析（转录版）", _TPU_BODY + "\n\n点评：值得一读。")
    _create("谷歌 TPU 全栈解析（剪藏版）", _TPU_BODY + "\n\n剪藏备注：原文无配图。")

    overview = kb_dupes.stats()
    assert overview["reports"] >= 2
    assert overview["pairs_checked"] >= 1
    assert overview["duplicates"] >= 1
    assert overview["reports_involved"] >= 2
    assert overview["threshold"] == 0.8
    assert overview["elapsed_ms"] >= 0
