"""只看证据：不生成结论，只把与问题最贴近的原文段落摆出来。

问答的信任成本主要在「模型说得对不对」；给一个「只看证据」模式，把块级索引里
命中问题的段落连同出处一起列出来，读者自己判断。不调用模型，毫秒级返回。
"""

from __future__ import annotations

from app.services import kb_block, kb_search, kb_store, text_match

# 切词与打分与 wiki 的引用锚点共用一份实现（见 app/services/text_match.py）。
# 保留 _terms / _score 这两个名字：本模块内部与既有调用点都按私有名用。
_terms = text_match.terms
_score = text_match.score


def collect(question: str, limit: int = 8) -> dict:
    """提问 → 命中的报告 → 这些报告的块 → 按词命中排序，返回证据列表。"""
    question = (question or "").strip()
    if not question:
        return {"ok": False, "error": "问题为空", "evidence": []}
    # 先用常规检索圈定候选报告（同一条召回链路，口径一致）
    found = kb_search.search(question, limit=6, include_nodes=False, include_articles=False)
    items = [item for item in (found.get("items") or []) if item.get("path")]
    if not items:
        # 字面没命中时退一步：按语义相似找候选报告，再看它们的段落里有没有词
        found = kb_search.search(
            question, limit=6, mode="semantic", include_nodes=False, include_articles=False
        )
        items = [item for item in (found.get("items") or []) if item.get("path")]
    if not items:
        # 语义分也低于门槛（问题太短或太泛）时，用检索词逐个捞，取并集
        seen_paths: dict[str, dict] = {}
        for term in _terms(question)[:6]:
            rows_found, _ = kb_store.list_reports(q=term, limit=3)
            for row in rows_found:
                if row.get("path") and row["path"] not in seen_paths:
                    seen_paths[row["path"]] = row
        items = list(seen_paths.values())
    paths = [item["path"] for item in items]
    titles = {item["path"]: item for item in items}
    terms = _terms(question)
    rows: list[dict] = []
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
                    rows.append({"path": path, "heading": "", "text": text[:600], "score": round(score, 3)})
    rows.sort(key=lambda row: row["score"], reverse=True)
    evidence = rows[: max(1, min(limit, 20))]
    for row in evidence:
        meta = titles.get(row["path"]) or kb_store.get_report(row["path"]) or {}
        row["title"] = meta.get("title") or row["path"]
        row["date"] = meta.get("date") or ""
        row["category"] = meta.get("category") or ""
    return {
        "ok": True,
        "q": question,
        "terms": terms,
        "candidates": len(paths),
        "evidence": evidence,
        "mode": "evidence",
    }
