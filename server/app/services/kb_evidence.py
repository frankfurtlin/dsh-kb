"""只看证据：不生成结论，只把与问题最贴近的原文段落摆出来。

问答的信任成本主要在「模型说得对不对」；给一个「只看证据」模式，把块级索引里
命中问题的段落连同出处一起列出来，读者自己判断。不调用模型，毫秒级返回。

scope=wiki/graph 时改为展示匹配文章/节点的摘要文本；报告与 current 仍走块索引。
"""

from __future__ import annotations

import logging
import re

from app.services import kb_block, kb_graph, kb_search, kb_store, text_match

logger = logging.getLogger("dsh-kb.evidence")

# 切词与打分与 wiki 的引用锚点共用一份实现（见 app/services/text_match.py）。
# 保留 _terms / _score 这两个名字：本模块内部与既有调用点都按私有名用。
_terms = text_match.terms
_score = text_match.score


def _assembly(scope: str, mode: str, rows: list[dict], evidence: list[dict], active: dict) -> dict:
    kinds = {"report": 0, "article": 0, "node": 0}
    for row in evidence:
        kind = row.get("kind") or "report"
        if kind in kinds:
            kinds[kind] += 1
    included = len(evidence)
    total = len(rows)
    return {
        "scope": scope,
        "mode": mode,
        "candidate_total": total,
        "included": included,
        "omitted": max(0, total - included),
        "kinds": kinds,
        "filters": active if scope == "current" else {},
    }


def _item_text(item: dict) -> tuple[str, str]:
    """文章/节点 → (展示文本, 标题)。优先取完整详情，退回搜索项摘要。"""
    kind = item.get("kind")
    text = str(item.get("summary") or "")
    if kind == "article":
        detail = kb_store.wiki_article_detail(str(item.get("slug") or "")) or {}
        text = (
            detail.get("overview")
            or kb_store._wiki_plain_text(detail.get("body_md") or "")
            or text
        )
    elif kind == "node":
        page = kb_graph.page_detail(str(item.get("slug") or "")) or {}
        text = kb_store._wiki_plain_text(page.get("body_md") or "") or text
    heading = "总览" if kind in ("article", "node") else ""
    return str(text or "")[:600], heading


def _extra_rows(items: list[dict]) -> list[dict]:
    rows: list[dict] = []
    for item in items:
        kind = item.get("kind")
        if kind not in ("article", "node"):
            continue
        text, heading = _item_text(item)
        if not text:
            continue
        rows.append({
            "path": item.get("path") or "",
            "kind": kind,
            "url": item.get("url")
            or (f"wiki/{item.get('slug')}" if item.get("slug") else ""),
            "title": item.get("title") or "",
            "date": item.get("date") or "",
            "category": item.get("category") or "",
            "heading": heading,
            "text": text,
            "score": round(float(item.get("score") or 0), 3),
        })
    return rows


def collect(question: str, limit: int = 8, scope: str = "all", filters=None) -> dict:
    """提问 → 候选报告/文章/节点 → 证据行；返回 evidence 与装配骨架。"""
    question = (question or "").strip()
    if not question:
        return {"ok": False, "error": "问题为空", "evidence": []}
    scope_value = kb_search.normalize_scope(scope)
    active = kb_search.normalize_filters(filters) if scope_value == "current" else {}
    # 先用常规检索圈定候选（同一条召回链路，口径一致）
    search_kwargs: dict = {"limit": 6}
    if scope_value in ("wiki", "graph"):
        search_kwargs["scope"] = scope_value
    else:
        search_kwargs.update(scope="reports", include_nodes=False, include_articles=False)
        if scope_value == "current":
            search_kwargs.update(active)
    found = kb_search.search(question, **search_kwargs)
    mode = found.get("mode") or "auto"
    items = [item for item in (found.get("items") or []) if item.get("path")]
    if not items:
        # 字面没命中时退一步：按语义相似找候选，再看它们的段落里有没有词
        found = kb_search.search(question, mode="semantic", **search_kwargs)
        items = [item for item in (found.get("items") or []) if item.get("path")]
        mode = found.get("mode") or "semantic"
    if not items and scope_value not in ("wiki", "graph"):
        # 语义分也低于门槛（问题太短或太泛）时，用检索词逐个捞，取并集
        seen_paths: dict[str, dict] = {}
        filter_kwargs = active if scope_value == "current" else {}
        for term in _terms(question)[:6]:
            rows_found, _ = kb_store.list_reports(q=term, limit=3, **filter_kwargs)
            for row in rows_found:
                if row.get("path") and row["path"] not in seen_paths:
                    seen_paths[row["path"]] = row
        items = list(seen_paths.values())
        mode = "lexical"

    terms = _terms(question)
    rows: list[dict] = []
    if scope_value in ("wiki", "graph"):
        rows = _extra_rows(items)
    else:
        paths = [item["path"] for item in items]
        titles = {item["path"]: item for item in items}
        if paths:
            blocks = kb_block.blocks_for_paths(paths)
            if blocks:
                for block in blocks:
                    text = (block.get("text") or "").strip()
                    if len(text) < 40:
                        continue
                    score = _score(text, terms)
                    if score <= 0:
                        continue
                    rows.append({
                        "path": block["path"],
                        "ord": int(block["ord"]),
                        "kind": "report",
                        "heading": block.get("heading") or "",
                        "text": text[:600],
                        "score": round(score, 3),
                    })
        if not rows:
            # 块索引还没补上（或全都没命中词）：退回正文里的句子
            for path in paths:
                item = kb_store.get_report(path) or {}
                body = item.get("body") or ""
                for sentence in re.split(r"[。！？\n]+", body):
                    text = sentence.strip()
                    if len(text) < 30:
                        continue
                    score = _score(text, terms)
                    if score > 0:
                        rows.append({
                            "path": path,
                            "kind": "report",
                            "heading": "",
                            "text": text[:600],
                            "score": round(score, 3),
                        })
        rows.sort(key=lambda row: row["score"], reverse=True)
    evidence = rows[: max(1, min(limit, 20))]
    for row in evidence:
        if row.get("kind") in ("article", "node"):
            continue
        meta = {}
        if scope_value not in ("wiki", "graph"):
            meta = titles.get(row["path"]) or kb_store.get_report(row["path"]) or {}
        row["title"] = meta.get("title") or row.get("title") or row["path"]
        row["date"] = meta.get("date") or row.get("date") or ""
        row["category"] = meta.get("category") or row.get("category") or ""
        row.setdefault("url", meta.get("url") or f"reports/{row['path']}")
    candidates = len(items)
    return {
        "ok": True,
        "q": question,
        "terms": terms,
        "candidates": candidates,
        "evidence": evidence,
        "mode": "evidence",
        "scope": scope_value,
        "assembly": _assembly(scope_value, mode, rows, evidence, active),
    }
