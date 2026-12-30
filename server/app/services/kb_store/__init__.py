"""kb_store：知识库索引库门面。

按域拆成 kb_store/{db,tags,core,sync,reports,search,ai,graph,wiki,docs}.py。
这里把公共名字重新导出，调用方仍然 `from app.services import kb_store` 即可。

拆分原则：只挪位置、不改行为；跨模块共享的私有工具由所属模块显式再导出。
"""

from __future__ import annotations

from .db import *  # noqa: F401,F403
from .tags import *  # noqa: F401,F403
from .core import *  # noqa: F401,F403
from .sync import *  # noqa: F401,F403
from .reports import *  # noqa: F401,F403
from .ai import *  # noqa: F401,F403
from .graph import *  # noqa: F401,F403
from .search import *  # noqa: F401,F403
from .wiki import *  # noqa: F401,F403
from .wiki_meta import *  # noqa: F401,F403
from .wiki_ext import *  # noqa: F401,F403
from .docs import *  # noqa: F401,F403
from .qa import *  # noqa: F401,F403

# 其它模块 / 测试会直接用的私有工具（`import *` 不带下划线，这里显式补）
from .db import (  # noqa: F401
    _connect,
    _like,
    _load_json,
    _new_uid,
    _norm_date,
    _now,
    _record_event,
    _write_lock,
)
from .tags import (  # noqa: F401
    _normalize_tags,
    _rebuild_report_tags,
    _refresh_tag_counts,
    _tag_list,
)
from .core import (  # noqa: F401
    _BODY_LIMIT,
    _SCHEMA,
    _SNIPPET_LIMIT,
    _SUMMARY_LIMIT,
    _backfill_meta,
    _ensure_columns,
    _ensure_knowledge_triggers,
    _ensure_state_triggers,
    _ensure_wiki_columns,
    _migrate_taxonomy,
)
from .sync import (  # noqa: F401
    _content_hash,
    _extract_text,
)
from .reports import (  # noqa: F401
    _filter_clause,
    _keyword_sql,
    _keyword_tokens,
    _row_to_item,
    _snippet_for,
)
from .graph import (  # noqa: F401
    _GRAPH_CACHE,
    _graph,
)
from .search import (  # noqa: F401
    _article_candidates,
    _centered_cosine,
    _lexical_score,
    _node_candidates,
    _wiki_plain_text,
)
from .wiki import (  # noqa: F401
    _article_row,
    _date_from_path,
)
