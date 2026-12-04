"""dsh-kb 的 LLM Wiki：页面之间的关系：模型产出的类型关系 + 正文互链 + 结构推导。"""

from __future__ import annotations

import re

from app.services import kb_store
from .candidates import _candidate_map
from .prompt import _catalog

MODEL_RELATION_KINDS = ("uses", "depends_on", "contradicts", "supersedes", "related")


RELATION_KINDS = MODEL_RELATION_KINDS + ("narrows",)


RELATION_LABELS = {
    "uses": "使用",
    "depends_on": "依赖",
    "contradicts": "冲突",
    "supersedes": "取代",
    "narrows": "窄视图",
    "related": "相关",
}


_KIND_ALIASES = {
    "use": "uses", "uses": "uses", "使用": "uses", "采用": "uses",
    "depends on": "depends_on", "depends_on": "depends_on", "depend": "depends_on", "依赖": "depends_on",
    "contradict": "contradicts", "contradicts": "contradicts", "冲突": "contradicts", "矛盾": "contradicts",
    "supersede": "supersedes", "supersedes": "supersedes", "取代": "supersedes", "推翻": "supersedes",
    "related": "related", "相关": "related", "see also": "related",
}


def normalize_relations(payload: list, catalog: list[dict], self_slug: str) -> list[dict]:
    """关系白名单校验：目标必须在目录里、kind 必须在枚举里、必须带依据。

    宁缺毋滥——模型编一个不存在的 target 或没有 evidence 的关系，直接丢掉。
    """
    known = {item["slug"] for item in catalog}
    by_title = {item["title"]: item["slug"] for item in catalog}
    by_subject = {
        item["slug"].split("-", 1)[1]: item["slug"]
        for item in catalog
        if "-" in item["slug"]
    }
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in payload if isinstance(payload, list) else []:
        if not isinstance(item, dict):
            continue
        target = str(item.get("target") or "").strip()
        if target.startswith("wiki:"):
            target = target[len("wiki:"):]
        # 模型有时写标题、有时写去掉前缀的主题名，都映射回 slug
        target = by_title.get(target) or by_subject.get(target) or target
        if target == self_slug or target not in known:
            continue
        kind = _KIND_ALIASES.get(str(item.get("kind") or "").strip().lower(), "")
        if kind not in MODEL_RELATION_KINDS:
            continue
        evidence = str(item.get("evidence") or "").strip()
        if not evidence:
            continue
        if (target, kind) in seen:
            continue
        seen.add((target, kind))
        try:
            confidence = float(item.get("confidence") or 0.5)
        except (TypeError, ValueError):
            confidence = 0.5
        out.append({
            "target": target,
            "kind": kind,
            "confidence": max(0.1, min(0.9, confidence)),
            "evidence": evidence[:200],
        })
        if len(out) >= 6:
            break
    return out


STRUCTURE_MIN_SOURCES = 3


def structural_relations() -> list[dict]:
    """从数据本身推导的关系（可核对，不是猜的）。

    两类：

    - `narrows`：A 的来源集合是 B 的真子集 → A 是 B 的窄视图（B 讲得更全）。
    - `supersedes`：同 subject、不同 slug，较新的一篇取代较旧的。

    两者都是集合/时间戳上的事实，任何人拿数据库就能复核；不像正则那样看句式。
    """
    articles = kb_store.wiki_articles_bulk(("live",))
    sources = {item["slug"]: set(item.get("source_paths") or []) for item in articles}
    updated = {item["slug"]: item.get("updated_at") or "" for item in articles}
    subject = {item["slug"]: (item.get("subject") or "").strip() for item in articles}
    titles = {item["slug"]: item.get("title") or item["slug"] for item in articles}

    found: list[dict] = []
    slugs = sorted(sources)

    # narrows：真子集
    for left in slugs:
        left_sources = sources[left]
        if len(left_sources) < STRUCTURE_MIN_SOURCES:
            continue
        for right in slugs:
            if left == right:
                continue
            right_sources = sources[right]
            if len(right_sources) <= len(left_sources):
                continue
            if not left_sources < right_sources:
                continue
            found.append(
                {
                    "source": left,
                    "target": right,
                    "kind": "narrows",
                    "confidence": 0.8,
                    "evidence": (
                        f"{len(left_sources)} 篇来源全部包含在「{titles[right]}」的"
                        f" {len(right_sources)} 篇里（集合子集）"
                    ),
                }
            )

    # supersedes：同 subject 的较新一篇
    by_subject: dict[str, list[str]] = {}
    for slug in slugs:
        key = subject[slug]
        if len(key) >= 2:
            by_subject.setdefault(key, []).append(slug)
    for key, group in by_subject.items():
        group.sort(key=lambda slug: updated.get(slug) or "", reverse=True)
        for newer, older in zip(group, group[1:]):
            found.append(
                {
                    "source": newer,
                    "target": older,
                    "kind": "supersedes",
                    "confidence": 0.7,
                    "evidence": f"同一 subject「{key}」，且更新于 {updated.get(newer) or '未知'}",
                }
            )
    return found


def backfill_structural_relations(dry_run: bool = False) -> dict:
    """重新生成全部结构关系（narrows / supersedes），保留模型产出的其他类型。"""
    derived = structural_relations()
    by_source: dict[str, list[dict]] = {}
    for item in derived:
        by_source.setdefault(item["source"], []).append(item)
    touched = 0
    if not dry_run:
        existing = kb_store.wiki_relations_bulk()
        for slug in set(existing) | set(by_source):
            # wiki_relations_bulk() 的列名是 target_slug，set_wiki_relations() 要 target——
            # 直接回灌会静默丢光（2026-12-05 实测把 128 条 related 清零了）。
            kept = [
                {
                    "target": rel["target_slug"],
                    "kind": rel.get("kind") or "related",
                    "confidence": rel.get("confidence") or 0.5,
                    "evidence": rel.get("evidence") or "",
                }
                for rel in (existing.get(slug) or [])
                if rel.get("kind") not in ("narrows", "supersedes")
            ]
            added = [
                {"target": item["target"], "kind": item["kind"],
                 "confidence": item["confidence"], "evidence": item["evidence"]}
                for item in by_source.get(slug, [])
            ]
            kb_store.set_wiki_relations(slug, kept + added)
            touched += 1
    return {
        "ok": True,
        "dry_run": dry_run,
        "relations": len(derived),
        "narrows": sum(1 for item in derived if item["kind"] == "narrows"),
        "supersedes": sum(1 for item in derived if item["kind"] == "supersedes"),
        "touched": touched,
        "sample": derived[:6],
    }


def backfill_relations(dry_run: bool = False) -> dict:
    """重建关系：正文互链 → related（保留模型产出的类型关系），结构关系另算。

    这里只处理 `related`；`narrows` / `supersedes` 由 `backfill_structural_relations()` 负责
    （它们基于全库集合，单篇视角算不出来）。
    """
    updated = 0
    total = 0
    existing = kb_store.wiki_relations_bulk()
    catalog = _catalog(limit=60)
    for item in kb_store.wiki_articles_bulk(("live",)):
        slug = item["slug"]
        body = item.get("body_md") or ""
        kept = [
            rel
            for rel in (existing.get(slug) or [])
            if rel.get("kind") in ("narrows", "supersedes")
        ]
        relations = [
            {"target": rel["target_slug"], "kind": rel["kind"],
             "confidence": rel.get("confidence") or 0.5, "evidence": rel.get("evidence") or ""}
            for rel in kept
        ]
        links = [link for link in re.findall(r"\[\[wiki:([^\]|]+)", body)]
        relations = relations_from_links(list(dict.fromkeys(links)), catalog, relations)
        total += len(relations)
        if dry_run:
            updated += 1
            continue
        # 空结果也要覆盖：否则上一轮的错误关系会留在库里
        kb_store.set_wiki_relations(slug, relations)
        kb_store.wiki_log_change(slug, "relation", f"回填 {len(relations)} 条关系")
        updated += 1
    return {"ok": True, "dry_run": dry_run, "pages": updated, "relations": total}


def relations_from_links(links: list[str], catalog: list[dict], relations: list[dict]) -> list[dict]:
    """模型没给类型时，把正文交叉引用兜底成 related。

    依据是「正文里确实链了这篇」——比凭空补关系诚实，也比完全没有关系强。
    已有类型关系的目标不重复添加。
    """
    typed = {item["target"] for item in relations}
    titles = {item["slug"]: item["title"] for item in catalog}
    out = list(relations)
    for slug in links:
        if slug in typed or slug not in titles:
            continue
        out.append({
            "target": slug,
            "kind": "related",
            "confidence": 0.4,
            "evidence": "正文交叉引用",
        })
        if len(out) >= 6:
            break
    return out


def contradiction_pairs(limit: int = 20, min_shared: int = 3) -> list[dict]:
    """找出「覆盖同一批来源」的页面两两配对，供矛盾复核。

    不自动判「数值矛盾」——脱离上下文抽指标名会造出一堆假阳性
    （不同日期的涨跌幅、不同板块的净流入被当成同一个数）。稳妥的做法是：
    先找共享来源 >= min_shared 的页面（它们本来就该说同样的事），再让人或模型去比。
    """
    live = kb_store.wiki_articles_bulk(("live",))
    sources_by_slug = {item["slug"]: set(item.get("source_paths") or []) for item in live}
    titles = {item["slug"]: item["title"] for item in live}
    pairs: list[dict] = []
    slugs = sorted(sources_by_slug)
    for index, left in enumerate(slugs):
        for right in slugs[index + 1:]:
            shared = sources_by_slug[left] & sources_by_slug[right]
            if len(shared) < min_shared:
                continue
            pairs.append({
                "a": {"slug": left, "title": titles.get(left, left)},
                "b": {"slug": right, "title": titles.get(right, right)},
                "shared": len(shared),
                "overlap": round(
                    len(shared) / max(1, min(len(sources_by_slug[left]), len(sources_by_slug[right]))), 3
                ),
            })
    pairs.sort(key=lambda item: (-item["shared"], -item["overlap"]))
    return pairs[:limit]
