"""块级索引：原文 HTML → 块流（小节 / 段落 / 列表 / 表格行）。

这层是「检索结果连回原文」的地基：块必须带文档内稳定的序号（ord），前端才能拿它
当锚点跳转与高亮。测试盯三件事：结构没丢（小节路径、表格行）、短数值块不丢、
存进索引库之后能按 path 原样取回。
"""

from __future__ import annotations

from app.services import kb_block

_HTML = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
<title>测试报告</title><script>var x = 1;</script></head>
<body>
<h1>测试报告</h1>
<div class="kpi">数据时间：2026-01-01 收盘</div>
<div class="kpi">2.43%</div>
<h3>一、市场概况</h3>
<p>上证指数上涨 0.86% 报 3612.44 点，深证成指上涨 1.02%。</p>
<div class="num">1.58%</div>
<table>
  <thead><tr><th>指数</th><th>收盘</th></tr></thead>
  <tbody>
    <tr><td>上证指数</td><td>3612.44</td></tr>
    <tr><td>深证成指</td><td>11020.31</td></tr>
  </tbody>
</table>
<h3>二、板块</h3>
<ul><li>半导体领涨，涨停 86 家。</li></ul>
</body></html>"""


def test_parse_keeps_structure():
    result = kb_block.parse_html(_HTML)
    blocks = result["blocks"]
    kinds = [block["kind"] for block in blocks]

    assert "h1" in kinds and "h3" in kinds
    assert "tr" in kinds and "li" in kinds and "p" in kinds

    paragraphs = [block for block in blocks if block["kind"] == "p"]
    assert any("上证指数上涨" in block["text"] for block in paragraphs)

    # 表格行保留单元格分隔，正文里的数值不被吞掉
    rows = [block["text"] for block in blocks if block["kind"] == "tr"]
    assert "上证指数 | 3612.44" in rows

    # 小节标题会带进后续块的 heading 路径
    assert any(block["heading"].endswith("一、市场概况") for block in blocks if block["kind"] == "tr")


def test_short_numeric_block_kept():
    blocks = kb_block.parse_html(_HTML)["blocks"]
    texts = [block["text"] for block in blocks]
    assert "2.43%" in texts  # 短数值块单独检索没意义，但阅读器要靠它对齐原文
    assert "1.58%" in texts


def test_script_and_style_dropped():
    blocks = kb_block.parse_html(_HTML)["blocks"]
    assert all("var x = 1" not in block["text"] for block in blocks)


def test_ord_is_contiguous_and_stable():
    blocks = kb_block.parse_html(_HTML)["blocks"]
    assert [block["ord"] for block in blocks] == list(range(len(blocks)))


def test_rebuild_and_read_back(client):
    """真库往返：重建后能按 path 取回同样的块。"""
    client.get("/api/kb?refresh=1")
    items = client.get("/api/kb", params={"limit": 10}).json()["items"]
    assert items, "夹具里应该已经有报告"

    path = items[0]["path"]
    built = kb_block.rebuild(path)
    assert built["ok"], built
    assert built["blocks"] > 0
    assert built["coverage"] > 0.5  # 正常 HTML 的块文本应当覆盖大半正文

    blocks = kb_block.blocks_for(path)
    assert len(blocks) == built["blocks"]
    assert blocks[0]["ord"] == 0
    assert kb_block.needs_rebuild(path) is False


def test_stats_reports_progress(client):
    client.get("/api/kb?refresh=1")
    items = client.get("/api/kb", params={"limit": 10}).json()["items"]
    for item in items:
        kb_block.rebuild(item["path"])
    stats = kb_block.stats()
    assert stats["docs"] >= 1
    assert stats["blocks"] >= stats["docs"]
