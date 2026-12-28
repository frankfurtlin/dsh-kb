"""块级追溯：查询 → 命中文档 → 命中块（带原文位置）。

与 `kb_search` 的分工：
- `kb_search` 回答「哪些文档相关」，单位是整篇；
- `kb_trace` 回答「哪一段相关、在原文的哪里」，单位是块（`kb_block` 建的索引）。

流程：
1. 复用文档级混合检索拿到候选文档（语义优先，词法兜底——自然语言提问常常一个词都不命中）；
2. 只在候选文档的块里打分：去中心余弦（同 `kb_store._centered_cosine` 的思路，块向量
   的各向异性更强）+ 块级词法，按 0.62 / 0.38 混合；
3. 每篇最多留 `per_doc` 条，避免一篇长报告把列表占满；
4. 返回命中块 + 文档分组 + 每条命中的触发原因（phrase / terms / semantic），前端据此画
   「从哪里连到哪里」。

块向量没补齐时该篇按纯词法打分，不会让整页报错。
"""

from __future__ import annotations

import logging
import re
import time

import numpy as np

from app import config
from app.services import kb_block, kb_embed, kb_graph, kb_search, kb_store

logger = logging.getLogger("dsh-kb.trace")

_CACHE: dict = {"key": "", "rows": None, "matrix": None, "center": None}

SEMANTIC_WEIGHT = 0.62
LEXICAL_WEIGHT = 0.38
MIN_SCORE = 0.10  # 有词法命中时的门槛
MIN_SEMANTIC_SCORE = 0.06  # 纯语义命中（没有任何字面重合）时放宽：块比整篇短，余弦天然更低
MAX_TEXT = 400  # 命中块回传给卡片的正文上限；阅读器另有全文
_SPLIT = re.compile(r"[\s,，、;；/|]+")
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]{2,}")
# 问句里的空转词：不剥掉的话，「换手率中位数是多少」会被拆成含「多少」的二组，
# 覆盖率被稀释到门槛以下，长句提问就永远匹配不上。
_QUESTION_NOISE = re.compile(
    r"是多少|是什么|是啥|怎么样|怎么办|如何|有哪些|有什么|多少|请问|帮我|查一下|看一下|告诉我|吗|呢|吧"
)


def _tokens(query: str) -> list[str]:
    """查询词：整串 + 空白/标点切开的多字词（去重保序）。"""
    lowered = (query or "").strip().lower()
    out: list[str] = []
    if lowered:
        out.append(lowered)
    for token in _SPLIT.split(lowered):
        token = token.strip()
        if len(token) >= 2 and token not in out:
            out.append(token)
    return out


def _block_corpus() -> tuple[list[dict], np.ndarray] | None:
    """全库块向量快照（惰性加载 + 按 cache_key 失效）：块多但很短，一次 46MB 左右。"""
    rows, key = kb_block.all_blocks_with_vectors(config.EMBED_MODEL)
    if not rows:
        return None
    if _CACHE["key"] != key:
        matrix = np.stack([np.frombuffer(row["embed"], dtype=np.float32) for row in rows])
        center = matrix.mean(axis=0, keepdims=True)
        _CACHE.update({"key": key, "rows": rows, "matrix": matrix - center, "center": center})
    return _CACHE["rows"], _CACHE["matrix"]


def _global_block_hits(query_vector: np.ndarray, tokens: list[str], limit: int) -> list[dict]:
    """不走文档召回，直接在全库块上做一次语义扫描（文档级召回空掉时的兜底）。"""
    corpus = _block_corpus()
    if not corpus:
        return []
    rows, centered = corpus
    center = _CACHE["center"].reshape(-1)
    vector = query_vector - center
    norms = np.linalg.norm(centered, axis=1) * (np.linalg.norm(vector) or 1.0)
    similarity = np.divide(
        centered @ vector, norms, out=np.zeros(len(rows), dtype=np.float32), where=norms > 0
    )
    similarity = np.clip(similarity, 0.0, 1.0)
    top = np.argpartition(-similarity, min(len(similarity) - 1, max(limit * 4, 40)))[: max(limit * 4, 40)]
    top = top[np.argsort(-similarity[top])]
    hits = []
    for index in top:
        semantic = float(similarity[index])
        if semantic < 0.12:  # 比 doc 路径的纯语义门槛更严：全库扫描的假阳性代价更高
            continue
        row = rows[int(index)]
        lexical, match = _lexical(row["text"], tokens)
        score = SEMANTIC_WEIGHT * semantic + LEXICAL_WEIGHT * lexical
        hits.append(
            {
                "path": row["path"],
                "ord": int(row["ord"]),
                "kind": row["kind"],
                "heading": row["heading"] or "",
                "text": row["text"][:MAX_TEXT],
                "snippet": _snippet(row["text"], tokens),
                "table_id": int(row["table_id"] or 0),
                "score": round(score, 4),
                "semantic": round(semantic, 4),
                "lexical": round(lexical, 4),
                "match": match or "semantic",
            }
        )
        if len(hits) >= limit:
            break
    return hits


def _strip_noise(query: str) -> str:
    """去掉问句里的空转词：「换手率中位数是多少」→「换手率中位数」。"""
    return _QUESTION_NOISE.sub("", query or "").strip()


def _cjk_bigrams(query: str) -> list[str]:
    """中文长句没有空格可切：用二字组做兜底匹配（「换手率中位数多少」→ 换手/手率/…）。"""
    grams: list[str] = []
    cleaned = _QUESTION_NOISE.sub("", query or "")
    for run in _CJK_RUN.findall(cleaned or ""):
        grams.extend(run[index : index + 2] for index in range(len(run) - 1))
    return grams


def _lexical(text: str, tokens: list[str]) -> tuple[float, str]:
    """块级词法：整串命中 > 全部词命中 > 部分词命中。"""
    lowered = (text or "").lower()
    if not tokens or not lowered:
        return 0.0, ""
    phrase = tokens[0]
    if phrase and phrase in lowered:
        return 1.0, "phrase"
    words = tokens[1:] or tokens
    hits = [word for word in words if word in lowered]
    if not hits:
        grams = _cjk_bigrams(phrase)
        if len(grams) >= 2:
            ratio = sum(1 for gram in grams if gram in lowered) / len(grams)
            if ratio >= 0.55:
                return min(0.6, 0.2 + 0.4 * ratio), "terms"
        return 0.0, ""
    if len(hits) == len(words):
        return 0.85, "terms"
    return 0.30 + 0.45 * (len(hits) / len(words)), "terms"


def _snippet(text: str, tokens: list[str], width: int = 180) -> str:
    """截一段以首个命中词为中心的窗口，避免卡片里只看到块开头。"""
    if len(text) <= width:
        return text
    lowered = text.lower()
    position = -1
    for token in tokens:
        position = lowered.find(token)
        if position >= 0:
            break
    if position < 0:
        return text[:width] + "…"
    start = max(0, position - width // 3)
    end = min(len(text), start + width)
    return ("…" if start > 0 else "") + text[start:end] + ("…" if end < len(text) else "")


def _doc_items(result: dict) -> list[dict]:
    items = []
    for item in result.get("items") or []:
        if item.get("kind") in ("article", "node"):
            continue
        if not item.get("path"):
            continue
        items.append(item)
    return items


def _recall(query: str, limit_docs: int) -> tuple[list[dict], str]:
    """文档级候选：hybrid 与 semantic 两路取并集。

    两路各有失效场景——自然语言提问常常一个词都不命中（hybrid 空），而集中度很高的
    常用词（「换手率」）会被 semantic 的相对门槛挡掉。块级打分才是最终裁判，所以这里
    只求召回：并集去重，按文档分数截断到 2 倍预算。
    """
    seen: dict[str, dict] = {}
    modes: list[str] = []
    for mode in ("hybrid", "semantic"):
        try:
            result = kb_search.search(
                query, limit=limit_docs, offset=0, mode=mode,
                include_nodes=False, include_articles=False,
            )
        except Exception as exc:  # 单路失败不影响另一路
            logger.warning("文档召回失败（%s）：%s", mode, exc)
            continue
        if result.get("items"):
            modes.append(mode)
        for item in _doc_items(result):
            path = item["path"]
            score = float(item.get("score") or 0)
            if path not in seen:
                seen[path] = {**item, "score": score}
            elif score > float(seen[path].get("score") or 0):
                seen[path]["score"] = score
    if not seen:
        # 两路都空时，用剥掉问句空转词的短查询再走一次词法：长句提问的最后一根稻草。
        core = _strip_noise(query)
        if core and core != query:
            try:
                result = kb_search.search(
                    core, limit=limit_docs, offset=0, mode="hybrid",
                    include_nodes=False, include_articles=False,
                )
                for item in _doc_items(result):
                    seen.setdefault(item["path"], {**item, "score": float(item.get("score") or 0)})
                if result.get("items"):
                    modes.append("hybrid-core")
            except Exception as exc:  # noqa: BLE001
                logger.warning("剥词重试失败：%s", exc)
    docs = sorted(seen.values(), key=lambda doc: -float(doc.get("score") or 0))
    return docs[: max(4, limit_docs * 2)], "+".join(modes) or "none"


def _take(hits: list[dict], per_doc: int, limit: int) -> list[dict]:
    """每篇最多 per_doc 条 + 全局截断（保证列表里能看到多篇文档的命中）。"""
    kept: list[dict] = []
    used: dict[str, int] = {}
    for hit in hits:
        if used.get(hit["path"], 0) >= per_doc:
            continue
        used[hit["path"]] = used.get(hit["path"], 0) + 1
        kept.append(hit)
        if len(kept) >= limit:
            break
    return kept


def search(q: str, *, limit_docs: int = 12, per_doc: int = 4, limit_hits: int = 16) -> dict:
    """查询 → 命中块。返回 {query, mode, docs, hits, ...}。"""
    started = time.time()
    query = (q or "").strip()
    if not query:
        return {"ok": False, "error": "查询不能为空"}
    if len(query) > 200:
        return {"ok": False, "error": "查询太长（最多 200 字）"}

    tokens = _tokens(query)
    query_vector = None
    if kb_embed.available():
        try:
            query_vector = np.asarray(kb_embed.embed_query(query), dtype=np.float32)
        except Exception as exc:  # 向量链路故障 → 退纯词法
            logger.warning("查询向量生成失败，块级评分退纯词法：%s", exc)

    docs, mode = _recall(query, limit_docs)
    meta_by_path = {item["path"]: item for item in docs}
    rows = kb_block.blocks_for_paths([item["path"] for item in docs]) if docs else []

    # 去中心余弦：块文本普遍短，原始余弦的全局偏移比文档级更严重
    similarity = np.zeros(len(rows), dtype=np.float32)
    vector_rows = [index for index, row in enumerate(rows) if row.get("embed")]
    if query_vector is not None and vector_rows:
        matrix = np.stack([np.frombuffer(rows[index]["embed"], dtype=np.float32) for index in vector_rows])
        center = matrix.mean(axis=0, keepdims=True)
        centered_matrix = matrix - center
        centered_query = query_vector - center.reshape(-1)
        norms = np.linalg.norm(centered_matrix, axis=1) * (np.linalg.norm(centered_query) or 1.0)
        local = np.divide(
            centered_matrix @ centered_query, norms, out=np.zeros(len(vector_rows), dtype=np.float32), where=norms > 0
        )
        similarity[vector_rows] = np.clip(local, 0.0, 1.0)

    scored: list[dict] = []
    for index, row in enumerate(rows):
        lexical, match = _lexical(row["text"], tokens)
        semantic = float(similarity[index]) if len(similarity) else 0.0
        if semantic <= 0.0 and lexical <= 0.0:
            continue
        score = SEMANTIC_WEIGHT * semantic + LEXICAL_WEIGHT * lexical
        if score < (MIN_SEMANTIC_SCORE if lexical <= 0 else MIN_SCORE):
            continue
        item = meta_by_path.get(row["path"], {})
        scored.append(
            {
                "path": row["path"],
                "title": item.get("title") or "",
                "date": item.get("date") or "",
                "category": item.get("category") or "",
                "ord": int(row["ord"]),
                "kind": row["kind"],
                "heading": row["heading"] or "",
                "text": row["text"][:MAX_TEXT],
                "snippet": _snippet(row["text"], tokens),
                "table_id": int(row["table_id"] or 0),
                "score": round(score, 4),
                "semantic": round(semantic, 4),
                "lexical": round(lexical, 4),
                "match": match or "semantic",
            }
        )

    scored.sort(key=lambda hit: (-hit["score"], hit["path"], hit["ord"]))
    kept = _take(scored, per_doc, limit_hits)

    if not kept and query_vector is not None:
        # 文档级召回空掉（长句、纯意译、文章挤占名额）时，直接在全库块上扫一遍语义：
        # 「检索结果连回原文」不该因为文档级召回的门槛而整页空白。
        global_hits = _global_block_hits(query_vector, tokens, limit_hits)
        if global_hits:
            kept = _take(global_hits, per_doc, limit_hits)
            mode = mode + "+global" if mode and mode != "none" else "global"
            for hit in kept:
                item = meta_by_path.get(hit["path"]) or kb_store.get_report(hit["path"]) or {}
                hit["title"] = item.get("title") or ""
                hit["date"] = item.get("date") or ""
                hit["category"] = item.get("category") or ""

    if not kept:
        return {
            "ok": True,
            "query": query,
            "mode": mode,
            "hits": [],
            "docs": [],
            "elapsed_ms": int((time.time() - started) * 1000),
            "empty": True,
        }

    by_path: dict[str, list[dict]] = {}
    for row in rows:
        by_path.setdefault(row["path"], []).append(row)

    # 命中小节标题时，把标题下面紧跟着的内容块一起带出来：卡片上直接能看到
    # 「这一节写了什么」，而不是只看到一个标题。
    for hit in kept:
        if not hit["kind"].startswith("h"):
            continue
        pool = by_path.get(hit["path"]) or kb_block.blocks_for(hit["path"])
        follow = [row for row in pool if row["ord"] > hit["ord"] and not row["kind"].startswith("h")][:2]
        if follow:
            hit["context"] = [{"ord": row["ord"], "text": row["text"][:220]} for row in follow]

    groups: dict[str, dict] = {}
    for hit in kept:
        group = groups.get(hit["path"])
        if group is None:
            meta = meta_by_path.get(hit["path"], {})
            group = {
                "path": hit["path"],
                "title": meta.get("title") or hit.get("title") or "",
                "date": meta.get("date") or hit.get("date") or "",
                "category": meta.get("category") or hit.get("category") or "",
                "doc_score": meta.get("score") or 0,
                "hits": 0,
                "top_score": 0,
                "blocks": len(by_path.get(hit["path"], [])),
            }
            groups[hit["path"]] = group
        group["hits"] += 1
        group["top_score"] = max(group["top_score"], hit["score"])

    doc_groups = sorted(groups.values(), key=lambda group: -group["top_score"])

    return {
        "ok": True,
        "query": query,
        "mode": mode,
        "elapsed_ms": int((time.time() - started) * 1000),
        "docs": doc_groups,
        "hits": kept,
        "candidates": len(scored),
        "empty": False,
    }


def graph_focus(query: str, *, nodes: int = 40) -> dict:
    """查询命中的文档 → 引用这些文档的图谱节点（画布点亮用）。"""
    result = search(query, limit_hits=24)
    paths = [doc["path"] for doc in result.get("docs") or []]
    slugs = kb_graph.slugs_for_paths(paths, limit=nodes)
    return {"ok": True, "query": query, "paths": paths, "nodes": slugs}


def best_blocks(query: str, paths: list[str], *, per_path: int = 1, text_limit: int = 200) -> dict[str, list[dict]]:
    """在指定文档里给提问找最相关的块（问答引用定位用，不重新召回文档）。"""
    query = (query or "").strip()
    paths = [str(item) for item in paths if item]
    if not query or not paths:
        return {}
    rows = kb_block.blocks_for_paths(paths)
    if not rows:
        return {}
    tokens = _tokens(query)
    similarity = np.zeros(len(rows), dtype=np.float32)
    vector_rows = [index for index, row in enumerate(rows) if row.get("embed")]
    if vector_rows and kb_embed.available():
        try:
            query_vector = np.asarray(kb_embed.embed_query(query), dtype=np.float32)
            matrix = np.stack([np.frombuffer(rows[index]["embed"], dtype=np.float32) for index in vector_rows])
            center = matrix.mean(axis=0, keepdims=True)
            centered = matrix - center
            centered_query = query_vector - center.reshape(-1)
            norms = np.linalg.norm(centered, axis=1) * (np.linalg.norm(centered_query) or 1.0)
            local = np.divide(centered @ centered_query, norms,
                              out=np.zeros(len(vector_rows), dtype=np.float32), where=norms > 0)
            similarity[vector_rows] = np.clip(local, 0.0, 1.0)
        except Exception as exc:  # 向量不可用 → 纯词法
            logger.warning("引用块打分退纯词法：%s", exc)
    buckets: dict[str, list[dict]] = {}
    for index, row in enumerate(rows):
        lexical, match = _lexical(row["text"], tokens)
        semantic = float(similarity[index])
        if semantic <= 0 and lexical <= 0:
            continue
        score = SEMANTIC_WEIGHT * semantic + LEXICAL_WEIGHT * lexical
        buckets.setdefault(row["path"], []).append(
            {
                "path": row["path"],
                "ord": int(row["ord"]),
                "kind": row["kind"],
                "heading": row["heading"] or "",
                "text": row["text"][: max(40, int(text_limit))],
                "score": round(score, 4),
                "semantic": round(semantic, 4),
                "lexical": round(lexical, 4),
                "match": match or "semantic",
            }
        )
    by_path: dict[str, list[dict]] = {}
    for row in rows:  # 已是 path, ord 升序
        by_path.setdefault(row["path"], []).append(row)
    for path, items in buckets.items():
        items.sort(key=lambda item: -item["score"])
        kept = items[: max(1, per_path)]
        top = kept[0]
        # 命中的是小节标题时，把标题下面紧接着的内容拼进证据：模型要的是这一节的正文，
        # 不是一句光秃秃的标题。
        if top["kind"].startswith("h"):
            follow = [
                row for row in by_path.get(path, [])
                if row["ord"] > top["ord"] and not row["kind"].startswith("h")
            ][:2]
            if follow:
                joined = (top["text"] + " " + " ".join(row["text"] for row in follow)).strip()
                top["text"] = joined[: max(40, int(text_limit))]
        buckets[path] = kept
    return buckets


def doc_blocks(path: str) -> dict:
    """阅读器用：某篇的元信息 + 全部块。"""
    item = kb_store.get_report(path)
    if item is None:
        return {"ok": False, "error": "报告不存在"}
    blocks = kb_block.blocks_for(path)
    return {
        "ok": True,
        "doc": {
            "path": path,
            "title": item.get("title") or "",
            "date": item.get("date") or "",
            "category": item.get("category") or "",
            "series": item.get("series") or "",
            "url": item.get("url") or "",
            "source_url": item.get("source_url") or "",
        },
        "blocks": blocks,
        "has_blocks": bool(blocks),
    }


def stats() -> dict:
    return {
        "blocks": kb_block.stats(),
        "embed": kb_block.block_embed_stats(config.EMBED_MODEL),
    }
