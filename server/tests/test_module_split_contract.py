"""拆分后的包契约：门面上必须一直能取到这些名字。

2026-12-05 把两个超大文件拆成包：
- `kb_extract.py`（1067 行）→ `kb_extract/{common,sniff,documents,media}` + 门面
- `kb_graph.py`（913 行）→ `kb_graph/{build,query}` + 门面

调用方（ingest / 路由 / CLI / 启动流程）都用 `kb_extract.xxx`、`kb_graph.xxx`，
任何一次重组丢了名字，这条先红。
"""

from __future__ import annotations

from app.services import kb_extract, kb_graph

EXTRACT_PUBLIC = ["EXTRACT_VERSION", "detect_mime", "extract"]
GRAPH_PUBLIC = [
    "after_sync",
    "build",
    "graph_stats",
    "lint",
    "neighbors",
    "normalize_name",
    "page_detail",
    "page_list",
    "related_reports",
    "slugify",
    "slugs_for_paths",
    "stats",
]


def test_extract_facade():
    missing = [name for name in EXTRACT_PUBLIC if not hasattr(kb_extract, name)]
    assert missing == [], f"kb_extract 丢了 {missing}"
    assert kb_extract.__all__ == EXTRACT_PUBLIC


def test_graph_facade():
    missing = [name for name in GRAPH_PUBLIC if not hasattr(kb_graph, name)]
    assert missing == [], f"kb_graph 丢了 {missing}"
    assert set(GRAPH_PUBLIC) <= set(kb_graph.__all__)


def test_extract_returns_stable_shape():
    """拆包不许改变单入口的返回形状：键恒定。"""
    result = kb_extract.extract(b"hello", "text/plain", "a.txt")
    assert set(result) == {
        "text", "title", "kind", "transcript", "duration",
        "thumbnail", "thumbnail_mime", "notes",
    }
    assert result["kind"] == "text"
    assert "hello" in result["text"]
