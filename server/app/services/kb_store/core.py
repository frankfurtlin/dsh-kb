"""索引库的常量与门面。

库的形状（建表 SQL、列清单）在 `schema.py`，迁移与回填在 `migrate.py`；
这里只留跨模块共享的上限与版本号，并把两者再导出，保持
`from .core import _SCHEMA` 这类旧写法可用。
"""

from __future__ import annotations

from .schema import *  # noqa: F401,F403
from .schema import _SCHEMA  # noqa: F401  显式再导出：db.py 惰性导入它
from .migrate import (  # noqa: F401
    _backfill_meta,
    _ensure_columns,
    _ensure_knowledge_triggers,
    _ensure_state_triggers,
    _ensure_wiki_columns,
    _migrate_taxonomy,
    migrate,
)

__all__ = [
    "CLASSIFY_VERSION",
    "EMBED_COLUMNS",
    "PUBLIC_COLUMNS",
    "META_COLUMNS",
    "CLASSIFY_COLUMNS",
    "LATER_COLUMNS",
    "CHANNEL_COLUMNS",
    "LEGACY_CATEGORY_MAP",
    "PIN_COLUMNS",
    "WIKI_COLUMNS",
    "DOC_COLUMNS",
    "SOURCE_COLUMNS",
    "AI_COLUMNS",
    "WIKI_EMBED_COLUMNS",
    "WIKI_V2_COLUMNS",
    "migrate",
]

CLASSIFY_VERSION = 1  # AI 分类提示词/规则版本：升级会让所有报告重新分类

# 正文/摘要/片段长度上限：写入与展示都按这个截断，避免索引里出现超大字段。
_BODY_LIMIT = 20000
_SUMMARY_LIMIT = 180
_SNIPPET_LIMIT = 160
