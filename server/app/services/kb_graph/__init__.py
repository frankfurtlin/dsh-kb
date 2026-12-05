"""知识图谱 + Wiki 页（确定性生成，不调模型）。

分两层：

| 模块 | 职责 |
|---|---|
| `build` | 写侧：把 reports 的 AI 实体聚合成页、写盘、按 hash 增量、删除回收 |
| `query` | 读侧：页详情、列表、邻居、相关报告、统计与自检 |

事实源始终是 `reports/` + 索引库；这里产出的一切都是可重建的展示层。
门面只做再导出，`from app.services import kb_graph` 的用法保持不变。
"""

from .build import (
    JUNK_NAMES,
    PAGES_DIRNAME,
    after_sync,
    build,
    normalize_name,
    slugify,
)
from .query import (
    graph_stats,
    lint,
    neighbors,
    page_detail,
    page_list,
    related_reports,
    slugs_for_paths,
    stats,
)

__all__ = [
    "JUNK_NAMES",
    "PAGES_DIRNAME",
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
