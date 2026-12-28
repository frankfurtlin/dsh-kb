"""dsh-kb 的 LLM Wiki：引用锚点：把正文里的 [n] 锚到来源报告的块。"""

from __future__ import annotations

import re

from app.services import kb_store


def compute_anchors(body_md: str, sources: list[dict], window: int = 90) -> dict:
    """把正文里的 [n] 锚到来源报告的某一个块（ord），用于「定位原文」。

    做法：取引用标记前 window 个字符当查询，对来源报告的块做词命中打分，
    取最高分且过阈值的那块。命中不了就不锚（渲染时退回来源列表）。
    同一来源编号在正文里出现多次时，额外记 `_occurrences`（按出现顺序），
    让每个 [n] 各自指向上下文最匹配的块，而不是共用第一次的锚点。
    """
    try:
        from app.services import kb_block, text_match
    except Exception:  # noqa: BLE001 - 块索引不可用时不影响生成
        return {}
    anchors: dict[str, dict] = {}
    blocks_cache: dict[str, list[dict]] = {}
    occurrences: list[dict | None] = []
    for match in re.finditer(r"\[(\d+)\]", body_md or ""):
        number = int(match.group(1))
        if number < 1 or number > len(sources):
            occurrences.append(None)
            continue
        path = sources[number - 1].get("path") or ""
        if not path:
            occurrences.append(None)
            continue
        if path not in blocks_cache:
            try:
                blocks_cache[path] = kb_block.blocks_for(path)
            except Exception:  # noqa: BLE001
                blocks_cache[path] = []
        blocks = blocks_cache[path]
        if not blocks:
            occurrences.append(None)
            continue
        context = body_md[max(0, match.start() - window):match.start()]
        tokens = text_match.terms(context)
        if not tokens:
            occurrences.append(None)
            continue
        best, best_score = None, 0.0
        for block in blocks:
            text = block.get("text") or ""
            if len(text) < 20:
                continue
            hit = text_match.score(text, tokens)
            if hit > best_score:
                best, best_score = block, hit
        if best is not None and best_score >= 0.35:
            entry = {"path": path, "ord": int(best["ord"]), "score": round(best_score, 3)}
            occurrences.append({"n": number, **entry})
            if str(number) not in anchors:
                anchors[str(number)] = entry
        else:
            occurrences.append(None)
    if any(item is not None for item in occurrences):
        anchors["_occurrences"] = occurrences
    return anchors


def backfill_anchors(dry_run: bool = False) -> dict:
    """给已有文章补引用锚点（确定性，不调模型）：[n] → 来源块 ord。"""
    updated = 0
    total = 0
    for item in kb_store.wiki_article_list(limit=500, include_archived=False)["items"]:
        detail = kb_store.wiki_article_detail(item["slug"]) or {}
        sources = [{"path": src["path"]} for src in detail.get("sources") or []]
        anchors = compute_anchors(detail.get("body_md") or "", sources)
        if not anchors:
            continue
        total += len(anchors)
        if dry_run:
            updated += 1
            continue
        kb_store.set_wiki_anchors(item["slug"], anchors)
        updated += 1
    return {"ok": True, "dry_run": dry_run, "pages": updated, "anchors": total}
