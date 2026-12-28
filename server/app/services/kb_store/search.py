"""检索：词法打分、混合检索、向量快照与候选生成。"""

from __future__ import annotations

import re
import sqlite3

import numpy as np

from app.config import SEMANTIC_MIN_SCORE

from .core import _SNIPPET_LIMIT
from .reports import _keyword_sql, _keyword_tokens, _row_to_item, _snippet_for, normalize_credibility
from .graph import ppr_report_boost
from .tags import normalize_tag
from .db import _connect, _like, _load_json, _norm_date, _now, _write_lock

__all__ = [
    "search",
    "normalize_scope",
    "vectors_snapshot",
    "hybrid_search",
    "embed_stats",
    "next_pending_embedding",
    "set_embedding",
    "node_embed_stats",
    "next_pending_node_embedding",
    "set_node_embedding",
    "node_vectors",
    "article_embed_stats",
    "next_pending_article_embedding",
    "set_article_embedding",
    "article_vectors",
    "lexical_article_search",
    "lexical_node_search",
]

def _lexical_score(title: str, body: str, keyword: str) -> tuple[float, str]:
    """词法匹配分：整串命中 > 全词命中 > 多词近似命中。"""
    keyword = (keyword or "").strip().lower()
    if not keyword:
        return 0.0, "semantic"
    if keyword in title:
        return 1.0, "title"
    if keyword in body:
        return 0.55, "body"
    tokens = [token.lower() for token in _keyword_tokens(keyword) if len(token) >= 2]
    if len(tokens) > 1:
        title_hits = sum(1 for token in tokens if token in title)
        body_hits = sum(1 for token in tokens if token in body)
        if title_hits == len(tokens):
            return 0.9, "title"
        if body_hits == len(tokens):
            return 0.5, "body"
        if body_hits >= max(2, len(tokens) - 1):
            return 0.3, "body"
    return 0.0, "semantic"


def normalize_scope(scope: str) -> str:
    """检索层范围规范化；未知值回退 all（问答 / 证据 / 检索共用同一口径）。"""
    value = str(scope or "all").strip().lower()
    return value if value in ("all", "reports", "wiki", "graph", "current") else "all"


def search(q: str = "", offset: int = 0, limit: int = 20) -> tuple[list[dict], int]:
    keyword = (q or "").strip()
    if not keyword:
        return [], 0
    pattern = _like(keyword)
    clause, clause_params = _keyword_sql(keyword)
    lowered = keyword.lower()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT *, (CASE WHEN title LIKE ? ESCAPE '\\' THEN 1 ELSE 0 END) AS title_hit "
            "FROM reports WHERE " + (clause or "title LIKE ? ESCAPE '\\'") + " "
            "ORDER BY title_hit DESC, CASE WHEN date = '' THEN 1 ELSE 0 END, date DESC, title ASC",
            [pattern] + (clause_params if clause else [pattern]),
        ).fetchall()
    finally:
        conn.close()
    items = []
    for row in rows:
        item = _row_to_item(row)
        body = row["body"] or ""
        index = body.lower().find(lowered)
        if index >= 0:
            start = max(0, index - _SNIPPET_LIMIT // 2)
            end = min(len(body), index + len(keyword) + _SNIPPET_LIMIT // 2)
            snippet = ("…" if start > 0 else "") + body[start:end] + ("…" if end < len(body) else "")
            match = "body"
        else:
            snippet = item["summary"]
            match = "title"
        item["snippet"] = snippet
        item["match"] = match
        items.append(item)
    start = max(0, int(offset))
    return items[start : start + int(limit) if limit else None], len(items)


def vectors_snapshot(
    *,
    model: str,
    category: str = "",
    series: str = "",
    date_from: str = "",
    date_to: str = "",
    view: str = "all",
    tag: str = "",
    channel: str = "",
    credibility: str = "",
    include_reports: bool = True,
    scope: str = "all",
) -> tuple[list[sqlite3.Row], np.ndarray]:
    """取出符合筛选条件的向量矩阵（N×D，已按行归一化）。

    include_reports=False / scope=wiki|graph 时报告矩阵为空：文章与节点有各自
    的向量候选函数，不需要报告矩阵。
    """
    if not include_reports or normalize_scope(scope) in ("wiki", "graph"):
        return [], np.zeros((0, 0), dtype=np.float32)
    where = ["embedding IS NOT NULL", "embed_model = ?"]
    params: list = [model]
    if category:
        where.append("category = ?")
        params.append(category)
    if series:
        where.append("series = ?")
        params.append(series)
    date_from = _norm_date(date_from)
    date_to = _norm_date(date_to)
    if date_from:
        where.append("date >= ?")
        params.append(date_from)
    if date_to:
        where.append("date <= ?")
        params.append(date_to)
    if view == "unread":
        where.append("read = 0")
    elif view == "starred":
        where.append("starred = 1")
    elif view == "public":
        where.append("public = 1")
    elif view == "later":
        where.append("later = 1")
    tag = normalize_tag(tag)
    if tag:
        where.append(
            "id IN (SELECT report_tags.report_id FROM report_tags"
            " JOIN tags ON tags.id = report_tags.tag_id WHERE tags.name = ?)"
        )
        params.append(tag)
    if channel:
        where.append("channel = ?")
        params.append(channel)
    credibility = normalize_credibility(credibility)
    if credibility:
        where.append("source_credibility = ?")
        params.append(credibility)
    clause = " AND ".join(where)
    conn = _connect()
    try:
        rows = conn.execute(f"SELECT *, embedding FROM reports WHERE {clause}", params).fetchall()
    finally:
        conn.close()
    if not rows:
        return [], np.zeros((0, 0), dtype=np.float32)
    matrix = np.vstack([np.frombuffer(row["embedding"], dtype=np.float32) for row in rows])
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return rows, (matrix / norms).astype(np.float32)


def _centered_cosine(matrix, vector, center) -> "np.ndarray":
    """去除语料各向异性后的余弦相似度。

    bge 这类中文小模型的原始余弦有很强的"全局偏移"：任何两段中文的相似度都
    在 0.3–0.5，直接拿 0.28 当门槛等于放行全库。先减去语料中心向量再归一化
    点积，无关文本会掉到 0.15–0.30，相关文本仍保持在 0.35 以上。
    """
    vec = np.asarray(vector, dtype=np.float32).reshape(-1)
    if center is not None and len(center):
        flat = np.asarray(center, dtype=np.float32).reshape(-1)
        vec = vec - flat
        mat = matrix - flat
    else:
        mat = matrix
    vnorm = float(np.linalg.norm(vec)) or 1.0
    mnorms = np.linalg.norm(mat, axis=1, keepdims=True)
    mnorms[mnorms == 0] = 1.0
    return (mat / mnorms) @ (vec / vnorm)


def hybrid_search(
    q: str,
    *,
    query_vector: list[float],
    model: str,
    category: str = "",
    series: str = "",
    date_from: str = "",
    date_to: str = "",
    view: str = "all",
    offset: int = 0,
    limit: int = 20,
    semantic_weight: float = 0.62,
    lexical_weight: float = 0.38,
    include_nodes: bool = True,
    include_articles: bool = True,
    include_reports: bool = True,
    tag: str = "",
    channel: str = "",
    credibility: str = "",
    scope: str = "all",
    ppr_weight: float = 0.0,
    mode: str = "hybrid",
) -> tuple[list[dict], int]:
    """语义 + 词法混合检索；返回 (items, total)。

    词法分：标题命中 1.0、正文命中 0.55；语义分为去中心余弦（<0 记 0）。
    mode="hybrid"（默认）：词法命中是硬门槛，语义只负责排序——查不到词就返回空，
    避免"任何查询都返回全库"；mode="semantic"：走自适应语义召回（去中心余弦
    ≥SEMANTIC_MIN_SCORE），适合"意思相近但字面不同"的探索。
    """
    keyword = (q or "").strip()
    scope_value = normalize_scope(scope)
    if scope_value == "wiki":
        include_reports, include_nodes, include_articles = False, False, True
    elif scope_value == "graph":
        include_reports, include_nodes, include_articles = False, True, False
    elif scope_value in ("reports", "current"):
        include_reports, include_nodes, include_articles = True, False, False
    rows, matrix = vectors_snapshot(
        model=model,
        category=category,
        series=series,
        date_from=date_from,
        date_to=date_to,
        view=view,
        tag=tag,
        channel=channel,
        credibility=credibility,
    )
    vector = np.asarray(query_vector, dtype=np.float32)
    center = matrix.mean(axis=0, keepdims=True) if getattr(matrix, "size", 0) else None
    # 报告向量可能还没补齐（刚重启/新库），但这不影响 wiki 页与文章候选。
    cosine = _centered_cosine(matrix, vector, center) if rows else np.zeros(0)
    lowered = keyword.lower()
    # semantic 模式再加一条"相对门槛"：只保留和 top1 差距不大的候选，
    # 避免一个泛化查询把半库都算成"语义相关"。
    cutoff = SEMANTIC_MIN_SCORE
    if mode == "semantic" and lowered and getattr(cosine, "size", 0):
        cutoff = max(cutoff, float(np.max(cosine)) * 0.85)
    scored = []
    for index, row in enumerate(rows if include_reports else []):
        title = (row["title"] or "").lower()
        body = (row["body"] or "").lower()
        lexical, match = _lexical_score(title, body, lowered)
        similarity = max(0.0, float(cosine[index]))
        if lowered:
            if mode == "semantic":
                if similarity < cutoff:
                    continue
            elif lexical == 0.0:
                # P0-1：混合模式必须词法命中，语义不单独召回。
                continue
        elif similarity < cutoff:
            continue
        score = semantic_weight * similarity + lexical_weight * lexical
        if score <= 0.05:
            continue
        scored.append((score, similarity, match, row))
    # P11：图上的第三路召回——以当前 top 报告为种子在 wiki 页图上跑 PPR，
    # 把页质量摊回报告后作为小幅提升项（默认权重由 HYBRID_WEIGHT_PPR 控制）。
    if keyword and ppr_weight > 0 and scored:
        try:
            top_paths = [
                row["path"]
                for _, _, _, row in sorted(scored, key=lambda entry: -entry[0])[:8]
                if not isinstance(row, dict)
            ]
            boost = ppr_report_boost(top_paths)
            if boost:
                scored = [
                    (score + ppr_weight * boost.get(row["path"], 0.0), similarity, match, row)
                    for score, similarity, match, row in scored
                ]
        except Exception:  # 图检索失败不能影响主检索
            pass

    # wiki 页作为「单实体文档」参与同一排序；有分类/系列/日期筛选时先不混入，
    # 避免把浏览视图（按分类翻报告）变成混合列表。
    filtered = bool(
        category or series or date_from or date_to or view != "all"
        or normalize_tag(tag) or channel or normalize_credibility(credibility)
    )
    if include_nodes and not filtered:
        scored.extend(
            _node_candidates(
                keyword,
                query_vector,
                model=model,
                semantic_weight=semantic_weight,
                lexical_weight=lexical_weight,
                mode=mode,
                center=center,
                cutoff=cutoff,
            )
        )
    if include_articles and not filtered:
        scored.extend(
            _article_candidates(
                keyword,
                query_vector,
                model=model,
                semantic_weight=semantic_weight,
                lexical_weight=lexical_weight,
                mode=mode,
                center=center,
                cutoff=cutoff,
            )
        )
    scored.sort(key=lambda entry: (-entry[0], (entry[3]["date"] if not isinstance(entry[3], dict) else "") or "",
                                   entry[3]["title"] or ""))
    total = len(scored)
    window = scored[max(0, int(offset)) : max(0, int(offset)) + int(limit)]
    items = []
    for score, similarity, match, row in window:
        if isinstance(row, dict):  # wiki 页候选已经是成品 item
            item = dict(row)
            item["score"] = round(float(score), 4)
            item["semantic_score"] = round(float(similarity), 4)
            items.append(item)
            continue
        item = _row_to_item(row)
        snippet = _snippet_for(row, keyword) if match == "body" else {"snippet": item["summary_ai"] or item["summary"], "match": match}
        item.update(snippet)
        item["score"] = round(float(score), 4)
        item["semantic_score"] = round(float(similarity), 4)
        item["match"] = match if match != "semantic" else "semantic"
        items.append(item)
    return items, total


def embed_stats(model: str) -> dict:
    """向量覆盖情况（供 /api/kb/embed/stats）。"""
    conn = _connect()
    try:
        total = conn.execute("SELECT COUNT(*) AS n FROM reports").fetchone()["n"]
        embedded = conn.execute(
            "SELECT COUNT(*) AS n FROM reports WHERE embedding IS NOT NULL AND embed_model = ?",
            [model],
        ).fetchone()["n"]
    finally:
        conn.close()
    return {"total": total, "embedded": embedded, "pending": max(0, total - embedded), "model": model}


def next_pending_embedding(limit: int = 16, *, model: str = "") -> list[dict]:
    """取出还没有当前模型向量的报告（按时间倒序）。"""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT path, title, category, series, date, summary, summary_ai, tags, body "
            "FROM reports WHERE embedding IS NULL OR embed_model != ? "
            "ORDER BY CASE WHEN date = '' THEN 1 ELSE 0 END, date DESC, title ASC LIMIT ?",
            [model, int(limit)],
        ).fetchall()
    finally:
        conn.close()
    items = []
    for row in rows:
        item = dict(row)
        item["tags"] = _load_json(item.get("tags") or "[]", [])
        items.append(item)
    return items


def set_embedding(path: str, vector, model: str) -> None:
    """写入一篇报告的向量（float32 小端 BLOB）与模型名。"""
    values = np.asarray(list(vector), dtype=np.float32)
    conn = _connect()
    try:
        with _write_lock:
            conn.execute(
                "UPDATE reports SET embedding = ?, embed_model = ?, embed_at = datetime('now') WHERE path = ?",
                [values.tobytes(), model, path],
            )
            conn.commit()
    finally:
        conn.close()


def node_embed_stats(model: str) -> dict:
    conn = _connect()
    try:
        total = conn.execute("SELECT COUNT(*) FROM wiki_page").fetchone()[0]
        embedded = conn.execute(
            "SELECT COUNT(*) FROM wiki_page WHERE embedding IS NOT NULL AND embed_model = ?",
            (model,),
        ).fetchone()[0]
        return {"total": total, "embedded": embedded, "pending": max(0, total - embedded)}
    finally:
        conn.close()


def next_pending_node_embedding(limit: int, *, model: str) -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT slug, title, entity_type, body_md FROM wiki_page"
            " WHERE embed_model != ? OR embedding IS NULL"
            " ORDER BY report_count DESC, slug ASC LIMIT ?",
            (model, max(1, int(limit))),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def set_node_embedding(slug: str, vector, model: str) -> None:
    payload = np.asarray(vector, dtype=np.float32).tobytes()
    conn = _connect()
    try:
        conn.execute(
            "UPDATE wiki_page SET embedding = ?, embed_model = ?, embed_at = ? WHERE slug = ?",
            (payload, model, _now(), slug),
        )
        conn.commit()
    finally:
        conn.close()


def node_vectors(*, model: str):
    """取全部 wiki 页向量（按行归一化），返回 (rows, matrix)。"""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT slug, title, entity_type, body_md, report_count, embedding"
            " FROM wiki_page WHERE embedding IS NOT NULL AND embed_model = ?",
            (model,),
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        return [], np.zeros((0, 0), dtype=np.float32)
    matrix = np.vstack([np.frombuffer(row["embedding"], dtype=np.float32) for row in rows])
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return rows, (matrix / norms).astype(np.float32)


def _wiki_plain_text(body_md: str) -> str:
    """把 wiki markdown 压成纯文本摘要（去 front matter/标题标记/wiki 链接语法）。"""
    text = str(body_md or "")
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                lines = lines[index + 1:]
                break
    text = "\n".join(lines)
    text = re.sub(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]", lambda m: (m.group(2) or m.group(1)), text)
    text = re.sub(r"(?m)^#{1,6}\s*", "", text)
    text = text.replace("**", "").replace("`", "")
    return " ".join(text.split())


def _article_item(row, summary: str, match: str, score: float, similarity: float) -> dict:
    return {
        "kind": "article",
        "slug": row["slug"],
        "path": f"article:{row['slug']}",
        "url": f"wiki/{row['slug']}",
        "title": row["title"],
        "entity_type": row["kind"],
        "category": "LLM Wiki",
        "series": "文章",
        "date": (row["generated_at"] or "")[:10],
        "summary": summary,
        "summary_ai": summary,
        "source_count": row["source_count"] or 0,
        "match": match,
        "snippet": summary[:160],
        "score": round(float(score), 4),
        "semantic_score": round(float(similarity), 4),
    }


def _node_item(row, summary: str, match: str, score: float, similarity: float) -> dict:
    return {
        "kind": "node",
        "slug": row["slug"],
        "path": f"node:{row['slug']}",
        "url": f"wiki/{row['slug']}",
        "title": row["title"],
        "entity_type": row["entity_type"] or "",
        "category": "",
        "series": row["entity_type"] or "",
        "date": "",
        "summary": summary,
        "summary_ai": "",
        "report_count": row["report_count"] or 0,
        "match": match,
        "snippet": summary[:160],
        "score": round(float(score), 4),
        "semantic_score": round(float(similarity), 4),
    }


def lexical_article_search(keyword: str, *, offset: int = 0, limit: int = 20) -> tuple[list[dict], int]:
    """文章范围无向量时的词法兜底：标题 / 总览 / 正文参与匹配。"""
    lowered = (keyword or "").strip().lower()
    if not lowered:
        return [], 0
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT slug, title, kind, subject, overview, body_md, source_count, generated_at"
            " FROM wiki_article WHERE state != 'archived'"
        ).fetchall()
    finally:
        conn.close()
    scored = []
    for row in rows:
        plain = _wiki_plain_text(row["body_md"])
        title = (row["title"] or "").lower()
        haystack = f"{row['subject']} {row['overview']} {plain}".lower()
        lexical, match = _lexical_score(title, haystack, lowered)
        if lexical <= 0:
            continue
        summary = (row["overview"] or plain)[:280]
        item = _article_item(row, summary, match, lexical, 0.0)
        scored.append((lexical, item))
    scored.sort(key=lambda entry: (-entry[0], entry[1]["date"], entry[1]["title"]))
    total = len(scored)
    start = max(0, int(offset))
    return [item for _, item in scored[start : start + max(0, int(limit))]], total


def lexical_node_search(keyword: str, *, offset: int = 0, limit: int = 20) -> tuple[list[dict], int]:
    """节点范围无向量时的词法兜底：节点标题 / 正文（纯文本）参与匹配。"""
    lowered = (keyword or "").strip().lower()
    if not lowered:
        return [], 0
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT slug, title, entity_type, body_md, report_count FROM wiki_page"
        ).fetchall()
    finally:
        conn.close()
    scored = []
    for row in rows:
        plain = _wiki_plain_text(row["body_md"])
        title = (row["title"] or "").lower()
        haystack = f"{row['entity_type']} {plain}".lower()
        lexical, match = _lexical_score(title, haystack, lowered)
        if lexical <= 0:
            continue
        item = _node_item(row, plain[:280], match, lexical, 0.0)
        scored.append((lexical, item))
    scored.sort(key=lambda entry: (-entry[0], entry[1]["title"]))
    total = len(scored)
    start = max(0, int(offset))
    return [item for _, item in scored[start : start + max(0, int(limit))]], total


def article_embed_stats(model: str) -> dict:
    conn = _connect()
    try:
        total = conn.execute("SELECT COUNT(*) FROM wiki_article WHERE state != 'archived'").fetchone()[0]
        embedded = conn.execute(
            "SELECT COUNT(*) FROM wiki_article WHERE state != 'archived'"
            " AND embedding IS NOT NULL AND embed_model = ?",
            (model,),
        ).fetchone()[0]
        return {"total": total, "embedded": embedded, "pending": max(0, total - embedded)}
    finally:
        conn.close()


def next_pending_article_embedding(limit: int, *, model: str) -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT slug, title, kind, overview, body_md FROM wiki_article"
            " WHERE state != 'archived' AND (embed_model != ? OR embedding IS NULL)"
            " ORDER BY source_count DESC, slug ASC LIMIT ?",
            (model, max(1, int(limit))),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def set_article_embedding(slug: str, vector, model: str) -> None:
    payload = np.asarray(vector, dtype=np.float32).tobytes()
    conn = _connect()
    try:
        conn.execute(
            "UPDATE wiki_article SET embedding = ?, embed_model = ?, embed_at = ? WHERE slug = ?",
            (payload, model, _now(), slug),
        )
        conn.commit()
    finally:
        conn.close()


def article_vectors(*, model: str):
    """取全部文章向量（按行归一化），返回 (rows, matrix)。"""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT slug, title, kind, subject, overview, body_md, source_count, generated_at, embedding"
            " FROM wiki_article WHERE state != 'archived' AND embedding IS NOT NULL AND embed_model = ?",
            (model,),
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        return [], np.zeros((0, 0), dtype=np.float32)
    matrix = np.vstack([np.frombuffer(row["embedding"], dtype=np.float32) for row in rows])
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return rows, (matrix / norms).astype(np.float32)


def _article_candidates(keyword: str, query_vector, *, model: str,
                        semantic_weight: float, lexical_weight: float,
                        mode: str = "hybrid", center=None,
                        cutoff: float = SEMANTIC_MIN_SCORE) -> list[tuple]:
    """把 LLM Wiki 文章也当成可检索文档（标题/总览/正文参与词法，向量参与语义）。"""
    rows, matrix = article_vectors(model=model)
    if not rows:
        return []
    vector = np.asarray(query_vector, dtype=np.float32)
    cosine = _centered_cosine(matrix, vector, center)
    lowered = (keyword or "").lower()
    out = []
    for index, row in enumerate(rows):
        plain = _wiki_plain_text(row["body_md"])
        title = (row["title"] or "").lower()
        haystack = f"{row['subject']} {row['overview']} {plain}".lower()
        lexical, match = _lexical_score(title, haystack, lowered)
        similarity = max(0.0, float(cosine[index]))
        if lowered:
            if mode == "semantic":
                if similarity < cutoff:
                    continue
            elif lexical == 0.0:
                continue
        elif similarity < cutoff:
            continue
        score = semantic_weight * similarity + lexical_weight * lexical
        if score <= 0.05:
            continue
        summary = (row["overview"] or plain)[:280]
        item = {
            "kind": "article",
            "slug": row["slug"],
            "path": f"article:{row['slug']}",
            "url": f"wiki/{row['slug']}",
            "title": row["title"],
            "entity_type": row["kind"],
            "category": "LLM Wiki",
            "series": "文章",
            "date": (row["generated_at"] or "")[:10],
            "summary": summary,
            "summary_ai": summary,
            "source_count": row["source_count"] or 0,
            "match": match,
            "snippet": summary[:160],
            "score": round(float(score), 4),
            "semantic_score": round(float(similarity), 4),
        }
        out.append((score, similarity, match, item))
    return out


def _node_candidates(keyword: str, query_vector, *, model: str,
                     semantic_weight: float, lexical_weight: float,
                     mode: str = "hybrid", center=None,
                     cutoff: float = SEMANTIC_MIN_SCORE) -> list[tuple]:
    """把 wiki 页当成「一篇只讲一个实体的文档」参与同一套混合打分。"""
    rows, matrix = node_vectors(model=model)
    if not rows:
        return []
    vector = np.asarray(query_vector, dtype=np.float32)
    cosine = _centered_cosine(matrix, vector, center)
    lowered = (keyword or "").lower()
    out = []
    for index, row in enumerate(rows):
        title = (row["title"] or "").lower()
        body = (row["body_md"] or "").lower()
        lexical, match = _lexical_score(title, body, lowered)
        similarity = max(0.0, float(cosine[index]))
        if lowered:
            if mode == "semantic":
                if similarity < cutoff:
                    continue
            elif lexical == 0.0:
                continue
        elif similarity < cutoff:
            continue
        score = semantic_weight * similarity + lexical_weight * lexical
        if score <= 0.05:
            continue
        summary = _wiki_plain_text(row["body_md"])[:280]
        item = {
            "kind": "node",
            "slug": row["slug"],
            "path": f"node:{row['slug']}",
            "url": f"wiki/{row['slug']}",
            "title": row["title"],
            "entity_type": row["entity_type"] or "",
            "category": "",
            "series": row["entity_type"] or "",
            "date": "",
            "summary": summary,
            "summary_ai": "",
            "report_count": row["report_count"] or 0,
            "match": match,
            "snippet": summary[:160],
            "score": round(float(score), 4),
            "semantic_score": round(float(similarity), 4),
        }
        out.append((score, similarity, match, item))
    return out
