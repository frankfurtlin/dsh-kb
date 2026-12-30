"""P3：RAG 问答 —— 语义检索取证据，让模型只依据这些报告回答并标注出处。

流程：
1. 用混合检索（语义 + 词法）取 top 报告；
2. 每篇取 AI 摘要 + 正文前 1200 字拼成上下文；
3. 让模型输出 `{"answer": "..."}`，答案里带 [n] 引用；
4. 返回 answer + citations（n/标题/路径/日期/分类）+ related（其余相关报告）。

模型未配置或调用失败时返回结构化错误，前端提示，不影响检索功能。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re

from app.services import kb_ai, kb_qa, kb_search, kb_store, kb_trace

logger = logging.getLogger("dsh-kb.ask")

_MAX_CITATIONS = 6
_CONTEXT_CHARS = 1000
_EXCERPT_CHARS = 700  # 命中段落喂给模型的长度上限（比 1000 字开头更准）
_MAX_QUESTION = kb_qa.MAX_QUESTION_LEN

_SYSTEM = (
    "你是个人知识库的问答助手。只依据用户提供的报告片段回答问题，不要引入片段之外的事实。"
    "回答用中文、分点（3-6 点），每条结论末尾用 [n] 标注来源编号；"
    "如果不同片段对同一件事给出矛盾说法，必须把双方都列出来并标清来源编号，不要只挑一边；"
    "如果片段给出的是 Wiki 当前事实/冲突/未决问题，优先采用当前事实并转述冲突或缺口，"
    "未决问题要明确说「目前未解决」；"
    "如果片段不足以回答，就直接说明缺少哪些信息。"
    "只输出一个 JSON 对象：{\"answer\": \"...\"}，不要输出其他文字。"
)


def _active_filters(filters) -> dict:
    """筛选归一复用 kb_search 的口径（空值与 view=all 不算）。"""
    return kb_search.normalize_filters(filters)


def _search_options(scope: str, active: dict) -> dict:
    """问答范围 → kb_search.search 参数；只有 current 才带筛选。"""
    if scope == "current":
        return {"scope": "reports", "view": "all", **active}
    return {"scope": scope}


def _assembly(
    scope: str, mode: str, candidate_total: int, citations: list[dict], active: dict
) -> dict:
    """证据装配骨架：检索总量、实际引用、截断量、各来源类型计数与生效筛选。"""
    kinds = {"report": 0, "article": 0, "node": 0}
    for citation in citations:
        if not isinstance(citation, dict):
            continue
        kind = citation.get("kind") or "report"
        if kind in kinds:
            kinds[kind] += 1
    included = len(citations)
    return {
        "scope": scope,
        "mode": mode,
        "candidate_total": int(candidate_total or 0),
        "included": included,
        "omitted": max(0, int(candidate_total or 0) - included),
        "kinds": kinds,
        "stale": sum(1 for citation in citations if citation.get("stale")),
        "filters": active if scope == "current" else {},
    }


def _public_assembly(prepared: dict, scope: str, filters) -> dict:
    """取 _prepare 的装配信息；旧测试若替换了 _prepare，也补一份可见骨架。"""
    assembly = prepared.get("assembly")
    if isinstance(assembly, dict):
        return assembly
    citations = prepared.get("citations") or []
    return _assembly(
        kb_search.normalize_scope(scope),
        str(prepared.get("mode") or ""),
        len(citations),
        citations,
        _active_filters(filters),
    )


def _block_recall_items(question: str, limit: int) -> list[dict]:
    """长句提问在文档级两路都召不回时的兜底：用块级召回反查报告。

    文档级混合检索要求「每个词都在标题或正文里出现」，一句自然语言常常一个词都不
    命中；块级召回带二字组兜底，能把「换手率中位数是多少」这种问法落到具体的块上。
    """
    result = kb_trace.search(question, limit_docs=limit, per_doc=1, limit_hits=limit)
    items: list[dict] = []
    for doc in result.get("docs") or []:
        item = kb_store.get_report(str(doc.get("path") or "")) or {}
        if not item:
            continue
        item.setdefault("title", doc.get("title") or "")
        item.setdefault("path", doc.get("path") or "")
        item.setdefault("date", doc.get("date") or "")
        item.setdefault("category", doc.get("category") or "")
        item["score"] = doc.get("top_score") or 0
        items.append(item)
    return items[:limit]


def _pick_pool(
    text: str,
    result: dict,
    *,
    scope: str = "all",
    search_kwargs: dict | None = None,
    allow_block: bool = True,
) -> tuple[list[dict], str, int]:
    """拿候选池：先语义、再混合、最后块级反查。返回 (pool, mode, 检索 total)。"""
    options = dict(search_kwargs or {})
    total = int(result.get("total") or 0)
    if not result.get("items"):
        result = kb_search.search(
            text, limit=max(_MAX_CITATIONS, 10), offset=0, mode="hybrid", **options
        )
        total = int(result.get("total") or 0)
    pool, mode = result.get("items") or [], result.get("mode") or ""
    if not pool and allow_block:
        pool = _block_recall_items(text, _MAX_CITATIONS)
        if pool:
            mode = "block"
            total = len(pool)
    return pool, mode, total


def _with_article(items: list[dict], pool: list[dict]) -> list[dict]:
    """综述文章通常比单篇报告更适合回答跨报告问题：池子里有就保底留一个位置。"""
    if any(item.get("kind") == "article" for item in items):
        return items
    best = next((item for item in pool if item.get("kind") == "article"), None)
    if best is None:
        return items
    return items[:_MAX_CITATIONS - 1] + [best]


def _wiki_block(number: int, item: dict) -> tuple[dict, str]:
    """LLM Wiki 文章 → (citation, 提示词片段)。"""
    article = kb_store.wiki_article_detail(item["slug"]) or {}
    overview = item.get("summary") or article.get("overview") or ""
    body = (article.get("body_md") or "").replace("---", " ")
    citation = {
        "n": number,
        "title": item["title"],
        "path": item["path"],
        "url": item["url"],
        "date": item.get("date") or "",
        "category": "LLM Wiki · 文章",
        "score": item.get("score") or item.get("semantic_score") or 0,
        "kind": "article",
        "stale": bool(article) and article.get("state") != "live",
    }
    extra = []
    try:
        from app.services import kb_wiki

        active = kb_wiki.current_picture(item["slug"], limit=6)
        if active:
            extra.append("当前事实：" + "；".join(active[:6]))
        open_conflicts = kb_wiki.list_conflicts(
            article_slug=item["slug"], statuses=("open",), limit=5
        )
        if open_conflicts:
            extra.append(
                "未解决冲突：" + "；".join(
                    f"{c.get('topic')}: {c.get('claim_a')} ↔ {c.get('claim_b')}"
                    for c in open_conflicts
                )
            )
        open_questions = kb_wiki.list_questions(
            article_slug=item["slug"], statuses=("open", "unresolvable"), limit=5
        )
        if open_questions:
            extra.append(
                "未决问题：" + "；".join(str(q.get("question") or "") for q in open_questions)
            )
    except Exception:  # noqa: BLE001 - 问答降级时仍可按正文回答
        pass
    block = (
        f"[{number}] 《{item['title']}》（LLM Wiki 综述，{item.get('source_count', 0)} 篇来源）\n"
        f"总览：{overview}\n正文节选：{body[:1200]}"
        + ("\n" + "\n".join(extra) if extra else "")
    )
    return citation, block


def _node_block(number: int, item: dict) -> tuple[dict, str]:
    """图谱节点 → (citation, 提示词片段)。"""
    citation = {
        "n": number,
        "title": item["title"],
        "path": item["path"],
        "url": item["url"],
        "date": "",
        "category": f"图谱 · {item.get('entity_type') or 'entity'}",
        "score": item.get("score") or item.get("semantic_score") or 0,
        "kind": "node",
    }
    block = (
        f"[{number}] 《{item['title']}》（Wiki 页，{item.get('report_count', 0)} 篇报告提及）\n"
        f"页摘要：{item.get('summary') or ''}"
    )
    return citation, block


def _report_block(number: int, item: dict, block_map: dict) -> tuple[dict, str]:
    """报告 → (citation, 提示词片段)：优先用命中的原文块，退回 preview。"""
    detail = kb_store.get_report(item["path"]) or {}
    summary = item.get("summary_ai") or item.get("summary") or ""
    hit = (block_map.get(str(item.get("path") or "")) or [None])[0]
    if hit and (hit.get("text") or "").strip():
        where = f"（{hit['heading']}）" if hit.get("heading") else ""
        excerpt = f"命中段落{where}：{hit['text']}"
    else:
        excerpt = (detail.get("preview") or "")[:_CONTEXT_CHARS] or (item.get("snippet") or "")
    citation = {
        "n": number,
        "title": item["title"],
        "path": item["path"],
        "url": f"reports/{item['path']}",
        "date": item.get("date", ""),
        "category": item.get("category", ""),
        "score": item.get("score") or item.get("semantic_score") or 0,
        "kind": "report",
    }
    block = (
        f"[{number}] 《{item['title']}》（{item.get('date', '')}，{item.get('category', '')}）\n"
        f"摘要：{summary}\n{excerpt}"
    )
    return citation, block


def _related(items: list[dict]) -> list[dict]:
    """右侧「相关」列表：前 5 条，报告与图谱节点的 url 口径不同。"""
    return [
        {
            "title": item["title"],
            "path": item["path"],
            "url": item.get("url") if item.get("kind") == "node" else f"reports/{item['path']}",
            "date": item.get("date", ""),
            "category": (
                f"图谱 · {item.get('entity_type')}"
                if item.get("kind") == "node"
                else item.get("category", "")
            ),
            "summary": item.get("summary_ai") or item.get("summary") or "",
            "kind": item.get("kind", "report"),
        }
        for item in items[:5]
    ]


def _prepare(
    question: str,
    *,
    limit: int = _MAX_CITATIONS,
    context_chars: int = _CONTEXT_CHARS,
    scope: str = "all",
    filters=None,
) -> dict:
    """检索证据并拼出模型提示词；返回 {ok} 或 {ok:True, prompt, citations, related, mode, assembly}。"""
    scope_value = kb_search.normalize_scope(scope)
    active = _active_filters(filters)
    text = (question or "").strip()
    if not text:
        return {"ok": False, "error": "问题不能为空"}
    if not kb_ai.is_configured():
        return {"ok": False, "error": "AI 未配置：缺少 DSH AI 桥密钥（server/.ai-secret）"}
    kb_store.sync()
    # P0-1 之后 hybrid 模式要求词法命中，而自然语言提问往往一个词都不命中；
    # RAG 需要「宁可放宽召回、让模型判断相关性」，所以先用语义召回，再用混合兜底。
    options = _search_options(scope_value, active)
    seed = kb_search.search(
        text, limit=max(_MAX_CITATIONS, 10), offset=0, mode="semantic", **options
    )
    allow_block = scope_value in ("all", "reports") or (scope_value == "current" and not active)
    pool, mode, candidate_total = _pick_pool(
        text, seed, scope=scope_value, search_kwargs=options, allow_block=allow_block
    )
    items = (
        _with_article(pool[:_MAX_CITATIONS], pool)
        if scope_value == "all"
        else pool[:_MAX_CITATIONS]
    )
    if not items:
        return {
            "ok": True,
            "empty": True,
            "answer": "知识库里暂时没有检索到与这个问题相关的报告。",
            "citations": [],
            "related": [],
            "mode": mode,
            "assembly": _assembly(scope_value, mode, candidate_total, [], active),
        }

    # 先给每篇定位「最相关的那一块」：拿回答题的是这一节的原文，而不是每篇开头
    # 那 1000 字（市场报告的关键结论多在中后段小节，只喂开头会导致「片段里没有」）。
    report_paths = [
        str(item.get("path") or "")
        for item in items
        if item.get("kind") not in ("article", "node")
    ]
    try:
        block_map = kb_trace.best_blocks(text, report_paths, text_limit=_EXCERPT_CHARS)
    except Exception as exc:  # noqa: BLE001 —— 定位是增强项，失败退回 preview
        logger.warning("提问块定位失败：%s", exc)
        block_map = {}

    citations: list[dict] = []
    blocks: list[str] = []
    for number, item in enumerate(items, 1):
        kind = item.get("kind")
        if kind == "article":
            citation, block = _wiki_block(number, item)
        elif kind == "node":
            citation, block = _node_block(number, item)
        else:
            citation, block = _report_block(number, item, block_map)
        citations.append(citation)
        blocks.append(block)

    summaries = {
        str(it.get("path") or ""): str(
            it.get("summary_ai") or it.get("summary") or it.get("overview") or ""
        )[:180]
        for it in items
    }
    for cite in citations:
        cite["summary"] = summaries.get(str(cite.get("path") or ""), "")

    # 引用下沉到块：答案里的 [n] 不只是「出自哪篇」，而是「出自那篇的第几块」。
    for cite in citations:
        hit = (block_map.get(str(cite.get("path") or "")) or [None])[0]
        if hit:
            cite["block"] = hit

    prompt = (
        "报告片段：\n\n" + "\n\n".join(blocks) + f"\n\n用户问题：{text}\n\n"
        f"请依据以上片段回答（最多 {_MAX_CITATIONS} 个来源），只输出 JSON。"
    )
    return {
        "ok": True,
        "prompt": prompt,
        "citations": citations,
        "related": _related(items),
        "mode": mode,
        "assembly": _assembly(scope_value, mode, candidate_total, citations, active),
    }


_SCOPE_LABELS = {
    "all": "全部知识",
    "reports": "仅报告",
    "wiki": "仅 Wiki",
    "graph": "仅图谱",
    "current": "当前筛选",
}
_SOURCE_LABELS = {"cache": "自动查询缓存", "qa_card": "问答卡"}


def _clean_session(session_id) -> str:
    return str(session_id or "").strip()[:80]


def _question_error(question) -> str:
    if len(str(question or "").strip()) > kb_qa.MAX_QUESTION_LEN:
        return f"问题过长：最多 {kb_qa.MAX_QUESTION_LEN} 字"
    return ""


def _clean_replace_turn_id(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        turn_id = int(value)
    except (TypeError, ValueError):
        return None
    return turn_id if 0 < turn_id <= 2**63 - 1 else None


def _sync_before_cache() -> None:
    """缓存查找前强制同步磁盘，避免旧的扫描 TTL 让新报告先命中旧缓存。"""
    try:
        kb_store.sync(force=True)
    except Exception as exc:  # noqa: BLE001 - 同步失败不拦问答
        logger.warning("问答前同步索引失败：%s", exc)


def _recent_history(session_id: str, replace_turn_id: int | None = None) -> list[dict]:
    """最近 3 轮上下文；替换某轮时只取它之前的轮次，不混入后续对话。"""
    if not session_id:
        return []
    try:
        if replace_turn_id is not None:
            return kb_store.qa_turns_before(session_id, replace_turn_id, limit=3)
        return kb_store.qa_turns(session_id, limit=3)
    except Exception as exc:  # noqa: BLE001 - 读历史失败按无历史处理
        logger.warning("读取问答历史失败：%s", exc)
        return []


def qa_cache_key(question: str, scope: str = "all", filters=None) -> str:
    """问答卡 / 查询缓存的键：归一问题 + 范围 + 生效筛选。"""
    normalized = re.sub(r"\s+", " ", str(question or "").strip()).lower()
    payload = {
        "q": normalized,
        "scope": kb_search.normalize_scope(scope),
        "filters": _active_filters(filters),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def _citation_check(answer_text: str, citation_count: int) -> dict:
    """从最终答案里的 [n] 计算引用校验；invalid = 不在 1..len(citations) 的编号。"""
    return kb_qa.citation_check(answer_text, citation_count)


def _step_question(scope: str, active: dict, history_len: int = 0) -> dict:
    filters = "、".join(f"{key}={value}" for key, value in (active or {}).items()) or "无"
    follow = f"是（注入 {history_len} 轮历史）" if history_len else "否"
    return {
        "label": "问题解析",
        "detail": f"范围：{_SCOPE_LABELS.get(scope, scope)}；筛选：{filters}；追问：{follow}",
    }


def _step_search(mode: str, candidate_total: int) -> dict:
    return {
        "label": "证据检索",
        "detail": f"模式：{mode or '未检索'}；候选：{int(candidate_total or 0)} 条",
    }


def _step_assembly(assembly: dict) -> dict:
    data = assembly if isinstance(assembly, dict) else {}
    kinds = data.get("kinds") if isinstance(data.get("kinds"), dict) else {}
    return {
        "label": "证据装配",
        "detail": (
            f"纳入 {kb_qa.safe_count(data.get('included'))} 条；"
            f"未纳入 {kb_qa.safe_count(data.get('omitted'))} 条；"
            f"过期 {kb_qa.safe_count(data.get('stale'))} 条；来源：报告 "
            f"{kb_qa.safe_count(kinds.get('report'))} / "
            f"Wiki {kb_qa.safe_count(kinds.get('article'))} / 图谱 "
            f"{kb_qa.safe_count(kinds.get('node'))}"
        ),
    }


def _step_citation(check: dict, *, empty: bool = False, source: str = "model") -> dict:
    cited = check.get("cited") or []
    invalid = check.get("invalid") or []
    cited_text = "、".join(f"[{n}]" for n in cited) if cited else "无"
    invalid_text = "、".join(f"[{n}]" for n in invalid) if invalid else "无"
    parts = [f"引用编号：{cited_text}", f"越界：{invalid_text}"]
    if empty:
        detail = "证据不足，未生成结论；" + "；".join(parts)
    else:
        if not cited:
            parts.append("无引用提示：答案未标注 [n] 出处")
        elif invalid:
            parts.append("越界引用提示：部分编号超出证据范围")
        detail = "；".join(parts)
    if source in ("cache", "qa_card"):
        detail += f"；命中{_SOURCE_LABELS.get(source, source)}（未调用模型）"
    return {"label": "引用校验", "detail": detail}


def _trace(
    scope: str,
    active: dict,
    history_len: int,
    assembly: dict,
    check: dict,
    *,
    empty: bool = False,
    source: str = "model",
) -> dict:
    data = assembly if isinstance(assembly, dict) else {}
    steps = [
        _step_question(scope, active, history_len),
        _step_search(data.get("mode") or "", data.get("candidate_total") or 0),
        _step_assembly(data),
        _step_citation(check, empty=empty, source=source),
    ]
    return {
        "steps": steps,
        "source": source,
        "citation_check": check,
        "empty": bool(empty),
        "empty_reason": "no_evidence" if empty else "",
    }


def _pending_trace(scope: str, active: dict, history_len: int, assembly: dict) -> dict:
    """流式 citations 事件先带前 3 步；done 事件再补完整引用校验。"""
    data = assembly if isinstance(assembly, dict) else {}
    return {
        "steps": [
            _step_question(scope, active, history_len),
            _step_search(data.get("mode") or "", data.get("candidate_total") or 0),
            _step_assembly(data),
        ],
        "source": "model",
        "citation_check": {"cited": [], "invalid": []},
        "empty": False,
        "empty_reason": "",
    }


def _history_prompt(history: list[dict]) -> str:
    """把最近几轮问答拼进提示词：只用于指代消解，不作事实依据。"""
    if not history:
        return ""
    lines = ["", "", "此前对话（只作指代消解，事实仍以本轮片段为准）："]
    for index, turn in enumerate(history, 1):
        question = str(turn.get("question") or "").strip()[:200]
        answer = re.sub(r"\s+", " ", str(turn.get("answer") or "")).strip()[:700]
        lines.append(f"第 {index} 轮 问：{question}")
        lines.append(f"答：{answer}")
    return "\n".join(lines)


def _with_history(prompt: str, history: list[dict]) -> str:
    extra = _history_prompt(history)
    return f"{prompt}{extra}" if extra else prompt


def _lookup_cache(question: str, scope: str, active: dict):
    """查问答卡 / 自动缓存：FAQ 优先；要求知识指纹与当前一致。"""
    try:
        stamp = kb_store.qa_cache_stamp(active)
    except Exception as exc:  # noqa: BLE001 - 指纹失败不缓存即可
        logger.warning("知识指纹计算失败，跳过缓存：%s", exc)
        return None
    if not stamp:
        return None
    key = qa_cache_key(question, scope, active)
    for kind, source in (("faq", "qa_card"), ("cache", "cache")):
        try:
            card = kb_store.qa_card_lookup(kind, key)
        except Exception as exc:  # noqa: BLE001 - 卡片读失败退回模型
            logger.warning("读取问答卡失败：%s", exc)
            continue
        if not card or (card.get("stamp") or "") != stamp:
            continue
        try:
            kb_store.bump_qa_card_hit(int(card["id"]))
        except Exception:  # noqa: BLE001 - 命中计数失败不影响回答
            pass
        return card, source, stamp
    return None


def _cached_result(card: dict, source: str) -> dict:
    sanitized = kb_qa.sanitize_cached_card(card)
    citations = sanitized["citations"]
    answer_text = sanitized["answer"]
    assembly = sanitized["assembly"]
    check = sanitized["citation_check"]
    scope = sanitized["scope"]
    active = sanitized["filters"]
    steps = [
        _step_question(scope, active, 0),
        {
            "label": "证据检索",
            "detail": (
                f"命中{_SOURCE_LABELS.get(source, source)}（知识指纹一致）；"
                "未检索、未调用模型"
            ),
        },
        _step_assembly(assembly),
        _step_citation(check, source=source),
    ]
    trace = {
        "steps": steps,
        "source": source,
        "citation_check": check,
        "empty": False,
        "empty_reason": "",
    }
    return {
        "ok": True,
        "answer": answer_text,
        "citations": citations,
        "related": [],
        "mode": str(assembly.get("mode") or ("cache" if source == "cache" else "qa_card")),
        "assembly": assembly,
        # 缓存 / 问答卡命中没有调用模型，model 必须为空而不是当前配置的模型名。
        "model": "",
        "citation_check": check,
        "trace": trace,
        "cached": True,
        "cache_kind": source,
        "empty": False,
        "empty_reason": "",
    }


def _finish_turn(
    *,
    session_id: str,
    question: str,
    answer_text: str,
    scope: str,
    filters,
    citations: list,
    assembly: dict,
    trace: dict,
    check: dict,
    model: str,
    cached: bool,
    cache_kind: str,
    mode: str,
    empty: bool,
    replace_turn_id: int | None = None,
):
    """保存轮次（有 session_id 才保存）并写 qa_ask 审计；返回 turn_id。"""
    turn_id = None
    replaced = False
    if session_id:
        fields = {
            "scope": scope,
            "filters": _active_filters(filters),
            "citations": citations,
            "assembly": assembly,
            "trace": trace,
            "citation_check": check,
            "model": model,
            "cached": cached,
            "cache_kind": cache_kind,
        }
        replace_id = _clean_replace_turn_id(replace_turn_id)
        if replace_id is not None:
            try:
                if kb_store.update_qa_turn(
                    replace_id, session_id, question, answer_text, **fields
                ):
                    turn_id = replace_id
                    replaced = True
            except Exception as exc:  # noqa: BLE001 - 替换失败退回新增
                logger.warning("替换问答轮次失败：%s", exc)
        if turn_id is None:
            try:
                turn_id = kb_store.save_qa_turn(
                    session_id, question, answer_text, **fields
                )
            except Exception as exc:  # noqa: BLE001 - 保存失败不拦回答
                logger.warning("保存问答轮次失败：%s", exc)
                turn_id = None
    try:
        kb_store.record_event(
            "",
            "qa_ask",
            {
                "question": str(question or "")[:160],
                "scope": scope,
                "mode": mode or "",
                "citations": len(citations or []),
                "cached": bool(cached),
                "cache_kind": cache_kind or "",
                "turn_id": turn_id,
                "empty": bool(empty),
                "replaced": bool(replaced),
            },
            model=model or "",
        )
    except Exception as exc:  # noqa: BLE001 - 审计失败不拦回答
        logger.warning("记录问答审计失败：%s", exc)
    return turn_id


def _save_cache_card(
    question: str,
    scope: str,
    filters,
    answer_text: str,
    citations: list,
    assembly: dict,
    trace: dict,
    check: dict,
    stamp: str,
) -> None:
    """模型答案成功后写入 / 更新自动查询缓存（kind='cache'，不覆盖 FAQ）。

    `stamp` 必须是检索完成、模型开始生成前抓取的知识指纹。生成期间知识若变化，
    这份基于旧证据的答案会带着旧指纹写入，下一次查询因指纹不匹配而自动失效。
    """
    try:
        if not stamp:
            return
        active = _active_filters(filters)
        current = kb_store.qa_cache_stamp(active)
        if not current or current != stamp:
            # 生成期间知识变了：这份基于旧证据的答案不能写入任何指纹，否则会留下
            # 永远命中不了的缓存行；跳过而不是带旧 stamp 落库。
            logger.info("生成期间知识指纹已变化，跳过写入查询缓存")
            return
        kb_store.save_qa_card(
            "cache",
            qa_cache_key(question, scope, filters),
            question,
            answer_text,
            scope=scope,
            filters=_active_filters(filters),
            citations=citations,
            assembly=assembly,
            trace=trace,
            citation_check=check,
            stamp=stamp,
        )
        try:
            kb_store.prune_qa_cache()
        except Exception as exc:  # noqa: BLE001 - 清理失败不影响回答
            logger.warning("清理过期查询缓存失败：%s", exc)
    except Exception as exc:  # noqa: BLE001 - 缓存写入失败不拦回答
        logger.warning("写入查询缓存失败：%s", exc)


def _empty_result(
    question: str,
    prepared: dict,
    *,
    scope: str,
    active: dict,
    filters,
    history_len: int,
    session_id: str,
    replace_turn_id: int | None = None,
) -> dict:
    answer_text = str(
        prepared.get("answer") or "知识库里暂时没有检索到与这个问题相关的报告。"
    ).strip()
    citations = prepared.get("citations") or []
    if not isinstance(citations, list):
        citations = []
    assembly = _public_assembly(prepared, scope, filters)
    check = _citation_check(answer_text, len(citations))
    trace = _trace(scope, active, history_len, assembly, check, empty=True, source="empty")
    mode = str(prepared.get("mode") or assembly.get("mode") or "")
    # 空证据路径没有调用模型，不把当前配置的模型名写进轮次。
    model_label = ""
    turn_id = _finish_turn(
        session_id=session_id,
        question=question,
        answer_text=answer_text,
        scope=scope,
        filters=filters,
        citations=citations,
        assembly=assembly,
        trace=trace,
        check=check,
        model=model_label,
        cached=False,
        cache_kind="",
        mode=mode,
        empty=True,
        replace_turn_id=replace_turn_id,
    )
    return {
        "ok": True,
        "empty": True,
        "answer": answer_text,
        "citations": citations,
        "related": prepared.get("related") or [],
        "mode": mode,
        "assembly": assembly,
        "trace": trace,
        "citation_check": check,
        "turn_id": turn_id,
        "cached": False,
        "cache_kind": "",
        "session_id": session_id,
        "empty_reason": "no_evidence",
    }


def answer(
    question: str,
    *,
    limit: int = _MAX_CITATIONS,
    scope: str = "all",
    filters=None,
    session_id: str = "",
    refresh: bool = False,
    replace_turn_id: int | None = None,
) -> dict:
    """一次性问答：返回完整答案、引用、检索轨迹与引用校验。"""
    question_error = _question_error(question)
    if question_error:
        return {"ok": False, "error": question_error}
    scope_value = kb_search.normalize_scope(scope)
    sid = _clean_session(session_id)
    active = _active_filters(filters)
    replace_id = _clean_replace_turn_id(replace_turn_id)
    _sync_before_cache()
    history = _recent_history(sid, replace_id)
    cached = (
        _lookup_cache(question, scope_value, active)
        if (sid and not refresh and not history)
        else None
    )
    if cached:
        card, source, _stamp = cached
        result = _cached_result(card, source)
        turn_id = _finish_turn(
            session_id=sid,
            question=question,
            answer_text=result["answer"],
            scope=scope_value,
            filters=filters,
            citations=result["citations"],
            assembly=result["assembly"],
            trace=result["trace"],
            check=result["citation_check"],
            model=result["model"],
            cached=True,
            cache_kind=source,
            mode=result["mode"],
            empty=False,
            replace_turn_id=replace_id,
        )
        return {**result, "turn_id": turn_id, "session_id": sid}

    kwargs: dict = {"limit": limit}
    if scope_value != "all" or filters is not None:
        kwargs.update(scope=scope_value, filters=filters)
    prepared = _prepare(question, **kwargs)
    if not prepared.get("ok"):
        return prepared
    assembly = _public_assembly(prepared, scope_value, filters)
    if prepared.get("empty"):
        return _empty_result(
            question,
            prepared,
            scope=scope_value,
            active=active,
            filters=filters,
            history_len=len(history),
            session_id=sid,
            replace_turn_id=replace_id,
        )
    if history:
        prepared = {**prepared, "prompt": _with_history(prepared.get("prompt") or "", history)}
    stamp_before = ""
    if sid and not history:
        try:
            stamp_before = kb_store.qa_cache_stamp(active)
        except Exception as exc:  # noqa: BLE001 - 指纹失败只是不写缓存
            logger.warning("生成前计算知识指纹失败，跳过缓存：%s", exc)
    try:
        raw = kb_ai.chat_json(_SYSTEM, prepared["prompt"])
    except kb_ai.KBAIError as exc:
        logger.warning("问答失败：%s", exc)
        return {"ok": False, "error": f"模型调用失败：{exc}"}
    answer_text = str(raw.get("answer") or "").strip()
    if not answer_text:
        return {"ok": False, "error": "模型没有返回答案"}
    citations = prepared.get("citations") or []
    if not isinstance(citations, list):
        citations = []
    check = _citation_check(answer_text, len(citations))
    trace = _trace(scope_value, active, len(history), assembly, check, source="model")
    model_label = kb_ai.model_label()
    mode = str(prepared.get("mode") or assembly.get("mode") or "")
    if sid and not history and stamp_before:
        _save_cache_card(
            question, scope_value, filters, answer_text, citations, assembly, trace, check,
            stamp=stamp_before,
        )
    turn_id = _finish_turn(
        session_id=sid,
        question=question,
        answer_text=answer_text,
        scope=scope_value,
        filters=filters,
        citations=citations,
        assembly=assembly,
        trace=trace,
        check=check,
        model=model_label,
        cached=False,
        cache_kind="",
        mode=mode,
        empty=False,
        replace_turn_id=replace_id,
    )
    return {
        "ok": True,
        "answer": answer_text,
        "citations": citations,
        "related": prepared.get("related") or [],
        "mode": mode,
        "assembly": assembly,
        "model": model_label,
        "citation_check": check,
        "trace": trace,
        "turn_id": turn_id,
        "cached": False,
        "cache_kind": "",
        "session_id": sid,
        "empty_reason": "",
    }


_STREAM_SYSTEM = (
    "你是个人知识库的问答助手。只依据用户提供的报告片段回答问题，不要引入片段之外的事实。"
    "直接用中文分点作答（3-6 点），每条结论末尾用 [n] 标注来源编号，使用 Markdown 列表。"
    "不同片段矛盾时列出双方并标来源编号；Wiki 当前事实/冲突/未决问题要如实转述，不要替读者选边。"
    "如果片段不足以回答，就直接说明缺少哪些信息。不要输出 JSON，不要用代码块包裹。"
)


def answer_stream(
    question: str,
    *,
    limit: int = 4,
    context_chars: int = 700,
    scope: str = "all",
    filters=None,
    session_id: str = "",
    refresh: bool = False,
    replace_turn_id: int | None = None,
):
    """流式问答：先 citations，再 delta 文本，最后 done。

    模型这里不要求 JSON：直接让模型写 Markdown 列表，前端边收边渲染，
    首字延迟从十几秒降到 1–2 秒（取决于模型首 token 时间）。
    """
    question_error = _question_error(question)
    if question_error:
        yield ("error", {"error": question_error})
        return
    scope_value = kb_search.normalize_scope(scope)
    sid = _clean_session(session_id)
    active = _active_filters(filters)
    replace_id = _clean_replace_turn_id(replace_turn_id)
    _sync_before_cache()
    history = _recent_history(sid, replace_id)
    cached = (
        _lookup_cache(question, scope_value, active)
        if (sid and not refresh and not history)
        else None
    )
    if cached:
        card, source, _stamp = cached
        result = _cached_result(card, source)
        model_label = result.get("model") or ""
        turn_id = _finish_turn(
            session_id=sid,
            question=question,
            answer_text=result["answer"],
            scope=scope_value,
            filters=filters,
            citations=result["citations"],
            assembly=result["assembly"],
            trace=result["trace"],
            check=result["citation_check"],
            model=model_label,
            cached=True,
            cache_kind=source,
            mode=result["mode"],
            empty=False,
            replace_turn_id=replace_id,
        )
        yield (
            "citations",
            {
                "citations": result["citations"],
                "related": [],
                "mode": result["mode"],
                "assembly": result["assembly"],
                "model": model_label,
                "trace": result["trace"],
                "cached": True,
                "cache_kind": source,
            },
        )
        yield (
            "done",
            {
                "answer": result["answer"],
                "model": model_label,
                "citation_check": result["citation_check"],
                "trace": result["trace"],
                "turn_id": turn_id,
                "cached": True,
                "cache_kind": source,
                "session_id": sid,
                "assembly": result["assembly"],
                "citations": result["citations"],
                "related": [],
            },
        )
        return
    kwargs: dict = {"limit": limit, "context_chars": context_chars}
    if scope_value != "all" or filters is not None:
        kwargs.update(scope=scope_value, filters=filters)
    prepared = _prepare(question, **kwargs)
    if not prepared.get("ok"):
        yield ("error", {"error": str(prepared.get("error") or "问答失败")})
        return
    assembly = _public_assembly(prepared, scope_value, filters)
    if prepared.get("empty"):
        result = _empty_result(
            question,
            prepared,
            scope=scope_value,
            active=active,
            filters=filters,
            history_len=len(history),
            session_id=sid,
            replace_turn_id=replace_id,
        )
        yield (
            "empty",
            {
                "answer": result["answer"],
                "assembly": assembly,
                "trace": result["trace"],
                "citation_check": result["citation_check"],
                "turn_id": result["turn_id"],
                "session_id": sid,
                "empty_reason": "no_evidence",
            },
        )
        return
    if history:
        prepared = {**prepared, "prompt": _with_history(prepared.get("prompt") or "", history)}
    citations = prepared.get("citations") or []
    if not isinstance(citations, list):
        citations = []
    model_label = kb_ai.model_label()
    stamp_before = ""
    if sid and not history:
        try:
            stamp_before = kb_store.qa_cache_stamp(active)
        except Exception as exc:  # noqa: BLE001 - 指纹失败只是不写缓存
            logger.warning("生成前计算知识指纹失败，跳过缓存：%s", exc)
    yield (
        "citations",
        {
            "citations": citations,
            "related": prepared.get("related") or [],
            "mode": prepared.get("mode") or assembly.get("mode") or "",
            "assembly": assembly,
            "model": model_label,
            "trace": _pending_trace(scope_value, active, len(history), assembly),
            "cached": False,
            "cache_kind": "",
        },
    )
    collected: list[str] = []
    try:
        for kind, payload in kb_ai.chat_stream(_STREAM_SYSTEM, prepared["prompt"]):
            if kind == "thinking":
                yield ("thinking", {"chars": payload})
            elif kind == "delta":
                collected.append(str(payload))
                yield ("delta", {"text": str(payload)})
            elif kind == "done":
                break
    except kb_ai.KBAIError as exc:
        logger.warning("流式问答失败：%s", exc)
        yield ("error", {"error": f"模型调用失败：{exc}"})
        return
    answer_text = "".join(collected).strip()
    if not answer_text:
        yield ("error", {"error": "模型没有返回答案"})
        return
    check = _citation_check(answer_text, len(citations))
    trace = _trace(scope_value, active, len(history), assembly, check, source="model")
    mode = str(prepared.get("mode") or assembly.get("mode") or "")
    if sid and not history and stamp_before:
        _save_cache_card(
            question, scope_value, filters, answer_text, citations, assembly, trace, check,
            stamp=stamp_before,
        )
    turn_id = _finish_turn(
        session_id=sid,
        question=question,
        answer_text=answer_text,
        scope=scope_value,
        filters=filters,
        citations=citations,
        assembly=assembly,
        trace=trace,
        check=check,
        model=model_label,
        cached=False,
        cache_kind="",
        mode=mode,
        empty=False,
        replace_turn_id=replace_id,
    )
    yield (
        "done",
        {
            "answer": answer_text,
            "model": model_label,
            "citation_check": check,
            "trace": trace,
            "turn_id": turn_id,
            "cached": False,
            "cache_kind": "",
            "session_id": sid,
            "assembly": assembly,
            "citations": citations,
            "related": prepared.get("related") or [],
        },
    )
