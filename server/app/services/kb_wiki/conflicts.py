"""结构化冲突记录：保留双方说法、来源与证据，不替读者选边。"""

from __future__ import annotations

from app.services.kb_store import wiki_ext


def _source_ref(ref, sources: list[dict], fallback: str = "") -> tuple[str, str]:
    """来源引用（区内序号 / path / dict）→ (path, title)。"""
    if isinstance(ref, dict):
        path = str(ref.get("path") or "")
        title = str(ref.get("title") or "")
        if path:
            return path, title
        ref = ref.get("source") or ref.get("n") or ref.get("index")
    if isinstance(ref, int) or (isinstance(ref, str) and ref.strip().isdigit()):
        index = int(ref) - 1
        if 0 <= index < len(sources):
            item = sources[index]
            return str(item.get("path") or ""), str(item.get("title") or "")
    if isinstance(ref, str) and ref.strip():
        path = ref.strip()
        for item in sources:
            if item.get("path") == path:
                return path, str(item.get("title") or "")
        return path, path
    return fallback, ""


def save_conflicts(article_slug: str, raw_conflicts, sources: list[dict]) -> list[int]:
    out: list[int] = []
    if not isinstance(raw_conflicts, list):
        return out
    for raw in raw_conflicts:
        if not isinstance(raw, dict):
            continue
        topic = str(raw.get("topic") or raw.get("subject") or "").strip()
        claim_a = str(raw.get("claim_a") or raw.get("a") or raw.get("statement_a") or "").strip()
        claim_b = str(raw.get("claim_b") or raw.get("b") or raw.get("statement_b") or "").strip()
        if not (claim_a or claim_b):
            continue
        path_a, title_a = _source_ref(raw.get("source_a") or raw.get("source") or raw.get("a_source"), sources)
        path_b, title_b = _source_ref(raw.get("source_b") or raw.get("other_source"), sources)
        out.append(
            wiki_ext.add_wiki_conflict(
                article_slug,
                topic=topic,
                claim_a=claim_a,
                claim_b=claim_b,
                source_a=title_a or path_a,
                source_b=title_b or path_b,
                evidence=str(raw.get("evidence") or raw.get("basis") or ""),
                other_slug=str(raw.get("other_slug") or "").strip(),
            )
        )
    return out


def record_fact_conflict(
    article_slug: str,
    old: dict,
    new: dict,
    *,
    topic: str = "",
) -> int:
    return wiki_ext.add_wiki_conflict(
        article_slug,
        topic=topic or str(new.get("fact_key") or old.get("fact_key") or ""),
        claim_a=_fact_line(old),
        claim_b=_fact_line(new),
        source_a=str(old.get("source_title") or old.get("source_path") or ""),
        source_b=str(new.get("source_title") or new.get("source_path") or ""),
        evidence=f"同一事实在 {old.get('as_of') or old.get('valid_from') or '未知日期'} 与 "
        f"{new.get('as_of') or new.get('valid_from') or '未知日期'} 取值不一致",
    )


def _fact_line(fact: dict) -> str:
    value = " ".join(
        part for part in (
            str(fact.get("value") or "").strip(),
            str(fact.get("unit") or "").strip(),
        ) if part
    )
    claim = str(fact.get("claim") or "").strip()
    if claim and value:
        return f"{claim}：{value}"
    return claim or value


def list_conflicts(
    article_slug: str = "",
    statuses: tuple[str, ...] = ("open",),
    limit: int = 200,
) -> list[dict]:
    return wiki_ext.wiki_conflict_rows(article_slug=article_slug, statuses=statuses, limit=limit)
