"""dsh-kb 的 LLM Wiki：质量分与生命周期排序。"""

from __future__ import annotations

import datetime as dt
import re

from app.services import kb_store

def quality_score(article: dict, sources: list[dict], links: list[str]) -> dict:
    """确定性质量分（不调模型）：引用覆盖 + 引用可映射 + 来源深度 + 篇幅。

    分开存明细，页面悬停能看到是哪一项扣了分。
    """
    sections = article.get("sections") or []
    body = article.get("body_md") or ""
    cited = sum(1 for s in sections if re.search(r"\[\d+\]", s.get("body") or ""))
    coverage = cited / len(sections) if sections else 0.0
    marks = [int(m) for m in re.findall(r"\[(\d+)\]", body)]
    mapped = (sum(1 for m in marks if 1 <= m <= len(sources)) / len(marks)) if marks else 0.0
    depth = min(1.0, len(sources) / 6.0)
    length = min(1.0, (len(body) / 1500.0))
    total = round(0.4 * coverage + 0.2 * mapped + 0.2 * depth + 0.2 * length, 3)
    return {
        "score": total,
        "coverage": round(coverage, 3),
        "mapped": round(mapped, 3),
        "depth": round(depth, 3),
        "length": round(length, 3),
        "citations": len(marks),
        "links": len(links),
    }


def retention(article: dict, half_life_days: float = 45.0) -> float:
    """Ebbinghaus 式留存：最后一次被读/被生成之后，按半衰期指数衰减。

    读过（views>0）会重置曲线——这就是「强化」。
    """
    from datetime import datetime

    stamp = article.get("last_viewed_at") or article.get("generated_at") or ""
    if not stamp:
        return 0.5
    try:
        then = datetime.fromisoformat(str(stamp)[:19])
    except ValueError:
        return 0.5
    days = max(0.0, (datetime.now() - then).total_seconds() / 86400.0)
    return round(0.5 ** (days / half_life_days), 4)


def page_score(article: dict) -> float:
    """综合排序分：留存 × 质量 × 访问强化 × 来源覆盖。"""
    import math

    base = retention(article)
    quality = float(article.get("quality") or 0)
    views = int(article.get("views") or 0)
    sources = int(article.get("source_count") or 0)
    return round(base * (0.6 + 0.4 * quality) * (1 + math.log1p(views) / 5) * (1 + min(sources, 12) / 40), 4)


def ranked_articles(limit: int = 200) -> list[dict]:
    """按综合分排序，并落实质量门槛：<0.5 降权排到最后、0.5–0.7 标「待复核」。"""
    items = kb_store.wiki_article_list(limit=limit, include_archived=False)["items"]
    for item in items:
        item["retention"] = retention(item)
        quality = float(item.get("quality") or 0)
        item["needs_review"] = 0.5 <= quality < 0.7
        score = page_score(item)
        if quality and quality < 0.5:
            score *= 0.3        # 低质量不删除，但不该占前排
        item["score"] = round(score, 4)
    items.sort(key=lambda item: item["score"], reverse=True)
    return items


def backfill_quality(dry_run: bool = False) -> dict:
    """给质量列出现之前生成的旧文章补算质量分（确定性，不调模型）。"""
    updated = 0
    items = kb_store.wiki_article_list(limit=500, include_archived=True)["items"]
    for item in items:
        detail = kb_store.wiki_article_detail(item["slug"]) or {}
        sources = detail.get("sources") or []
        body = detail.get("body_md") or ""
        links = re.findall(r"\[\[wiki:([^\]|]+)", body)
        sections = [{"body": part} for part in re.split(r"\n## ", body)[1:]]
        quality = quality_score({"sections": sections, "body_md": body}, sources, links)
        if dry_run:
            continue
        kb_store.set_wiki_quality(item["slug"], quality["score"], len(set(links)))
        updated += 1
    return {"ok": True, "dry_run": dry_run, "updated": updated}
