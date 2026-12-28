"""来源片段：给一条引用（报告 / wiki 文章 / 图谱节点）取可展示的原文。

- 报告：优先指定 ord 的块，其次按 q 定位最相关块，最后取首个非空块；
- 文章：overview（缺失时退回正文纯文本），标题「总览」；
- 节点：图谱页正文纯文本，标题「总览」。

只读索引与页面，不调用模型、不写库。
"""

from __future__ import annotations

import logging

from app.services import kb_graph, kb_store, kb_trace

logger = logging.getLogger("dsh-kb.source")

_TEXT_LIMIT = 600


def _plain(markdown: str) -> str:
    return kb_store._wiki_plain_text(markdown or "")


def _report_block(path: str, blocks: list[dict], q: str, ord_value: int) -> tuple[dict | None, str]:
    if ord_value >= 0:
        found = next(
            (block for block in blocks if int(block.get("ord", -1)) == int(ord_value)),
            None,
        )
        if found is not None:
            return found, "ord"
    if q:
        try:
            hits = kb_trace.best_blocks(q, [path], text_limit=_TEXT_LIMIT).get(path) or []
        except Exception as exc:  # noqa: BLE001 —— 块定位失败时仍可退回首块
            logger.warning("来源块定位失败：%s", exc)
            hits = []
        if hits:
            return hits[0], "best"
    for block in blocks:
        if (block.get("text") or "").strip():
            return block, "first"
    return None, "first"


def _report_source(path: str, q: str, ord_value: int) -> dict:
    item = kb_store.get_report(path)
    if item is None:
        return {"ok": False, "error": "报告不存在或尚未建立索引"}
    try:
        detail = kb_trace.doc_blocks(path)
        blocks = detail.get("blocks") if detail.get("ok") else []
    except Exception as exc:  # noqa: BLE001
        logger.warning("来源块读取失败：%s", exc)
        blocks = []
    blocks = blocks or []
    block, match = _report_block(path, blocks, q, ord_value)
    source = {
        "kind": "report",
        "title": item.get("title") or path,
        "path": path,
        "url": item.get("url") or f"reports/{path}",
        "date": item.get("date") or "",
        "category": item.get("category") or "",
        "credibility": item.get("source_credibility") or "unknown",
        "scope": item.get("source_scope") or "",
        "summary": item.get("summary_ai") or item.get("summary") or "",
    }
    return {
        "ok": True,
        "source": source,
        "block": block,
        "block_count": len(blocks),
        "q": q,
        "match": match,
    }


def _article_source(slug: str, q: str) -> dict:
    detail = kb_store.wiki_article_detail(slug)
    if detail is None:
        return {"ok": False, "error": "wiki 文章不存在"}
    overview = (detail.get("overview") or "").strip()
    plain = _plain(detail.get("body_md") or "")
    text = (overview or plain)[:_TEXT_LIMIT]
    block = {
        "ord": 0,
        "kind": "overview",
        "heading": "总览",
        "text": text,
        "match": "summary",
    }
    source = {
        "kind": "article",
        "title": detail.get("title") or slug,
        "path": f"article:{slug}",
        "url": f"wiki/{slug}",
        "date": (detail.get("generated_at") or "")[:10],
        "category": "LLM Wiki",
        "summary": overview or plain[:280],
    }
    return {
        "ok": True,
        "source": source,
        "block": block,
        "block_count": 1,
        "q": q,
        "match": "summary",
    }


def _node_source(slug: str, q: str) -> dict:
    page = kb_graph.page_detail(slug)
    if page is None:
        return {"ok": False, "error": "节点不存在"}
    plain = _plain(page.get("body_md") or "")
    block = {
        "ord": 0,
        "kind": "summary",
        "heading": "总览",
        "text": plain[:_TEXT_LIMIT],
        "match": "summary",
    }
    source = {
        "kind": "node",
        "title": page.get("title") or slug,
        "path": f"node:{slug}",
        "url": f"wiki/{slug}",
        "date": "",
        "category": f"图谱 · {page.get('entity_type') or 'entity'}",
        "summary": plain[:280],
    }
    return {
        "ok": True,
        "source": source,
        "block": block,
        "block_count": 1,
        "q": q,
        "match": "summary",
    }


def source(path: str, q: str = "", ord: int = -1) -> dict:
    """按引用路径取来源片段；article:/node: 前缀区分文章与节点。"""
    raw = (path or "").strip()
    query = (q or "").strip()
    if not raw:
        return {"ok": False, "error": "path 不能为空"}
    if raw.startswith("article:"):
        return _article_source(raw[len("article:"):].strip(), query)
    if raw.startswith("node:"):
        return _node_source(raw[len("node:"):].strip(), query)
    return _report_source(raw.lstrip("/"), query, int(ord))
