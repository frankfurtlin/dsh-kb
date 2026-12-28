"""LLM Wiki：把知识库里的报告编译成互相链接的中文 wiki 文章。

分模块（2026-12-05 从单文件 1338 行拆开）：

| 模块 | 职责 |
|---|---|
| `candidates` | 哪些主题/实体够格成页，以及它们的来源 |
| `prompt` | 给模型的指令与输入组装 |
| `parse` | 把模型输出解析成文章结构 |
| `anchors` | `[n]` → 来源报告的具体块 |
| `relations` | 页面关系：模型类型 + 正文互链 + 结构推导 |
| `quality` | 质量分、衰减、排序 |
| `generate` | 生成一篇（一段式 / 两段式）、问答归档 |
| `render` | 磁盘 markdown、索引、日志、导出 |
| `lifecycle` | 巡检、维护、归档、回滚、列表与统计 |

对外的名字全部从这里取（`from app.services import kb_wiki` 后用法不变）。
"""

from .candidates import (
    _build_candidates,
    _candidate,
    _candidate_map,
    _candidates,
    _entity_names,
    _slugify,
    _source_hash,
    _source_index,
    _source_rows,
    _source_rows_from_index,
    candidates,
)
from .prompt import _JSON_ONLY, _OUTLINE_SYSTEM, _SECTION_SYSTEM, _SYSTEM, _build_prompt, _catalog
from .relations import (
    MODEL_RELATION_KINDS,
    RELATION_KINDS,
    RELATION_LABELS,
    STRUCTURE_MIN_SOURCES,
    backfill_relations,
    backfill_structural_relations,
    contradiction_pairs,
    normalize_relations,
    relations_from_links,
    structural_relations,
)
from .parse import _LINK, _parse_article, _parse_sections, _section_sources, normalize_links
from .anchors import backfill_anchors, compute_anchors
from .quality import backfill_quality, page_score, quality_score, ranked_articles, retention
from .errors import WikiError
from .generate import (
    WIKI_VERSION,
    _assemble_body,
    _persist_article,
    _rebuild_body,
    generate,
    generate_two_stage,
    save_answer,
)
from .render import (
    _prune_markdown,
    _sync_wiki_dir,
    _write_index,
    _write_markdown,
    export_markdown_zip,
    index_markdown,
    log_markdown,
)
from .lifecycle import (
    archive_below_threshold,
    article_detail,
    article_list,
    backfill_links,
    build_pending,
    escalations,
    lint,
    maintenance,
    restore_version,
    stats,
)
from .facts import current_picture, facts_for, save_facts
from .questions import list_questions, resolve_questions, save_questions
from .conflicts import list_conflicts, save_conflicts
from .notes import build_note, build_notes, merge_notes, notes_for, organize
from .verify import verify_article, verify_pages
from .ask import ask as ask_wiki, evaluate as evaluate_wiki
from . import runs
from .render import schema_markdown, skill_markdown, escalations_markdown

__all__ = [
    "WIKI_VERSION",
    "WikiError",
    "backfill_anchors",
    "backfill_links",
    "backfill_quality",
    "backfill_relations",
    "backfill_structural_relations",
    "build_pending",
    "candidates",
    "compute_anchors",
    "contradiction_pairs",
    "export_markdown_zip",
    "generate",
    "generate_two_stage",
    "index_markdown",
    "lint",
    "log_markdown",
    "maintenance",
    "normalize_links",
    "normalize_relations",
    "page_score",
    "quality_score",
    "ranked_articles",
    "relations_from_links",
    "restore_version",
    "retention",
    "save_answer",
    "stats",
    "escalations",
    "current_picture",
    "facts_for",
    "save_facts",
    "list_questions",
    "resolve_questions",
    "save_questions",
    "list_conflicts",
    "save_conflicts",
    "build_note",
    "build_notes",
    "merge_notes",
    "notes_for",
    "organize",
    "verify_article",
    "verify_pages",
    "ask_wiki",
    "evaluate_wiki",
    "runs",
    "schema_markdown",
    "skill_markdown",
    "escalations_markdown",
    "structural_relations",
    "article_detail",
    "article_list",
    "archive_below_threshold",
]
