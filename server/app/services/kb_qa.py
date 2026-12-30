"""问答卡 / 缓存载荷的校验与安全归一化。

显式卡片字段与从 `qa_turn` 派生的字段走同一套规则，避免异常结构进入
`qa_card` 后在缓存命中路径（`_cached_result` / `_step_assembly`）才炸掉。
"""

from __future__ import annotations

import math
import re

from app.services import kb_search

MAX_QUESTION_LEN = 2000
MAX_ANSWER_LEN = 50000
MAX_CITATIONS = 20

_ALLOWED_TRACE_SOURCES = ("model", "cache", "qa_card", "empty")
_CITATION_TEXT_LIMITS = {
    "title": 500,
    "path": 600,
    "url": 1000,
    "date": 64,
    "category": 200,
    "kind": 32,
    "summary": 2000,
}
_BLOCK_TEXT_LIMITS = {
    "heading": 300,
    "text": 4000,
    "path": 600,
    "kind": 32,
    "match": 32,
}
_COUNT_CAP = 1_000_000_000


class QAValidationError(ValueError):
    """卡片载荷不合法；路由层转成结构化 400。"""


def citation_check(answer_text: str, citation_count: int) -> dict:
    """从最终答案里的 [n] 计算引用校验；invalid = 不在 1..len(citations) 的编号。"""
    cited = [int(n) for n in re.findall(r"\[(\d+)\]", str(answer_text or ""))]
    invalid = sorted({n for n in cited if n < 1 or n > max(0, int(citation_count))})
    return {"cited": sorted(set(cited)), "invalid": invalid}


def safe_count(value, default: int = 0) -> int:
    """把不可信计数字段安全转成非负整数（永不抛异常）。"""
    fallback = max(0, min(_COUNT_CAP, int(default or 0)))
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return max(0, min(_COUNT_CAP, value))
    if isinstance(value, float):
        if not math.isfinite(value):
            return fallback
        return max(0, min(_COUNT_CAP, int(value)))
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            return max(0, min(_COUNT_CAP, int(text)))
    return fallback


def _safe_float(value, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(number):
        return float(default)
    return max(0.0, number)


def _text_field(item: dict, key: str, limit: int, *, strict: bool) -> str:
    value = item.get(key)
    if value is None:
        return ""
    if isinstance(value, str):
        text = value
    elif strict:
        raise QAValidationError(f"引用字段 {key} 必须为字符串")
    else:
        text = str(value)
    if len(text) > limit:
        if strict:
            raise QAValidationError(f"引用字段 {key} 过长（最多 {limit} 字）")
        text = text[:limit]
    return text


def _normalize_block(raw, *, strict: bool) -> dict | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        if strict:
            raise QAValidationError("引用 block 必须为对象")
        return None
    ord_value = raw.get("ord")
    if isinstance(ord_value, bool) or not isinstance(ord_value, int) or ord_value < 0:
        if strict:
            raise QAValidationError("引用 block.ord 必须为非负整数")
        return None
    block: dict = {"ord": ord_value}
    for key, limit in _BLOCK_TEXT_LIMITS.items():
        value = raw.get(key)
        if value is None:
            continue
        if isinstance(value, str):
            text = value
        elif strict:
            raise QAValidationError(f"引用字段 block.{key} 必须为字符串")
        else:
            text = str(value)
        block[key] = text[:limit]
    for key in ("score", "semantic", "lexical"):
        if key in raw and raw.get(key) is not None:
            block[key] = _safe_float(raw.get(key))
    return block


def normalize_citations(raw, *, strict: bool = True) -> list[dict]:
    """把引用列表归一成安全对象数组；strict 时结构错误抛 QAValidationError。"""
    if raw is None:
        return []
    if not isinstance(raw, list):
        if strict:
            raise QAValidationError("引用必须为对象数组")
        return []
    if len(raw) > MAX_CITATIONS:
        if strict:
            raise QAValidationError(f"引用最多 {MAX_CITATIONS} 条")
        raw = raw[:MAX_CITATIONS]
    out: list[dict] = []
    seen: set[int] = set()
    for item in raw:
        if not isinstance(item, dict):
            if strict:
                raise QAValidationError("引用必须为对象数组")
            continue
        number = item.get("n")
        if not (isinstance(number, int) and not isinstance(number, bool) and number > 0):
            if not strict and isinstance(number, str) and number.strip().isdigit():
                number = int(number.strip())
                if number <= 0:
                    continue
            else:
                if strict:
                    raise QAValidationError("引用编号 n 必须为正整数")
                continue
        if number in seen:
            if strict:
                raise QAValidationError("引用编号 n 不能重复")
            continue
        seen.add(number)
        kind = _text_field(item, "kind", _CITATION_TEXT_LIMITS["kind"], strict=strict)
        citation = {
            "n": number,
            "title": _text_field(item, "title", _CITATION_TEXT_LIMITS["title"], strict=strict),
            "path": _text_field(item, "path", _CITATION_TEXT_LIMITS["path"], strict=strict),
            "url": _text_field(item, "url", _CITATION_TEXT_LIMITS["url"], strict=strict),
            "date": _text_field(item, "date", _CITATION_TEXT_LIMITS["date"], strict=strict),
            "category": _text_field(
                item, "category", _CITATION_TEXT_LIMITS["category"], strict=strict
            ),
            "score": _safe_float(item.get("score")),
            "kind": kind or "report",
            "stale": bool(item.get("stale")),
            "summary": _text_field(
                item, "summary", _CITATION_TEXT_LIMITS["summary"], strict=strict
            ),
        }
        block = _normalize_block(item.get("block"), strict=strict)
        if block is not None:
            citation["block"] = block
        out.append(citation)
    return out


def _citation_kinds(citations: list[dict]) -> dict[str, int]:
    kinds = {"report": 0, "article": 0, "node": 0}
    for citation in citations:
        if not isinstance(citation, dict):
            continue
        kind = citation.get("kind") or "report"
        if kind in kinds:
            kinds[kind] += 1
    return kinds


def normalize_assembly(
    raw,
    *,
    scope: str,
    filters=None,
    citations: list[dict] | None = None,
    strict: bool = True,
) -> dict:
    """只重建已知安全的证据装配字段；计数从最终 citations 重算。"""
    citations = citations or []
    scope_value = kb_search.normalize_scope(scope)
    active = kb_search.normalize_filters(filters)
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        if strict:
            raise QAValidationError("证据装配必须为对象")
        raw = {}
    mode_raw = raw.get("mode")
    if mode_raw is None:
        mode = ""
    elif isinstance(mode_raw, str):
        mode = mode_raw[:40]
    elif strict:
        raise QAValidationError("证据装配 mode 字段必须为字符串")
    else:
        mode = str(mode_raw)[:40]
    included = len(citations)
    candidate = safe_count(raw.get("candidate_total"), included)
    candidate = max(included, candidate)
    return {
        "scope": scope_value,
        "mode": mode,
        "candidate_total": candidate,
        "included": included,
        "omitted": max(0, candidate - included),
        "kinds": _citation_kinds(citations),
        "stale": sum(1 for item in citations if isinstance(item, dict) and item.get("stale")),
        "filters": active if scope_value == "current" else {},
    }


def normalize_trace(raw, check: dict) -> dict:
    """安全归一化检索轨迹；显式卡片不信任客户端结构，引用校验以服务端为准。"""
    if not isinstance(raw, dict):
        raw = {}
    steps: list[dict] = []
    raw_steps = raw.get("steps")
    if isinstance(raw_steps, list):
        for step in raw_steps[:10]:
            if not isinstance(step, dict):
                continue
            label = step.get("label")
            detail = step.get("detail")
            label = label[:40] if isinstance(label, str) else ""
            detail = detail[:1000] if isinstance(detail, str) else ""
            if label or detail:
                steps.append({"label": label, "detail": detail})
    source_raw = raw.get("source")
    source = source_raw if isinstance(source_raw, str) and source_raw in _ALLOWED_TRACE_SOURCES else ""
    return {
        "steps": steps,
        "source": source,
        "citation_check": check,
        "empty": False,
        "empty_reason": "",
    }


def normalize_card_input(
    *,
    question,
    answer,
    scope,
    filters=None,
    citations=None,
    assembly=None,
    trace=None,
) -> dict:
    """校验并归一化一张 FAQ 卡；question/answer 超限或空白直接拒绝。"""
    question_text = str(question or "").strip()
    answer_text = str(answer or "").strip()
    if not question_text or not answer_text:
        raise QAValidationError("问题和答案不能为空")
    if len(question_text) > MAX_QUESTION_LEN:
        raise QAValidationError(f"问题过长：最多 {MAX_QUESTION_LEN} 字")
    if len(answer_text) > MAX_ANSWER_LEN:
        raise QAValidationError(f"答案过长：最多 {MAX_ANSWER_LEN} 字")
    if isinstance(trace, dict) and (
        trace.get("empty") or trace.get("empty_reason") or trace.get("source") == "empty"
    ):
        # 显式卡片路径也不能用 trace 标记把「无证据」文案保存成可命中 FAQ。
        raise QAValidationError("无证据的问答不能保存为问答卡")
    scope_value = kb_search.normalize_scope(scope)
    active = kb_search.normalize_filters(filters)
    normalized_citations = normalize_citations(citations, strict=True)
    normalized_assembly = normalize_assembly(
        assembly,
        scope=scope_value,
        filters=active,
        citations=normalized_citations,
        strict=True,
    )
    check = citation_check(answer_text, len(normalized_citations))
    normalized_trace = normalize_trace(trace, check)
    return {
        "question": question_text,
        "answer": answer_text,
        "scope": scope_value,
        "filters": active,
        "citations": normalized_citations,
        "assembly": normalized_assembly,
        "trace": normalized_trace,
        "citation_check": check,
    }


def turn_empty_reason(turn: dict | None) -> str:
    """空证据轮次的标记（兼容旧 trace 只有 empty 布尔的情况）。"""
    if not isinstance(turn, dict):
        return ""
    reason = str(turn.get("empty_reason") or "")
    trace = turn.get("trace") if isinstance(turn.get("trace"), dict) else {}
    if not reason and trace.get("empty_reason"):
        reason = str(trace.get("empty_reason"))
    if not reason and (trace.get("empty") or turn.get("empty")):
        reason = "no_evidence"
    if not reason and str(trace.get("source") or "") == "empty":
        reason = "no_evidence"
    return reason


def sanitize_cached_card(card: dict) -> dict:
    """缓存命中读取侧的兜底归一化：旧库里的坏结构也不能让问答 500。"""
    card = card if isinstance(card, dict) else {}
    scope = kb_search.normalize_scope(card.get("scope") or "all")
    filters = card.get("filters") if isinstance(card.get("filters"), dict) else {}
    citations = normalize_citations(card.get("citations"), strict=False)
    assembly = normalize_assembly(
        card.get("assembly"),
        scope=scope,
        filters=filters,
        citations=citations,
        strict=False,
    )
    answer = str(card.get("answer") or "").strip()
    check = citation_check(answer, len(citations))
    return {
        "scope": scope,
        "filters": kb_search.normalize_filters(filters),
        "citations": citations,
        "assembly": assembly,
        "answer": answer,
        "citation_check": check,
    }
