"""事实级出处与有效期：把文章里的数字/判断沉淀成可追溯的 fact 行。

规则：
- 同一 fact_key 的新值若日期更新，旧值标 superseded 并写 valid_to；
- 同一天（或不带日期）出现不同值，两条都标 conflict，并落一条冲突记录；
- 写回不删除历史，active 事实用于「当前结论」与查询上下文。
"""

from __future__ import annotations

import re

from app.services.kb_store import wiki_ext


def _key(text: str) -> str:
    value = str(text or "").strip().lower()
    value = re.sub(r"[\s/\\]+", "-", value)
    value = re.sub(r"[^0-9a-z\u4e00-\u9fa5._-]+", "", value)
    return value.strip("-.")[:120] or "fact"


def _today() -> str:
    from app.services.kb_store.db import _now

    return str(_now())[:10]


def _source_of(ref, sources: list[dict]) -> dict:
    if isinstance(ref, dict):
        if ref.get("path"):
            return {
                "path": str(ref.get("path") or ""),
                "title": str(ref.get("title") or ""),
                "date": str(ref.get("date") or ""),
            }
        ref = ref.get("source") or ref.get("n") or ref.get("index")
    if isinstance(ref, int) or (isinstance(ref, str) and ref.strip().isdigit()):
        index = int(ref) - 1
        if 0 <= index < len(sources):
            item = sources[index]
            return {
                "path": str(item.get("path") or ""),
                "title": str(item.get("title") or ""),
                "date": str(item.get("date") or ""),
            }
    if isinstance(ref, str) and ref.strip():
        path = ref.strip()
        for item in sources:
            if item.get("path") == path:
                return {
                    "path": path,
                    "title": str(item.get("title") or ""),
                    "date": str(item.get("date") or ""),
                }
        return {"path": path, "title": path, "date": ""}
    return {"path": "", "title": "", "date": ""}


def normalize_fact(raw, sources: list[dict], default_as_of: str = "") -> dict | None:
    if isinstance(raw, str):
        raw = {"claim": raw}
    if not isinstance(raw, dict):
        return None
    claim = str(raw.get("claim") or raw.get("statement") or raw.get("fact") or "").strip()
    value = str(raw.get("value") or raw.get("figure") or raw.get("amount") or "").strip()
    metric = str(raw.get("metric") or raw.get("name") or raw.get("key") or "").strip()
    if not claim and not value:
        return None
    if not claim:
        claim = f"{metric} {value}".strip()
    source = _source_of(
        raw.get("source")
        if raw.get("source") is not None
        else raw.get("source_path") or raw.get("ref") or raw.get("n"),
        sources,
    )
    as_of = str(raw.get("as_of") or raw.get("date") or source.get("date") or default_as_of or "").strip()
    valid_from = str(raw.get("valid_from") or as_of or _today()).strip()
    valid_to = str(raw.get("valid_to") or "").strip()
    status = str(raw.get("status") or "").strip().lower()
    if status not in ("active", "superseded", "conflict"):
        status = "active"
    return {
        "fact_key": str(raw.get("fact_key") or metric or claim).strip() or claim,
        "claim": claim[:600],
        "value": value[:300],
        "unit": str(raw.get("unit") or "").strip()[:80],
        "basis": str(raw.get("basis") or raw.get("definition") or "").strip()[:300],
        "period": str(raw.get("period") or "").strip()[:120],
        "source_path": source["path"],
        "source_title": source["title"] or source["path"],
        "as_of": as_of[:32],
        "valid_from": valid_from[:32],
        "valid_to": valid_to[:32],
        "status": status,
    }


def _same_value(old: dict, new: dict) -> bool:
    return (
        str(old.get("value") or "").strip() == str(new.get("value") or "").strip()
        and str(old.get("basis") or "").strip() == str(new.get("basis") or "").strip()
        and str(old.get("period") or "").strip() == str(new.get("period") or "").strip()
    )


def save_facts(article_slug: str, raw_facts, sources: list[dict]) -> dict:
    """归一化并写入事实；返回统计与被标成冲突的事实对。"""
    if not isinstance(raw_facts, list):
        return {"facts": 0, "superseded": 0, "conflicts": 0}
    existing = wiki_ext.wiki_facts(article_slug, statuses=("active",), limit=1000)
    active: dict[str, list[dict]] = {}
    for row in existing:
        active.setdefault(row["fact_key"], []).append(row)

    saved = superseded = conflicts_count = 0
    from .conflicts import record_fact_conflict

    for raw in raw_facts:
        normalized = normalize_fact(raw, sources)
        if not normalized:
            continue
        key_raw = normalized["fact_key"]
        key = _key(key_raw)
        normalized["fact_key"] = key
        rows = [row for row in active.get(key, []) if row.get("status") == "active"]
        active[key] = rows
        old = rows[0] if rows else None

        if old is None:
            if normalized["status"] != "active":
                normalized["status"] = "active"
            new_id = wiki_ext.insert_wiki_fact(
                article_slug, key, **{k: v for k, v in normalized.items() if k != "fact_key"}
            )
            rows.append({"id": new_id, **normalized})
            saved += 1
            continue

        if _same_value(old, normalized):
            wiki_ext.update_wiki_fact(
                old["id"],
                claim=normalized["claim"],
                source_path=normalized["source_path"] or old.get("source_path") or "",
                source_title=normalized["source_title"] or old.get("source_title") or "",
                as_of=max(str(old.get("as_of") or ""), normalized["as_of"]),
                valid_from=old.get("valid_from") or normalized["valid_from"],
            )
            continue

        old_date = str(old.get("as_of") or old.get("valid_from") or "")
        new_date = str(normalized.get("as_of") or normalized.get("valid_from") or "")
        if new_date and (not old_date or new_date > old_date):
            wiki_ext.update_wiki_fact(
                old["id"],
                status="superseded",
                valid_to=normalized["valid_from"] or new_date,
            )
            old["status"] = "superseded"
            wiki_ext.insert_wiki_fact(
                article_slug, key, **{k: v for k, v in normalized.items() if k != "fact_key"}
            )
            superseded += 1
            saved += 1
        elif old_date and new_date and old_date > new_date:
            normalized["status"] = "superseded"
            normalized["valid_to"] = str(old.get("valid_from") or old_date)
            wiki_ext.insert_wiki_fact(
                article_slug, key, **{k: v for k, v in normalized.items() if k != "fact_key"}
            )
            superseded += 1
            saved += 1
        else:
            wiki_ext.update_wiki_fact(old["id"], status="conflict")
            old["status"] = "conflict"
            normalized["status"] = "conflict"
            wiki_ext.insert_wiki_fact(
                article_slug, key, **{k: v for k, v in normalized.items() if k != "fact_key"}
            )
            record_fact_conflict(article_slug, old, normalized)
            conflicts_count += 1
            saved += 1
    return {"facts": saved, "superseded": superseded, "conflicts": conflicts_count}


def facts_for(article_slug: str, include_history: bool = False) -> list[dict]:
    statuses = ("active", "superseded", "conflict") if include_history else ("active",)
    return wiki_ext.wiki_facts(article_slug, statuses=statuses, limit=500)


def fact_line(fact: dict) -> str:
    value = " ".join(
        part for part in (
            str(fact.get("value") or "").strip(),
            str(fact.get("unit") or "").strip(),
        ) if part
    )
    claim = str(fact.get("claim") or "").strip()
    text = f"{claim}：{value}" if claim and value else (claim or value)
    meta = []
    if fact.get("basis"):
        meta.append(str(fact["basis"]))
    if fact.get("period"):
        meta.append(str(fact["period"]))
    if fact.get("source_title") or fact.get("source_path"):
        meta.append(str(fact.get("source_title") or fact.get("source_path")))
    if fact.get("as_of"):
        meta.append(f"as-of {fact['as_of']}")
    if meta:
        text += f"（{'；'.join(meta)}）"
    return text


def current_picture(article_slug: str, limit: int = 8) -> list[str]:
    """文章顶部的「当前结论」：active facts 优先，带来源与日期。"""
    rows = facts_for(article_slug, include_history=False)
    rows = [row for row in rows if row.get("status") == "active"]
    return [fact_line(row) for row in rows[: max(1, int(limit))]]
