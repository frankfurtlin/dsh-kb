"""P2：混合检索编排（语义向量 + 词法），以及向量索引的补齐。

- `build_pending()`：给还没有当前模型向量的报告补向量（批量）；
- `search()`：mode=hybrid/auto 时走向量 + 词法混合排序，模型/向量不可用时
  自动降级为纯词法检索（行为与 P1 一致，接口不报错）。
"""

from __future__ import annotations

import logging

from app import config
from app.services import kb_embed, kb_store

logger = logging.getLogger("dsh-kb.search")


def build_pending(limit: int | None = None) -> dict:
    model = config.EMBED_MODEL
    if not kb_embed.available():
        return {"ok": False, "error": kb_embed.status().get("error") or "embedding 不可用", "embedded": 0}
    items = kb_store.next_pending_embedding(limit or config.EMBED_BATCH, model=model)
    if not items:
        return {"ok": True, "embedded": 0, **kb_store.embed_stats(model)}
    texts = [kb_embed.document_text(item) for item in items]
    vectors = kb_embed.embed_texts(texts)
    for item, vector in zip(items, vectors):
        kb_store.set_embedding(item["path"], vector, model)
    stats = kb_store.embed_stats(model)
    logger.info("向量补齐 %s 篇：%s/%s", len(items), stats["embedded"], stats["total"])
    return {"ok": True, "embedded": len(items), **stats}


def build_pending_nodes(limit: int | None = None) -> dict:
    """给 wiki 页补向量（让 wiki 页也能进混合检索）。"""
    model = config.EMBED_MODEL
    if not kb_embed.available():
        return {"ok": False, "embedded": 0}
    items = kb_store.next_pending_node_embedding(limit or config.EMBED_BATCH, model=model)
    if not items:
        return {"ok": True, "embedded": 0, **kb_store.node_embed_stats(model)}
    vectors = kb_embed.embed_texts([kb_embed.node_document_text(item) for item in items])
    for item, vector in zip(items, vectors):
        kb_store.set_node_embedding(item["slug"], vector, model)
    stats = kb_store.node_embed_stats(model)
    logger.info("图谱节点向量补齐 %s 页：%s/%s", len(items), stats["embedded"], stats["total"])
    return {"ok": True, "embedded": len(items), **stats}


def build_pending_articles(limit: int | None = None) -> dict:
    """给 LLM Wiki 文章补向量（让文章也能进混合检索与问答引用）。"""
    model = config.EMBED_MODEL
    if not kb_embed.available():
        return {"ok": False, "embedded": 0}
    items = kb_store.next_pending_article_embedding(limit or config.EMBED_BATCH, model=model)
    if not items:
        return {"ok": True, "embedded": 0, **kb_store.article_embed_stats(model)}
    vectors = kb_embed.embed_texts([kb_embed.article_document_text(item) for item in items])
    for item, vector in zip(items, vectors):
        kb_store.set_article_embedding(item["slug"], vector, model)
    stats = kb_store.article_embed_stats(model)
    logger.info("文章向量补齐 %s 篇：%s/%s", len(items), stats["embedded"], stats["total"])
    return {"ok": True, "embedded": len(items), **stats}


FILTER_FIELDS = ("category", "series", "date_from", "date_to", "view", "tag", "channel", "credibility")


def normalize_scope(scope: str) -> str:
    """范围规范化：未知值回退 all（问答与块证据共用同一口径）。"""
    return kb_store.normalize_scope(scope)


def normalize_filters(filters) -> dict:
    """把筛选对象 / dict 归一成「真正生效的筛选」：空值与 view=all 不算。"""
    if filters is None:
        return {}
    if hasattr(filters, "model_dump"):
        data = filters.model_dump()
    elif isinstance(filters, dict):
        data = filters
    else:
        data = {field: getattr(filters, field, "") for field in FILTER_FIELDS}
    active: dict[str, str] = {}
    for field in FILTER_FIELDS:
        value = data.get(field)
        if value is None:
            continue
        value = str(value).strip()
        if not value:
            continue
        if field == "view":
            value = value.lower()
            if value == "all":
                continue
        active[field] = value
    return active


def search(
    q: str,
    *,
    category: str = "",
    series: str = "",
    date_from: str = "",
    date_to: str = "",
    view: str = "all",
    tag: str = "",
    channel: str = "",
    credibility: str = "",
    scope: str = "all",
    sort: str = "",
    offset: int = 0,
    limit: int = 20,
    mode: str = "auto",
    include_nodes: bool | None = None,
    include_articles: bool | None = None,
    include_reports: bool | None = None,
    semantic_weight: float | None = None,
) -> dict:
    keyword = (q or "").strip()
    requested = (mode or "auto").strip().lower()
    if requested not in ("auto", "hybrid", "lexical", "semantic"):
        requested = "auto"
    scope_value = normalize_scope(scope)
    # current 在检索层等价于「按当前筛选看报告」；范围本身由问答装配层保留。
    kind_scope = "reports" if scope_value == "current" else scope_value
    explicit = scope_value != "all"
    # 报告以外的候选（图谱页 / LLM Wiki 文章）默认按旧行为参与，但可显式关掉：
    # 追溯页只要报告（块索引只建在报告上），问答则要文章来做跨报告综述。
    allow_extra = not any((category, series, date_from, date_to, tag, channel, credibility)) and view == "all"
    if explicit:
        want_reports = kind_scope == "reports"
        want_nodes = kind_scope == "graph"
        want_articles = kind_scope == "wiki"
        if include_reports is False:
            want_reports = False
        if include_nodes is False:
            want_nodes = False
        if include_articles is False:
            want_articles = False
    else:
        want_reports = True if include_reports is None else bool(include_reports)
        want_nodes = allow_extra if include_nodes is None else (bool(include_nodes) and allow_extra)
        want_articles = (
            allow_extra if include_articles is None else (bool(include_articles) and allow_extra)
        )

    def list_reports(offset_: int, limit_: int) -> tuple[list[dict], int]:
        items, total = kb_store.list_reports(
            q=keyword,
            category=category,
            series=series,
            date_from=date_from,
            date_to=date_to,
            view=view,
            tag=tag,
            channel=channel,
            credibility=credibility,
            sort=sort or "date_desc",
            offset=offset_,
            limit=limit_,
        )
        return items, total

    def lexical_fallback() -> dict:
        # 旧默认（all 且没显式 include_*）即使没有向量也只看报告；
        # 一旦调用方显式指定范围/开关，就按 kinds 拼词法结果。
        kind_respecting = explicit or any(
            flag is not None for flag in (include_nodes, include_articles, include_reports)
        )
        if not kind_respecting:
            items, total = list_reports(offset, limit)
            return {"mode": "lexical", "items": items, "total": total}
        want = [
            ("report", want_reports),
            ("article", want_articles),
            ("node", want_nodes),
        ]
        kinds = [kind for kind, enabled in want if enabled]
        if not kinds:
            return {"mode": "lexical", "items": [], "total": 0}
        if len(kinds) == 1:
            if kinds[0] == "report":
                items, total = list_reports(offset, limit)
            elif kinds[0] == "article":
                items, total = kb_store.lexical_article_search(
                    keyword, offset=offset, limit=limit
                )
            else:
                items, total = kb_store.lexical_node_search(keyword, offset=offset, limit=limit)
            return {"mode": "lexical", "items": items, "total": total}
        # 多类型合并：先各取满一页，再按分数截断；报告没有词法分时用 match 近似。
        fetch = max(1, int(limit) + max(0, int(offset)))
        pooled: list[tuple[float, dict]] = []
        total = 0
        if want_reports:
            items, count = list_reports(0, fetch)
            total += count
            pooled.extend(
                ((1.0 if item.get("match") == "title" else 0.55), item) for item in items
            )
        if want_articles:
            items, count = kb_store.lexical_article_search(keyword, offset=0, limit=fetch)
            total += count
            pooled.extend((float(item.get("score") or 0), item) for item in items)
        if want_nodes:
            items, count = kb_store.lexical_node_search(keyword, offset=0, limit=fetch)
            total += count
            pooled.extend((float(item.get("score") or 0), item) for item in items)
        pooled.sort(key=lambda entry: (-entry[0], entry[1].get("title") or ""))
        items = [item for _, item in pooled[max(0, int(offset)) : max(0, int(offset)) + int(limit)]]
        return {"mode": "lexical", "items": items, "total": total}

    use_hybrid = requested in ("auto", "hybrid", "semantic") and bool(keyword) and kb_embed.available()
    if use_hybrid:
        passed_mode = "semantic" if requested == "semantic" else "hybrid"
        weight = None
        if semantic_weight is not None:
            try:
                weight = max(0.0, min(1.0, float(semantic_weight)))
            except (TypeError, ValueError):
                weight = None
        passed_semantic = weight if weight is not None else config.HYBRID_WEIGHT_SEMANTIC
        passed_lexical = (
            max(0.0, 1.0 - weight) if weight is not None else config.HYBRID_WEIGHT_LEXICAL
        )
        try:
            query_vector = kb_embed.embed_query(keyword)
            items, total = kb_store.hybrid_search(
                keyword,
                query_vector=query_vector,
                model=config.EMBED_MODEL,
                category=category,
                series=series,
                date_from=date_from,
                date_to=date_to,
                view=view,
                tag=tag,
                channel=channel,
                credibility=credibility,
                offset=offset,
                limit=limit,
                semantic_weight=passed_semantic,
                lexical_weight=passed_lexical,
                include_reports=want_reports,
                include_nodes=want_nodes,
                include_articles=want_articles,
                ppr_weight=config.HYBRID_WEIGHT_PPR,
                mode=passed_mode,
            )
        except Exception as exc:  # 语义链路故障不影响可用性
            logger.warning("混合检索失败，降级为词法检索：%s", exc)
        else:
            # 显式 wiki/graph 范围：向量没补齐时退回对应正文的词法匹配。
            if kind_scope in ("wiki", "graph") and not items:
                fallback = lexical_fallback()
                if fallback["items"]:
                    return fallback
            # semantic 模式下"0 条"是有效结果；hybrid 空结果先退回词法兜底。
            if requested == "semantic":
                return {"mode": "semantic", "items": items, "total": total}
            if items or total == 0:
                return {"mode": passed_mode, "items": items, "total": total}
    return lexical_fallback()
