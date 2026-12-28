"""dsh-kb 的 LLM Wiki：巡检、维护、归档、回滚、列表与统计。"""

from __future__ import annotations

import logging
import re

from app import config
from app.services import kb_ai, kb_store
from . import conflicts, facts, questions
from .candidates import (
    _candidate_map,
    _candidates,
    _source_hash,
    _source_index,
    _source_rows,
    _source_rows_from_index,
)
from .errors import WikiError
from .generate import WIKI_VERSION, generate
from .prompt import _catalog
from .relations import RELATION_KINDS, relations_from_links  # noqa: F401  对外契约
from .render import _sync_wiki_dir

logger = logging.getLogger("dsh-kb.wiki")


def build_pending(limit: int = 1, force: bool = False) -> dict:
    """后台增量：为还没有文章（或 hash 变化）的候选补写，最多 limit 篇。"""
    info = kb_ai.status()
    if not info.get("available"):
        return {"ok": False, "skipped": True, "reason": info.get("reason") or "模型不可用",
                "generated": [], "failed": [], "skippedCount": 0}
    done, skipped, failed = [], 0, []
    for candidate in _candidates():
        if len(done) >= limit:
            break
        existing = kb_store.wiki_article_detail(candidate["slug"])
        if existing and not force and existing.get("state") == "live":
            if existing.get("source_hash") == _source_hash(_source_rows(candidate)):
                skipped += 1
                continue
        try:
            result = generate(candidate["slug"], force=force)
        except WikiError as exc:
            failed.append({"slug": candidate["slug"], "error": str(exc)})
            continue
        if result.get("skipped"):
            skipped += 1
        else:
            done.append(result)
    return {"ok": True, "generated": done, "skipped": skipped, "failed": failed, "stats": stats()}


def maintenance() -> dict:
    """启动时的自维护：复位僵尸作业、清理作业表、重建磁盘 wiki 目录（含清孤儿）。

    不调模型、不写文章，只是把「上次进程留下的垃圾」收干净。
    """
    reset = kb_store.wiki_reset_stale_jobs()
    pruned_jobs = kb_store.wiki_prune_jobs(200)
    pruned_log = kb_store.wiki_prune_change_log()
    try:
        sync = _sync_wiki_dir(dry_run=False)
    except Exception:  # 磁盘目录重建失败不该拦住启动
        logger.warning("磁盘 wiki 目录重建失败", exc_info=True)
        sync = {"pages": 0, "pruned": []}
    logger.info(
        "wiki 自维护：复位作业 %s，清理作业 %s，裁剪日志 %s，重写页面 %s，删除孤儿 %s",
        reset, pruned_jobs, pruned_log, sync.get("pages"), len(sync.get("pruned") or []),
    )
    return {"reset_jobs": reset, "pruned_jobs": pruned_jobs, "pruned_log": pruned_log,
            "pages": sync.get("pages"), "pruned_files": len(sync.get("pruned") or [])}


def stats() -> dict:
    raw = kb_store.wiki_article_stats()
    configured = kb_ai.is_configured()
    ext = kb_store.wiki_ext_stats()
    return {
        "version": WIKI_VERSION,
        "mode": "ai" if configured else "disabled",
        "articles": raw["articles"],
        "sources": raw["sources"],
        "stale": raw["stale"],
        "pending_jobs": raw["pending_jobs"],
        "candidates": len(_candidates()),
        "model": kb_ai.model_label() if configured else "",
        "note": "" if configured else "缺少 DSH AI 桥密钥，文章生成不可用。",
        **ext,
    }


def article_list(
    kind: str = "", q: str = "", limit: int = 50, offset: int = 0, include_archived: bool = False
) -> dict:
    result = kb_store.wiki_article_list(
        kind=kind, q=q, limit=limit, offset=offset, include_archived=include_archived
    )
    result["mode"] = "ai" if kb_ai.is_configured() else "disabled"
    return result


def article_detail(slug: str) -> dict | None:
    detail = kb_store.wiki_article_detail(slug)
    if detail is None:
        return None
    detail["facts"] = facts.facts_for(slug)
    detail["fact_history"] = facts.facts_for(slug, include_history=True)
    detail["questions"] = questions.list_questions(
        article_slug=slug, statuses=("open", "unresolvable", "resolved"), limit=60
    )
    detail["conflicts"] = conflicts.list_conflicts(
        article_slug=slug, statuses=("open", "resolved", "ignored"), limit=60
    )
    detail["verification"] = kb_store.wiki_verification(slug)
    return detail


def escalations(limit: int = 30) -> dict:
    """需要人看的事：未解决冲突 → 未决问题 → 过期/缺来源/孤儿。"""
    limit = max(1, min(int(limit), 100))
    report = lint()
    open_conflicts = conflicts.list_conflicts(statuses=("open",), limit=limit)
    open_questions = questions.list_questions(
        statuses=("open", "unresolvable"), limit=limit
    )
    stale = report.get("stale") or []
    missing = report.get("missing_sources") or []
    orphans = report.get("orphans") or []
    return {
        "ok": True,
        "conflicts": open_conflicts,
        "questions": open_questions,
        "stale": stale[:limit],
        "missing_sources": missing[:limit],
        "orphans": orphans[:limit],
        "runs": kb_store.wiki_runs(limit=5),
        "counts": {
            "conflicts": len(open_conflicts),
            "questions": len(open_questions),
            "stale": len(stale),
            "missing_sources": len(missing),
            "orphans": len(orphans),
        },
        "checked": report.get("checked", 0),
    }


def archive_below_threshold(dry_run: bool = False) -> dict:
    """把来源数量已低于阈值的文章归档（不删除，可恢复）。

    阈值提高以后（2 → 3），原有的一批「一篇报告撑起来的实体页」会失效；
    与其让它们继续占着索引和列表，不如标成 archived，lint 里仍能看到。
    """
    reachable = {item["slug"] for item in _candidates()}
    live = kb_store.wiki_articles_live()
    doomed = [article["slug"] for article in live if article["slug"] not in reachable]
    if not dry_run:
        for slug in doomed:
            kb_store.archive_wiki_article(slug)
    return {
        "ok": True,
        "dry_run": dry_run,
        "threshold": config.WIKI_MIN_REPORTS,
        "checked": len(live),
        # dry_run 时报「会被归档多少」，否则报「已归档多少」，两者都写清楚
        "would_archive": len(doomed),
        "archived": 0 if dry_run else len(doomed),
        "slugs": doomed[:200],
    }


def lint(fix: bool = False) -> dict:
    """体检。fix=True 时自动修安全项（归档孤儿页、标记 stale 并写日志）。

    「查」和「修」分开返回：即使修过，也把修了什么都列出来，方便回看。

    一次遍历：文章与来源、被引用数、候选、来源指纹各取一批（原来逐篇查询，
    实测 901 条 SELECT / 3.3 秒；改完是个位数查询）。
    """
    stale, empty, missing = [], [], []
    fixed: list[dict] = []
    known_paths = kb_store.existing_paths()
    articles = kb_store.wiki_articles_bulk(("live",))
    cand_map = _candidate_map()
    index = _source_index()

    for article in articles:
        slug = article["slug"]
        source_paths = article.get("source_paths") or []
        if not source_paths:
            empty.append(slug)
            if fix:
                kb_store.archive_wiki_article(slug)
                kb_store.wiki_log_change(slug, "archive", "lint：没有来源")
                fixed.append({"slug": slug, "action": "archive", "reason": "没有来源"})
            continue
        missing.extend(
            {"slug": slug, "path": path} for path in source_paths if path not in known_paths
        )
        candidate = cand_map.get(slug)
        reason = ""
        if not candidate:
            reason = "候选已不可达（来源减少）"
        elif article.get("source_hash") != _source_hash(_source_rows_from_index(candidate, index)):
            reason = "来源内容已变化"
        if reason:
            stale.append({"slug": slug, "reason": reason})
            if fix:
                kb_store.mark_wiki_article_stale(slug)
                kb_store.wiki_log_change(slug, "lint", f"标记 stale：{reason}")
                fixed.append({"slug": slug, "action": "stale", "reason": reason})

    # 孤儿页（没有任何页面链到它）、薄页、引用越界
    orphans, thin, out_of_range = [], [], []
    for article in articles:
        slug = article["slug"]
        if not article.get("backlink_count"):
            orphans.append(slug)
        body = article.get("body_md") or ""
        sections = body.count("\n## ")
        if sections < 2 or len(body) < 600:
            thin.append({"slug": slug, "sections": sections, "chars": len(body)})
        limit_n = article.get("source_count") or 0
        bad = sorted({int(n) for n in re.findall(r"\[(\d+)\]", body) if int(n) > limit_n})
        if bad:
            out_of_range.append({"slug": slug, "citations": bad, "sources": limit_n})
    return {
        "mode": "ai" if kb_ai.is_configured() else "disabled",
        "stale": stale,
        "empty": empty,
        "missing_sources": missing,
        "orphans": orphans,
        "thin": thin,
        "out_of_range": out_of_range,
        "checked": len(articles),
        "fixed": fixed,
        "fix": fix,
    }


def restore_version(slug: str, version_id: int | None = None) -> dict:
    """回滚到历史版本（默认最近一版）。回滚本身也走 save，所以当前版会进历史。"""
    versions = kb_store.wiki_article_versions(slug, limit=5)
    if not versions:
        raise WikiError("没有可回滚的历史版本")
    pick = None
    if version_id:
        pick = next((item for item in versions if int(item["id"]) == int(version_id)), None)
    pick = pick or versions[0]
    detail = kb_store.wiki_article_detail(slug) or {}
    sources = [
        {"path": item["path"], "title": item.get("title") or item["path"]}
        for item in (detail.get("sources") or [])
    ]
    body = pick["body_md"] or ""
    catalog = _catalog(exclude_slug=slug)
    links = re.findall(r"\[\[wiki:([^\]|]+)", body)
    relations = relations_from_links(list(dict.fromkeys(links)), catalog, [])
    kb_store.save_wiki_article(
        slug,
        title=pick["title"] or detail.get("title") or slug,
        kind=detail.get("kind") or "topic",
        subject=detail.get("subject") or "",
        overview=pick["overview"] or "",
        body_md=pick["body_md"] or "",
        source_hash=pick["source_hash"] or detail.get("source_hash") or "",
        sources=sources,
        model=pick["model"] or "",
        takeaways=detail.get("takeaway_count") or 0,
        quality=float(pick["quality"] or 0),
        changes=[f"回滚到历史版本 #{pick['id']}"],
        links=[item["target"] for item in relations],
        relations=relations,
    )
    kb_store.wiki_log_change(slug, "restore", f"回滚到版本 #{pick['id']}（质量 {float(pick['quality'] or 0):.2f}）")
    return {"ok": True, "slug": slug, "restored": pick["id"], "quality": float(pick["quality"] or 0)}


def backfill_links(dry_run: bool = False) -> dict:
    """给还没有正文互链的旧文章补一节「相关页面」（按共享来源排序，最多 3 条）。

    只补一次：已经有 [[wiki:...]] 的文章跳过。这不是模型写的交叉引用，
    但能让老文章立刻进入网里，而不是继续当孤岛。
    """
    updated = 0
    skipped = 0
    items = kb_store.wiki_article_list(limit=500)["items"]
    for item in items:
        detail = kb_store.wiki_article_detail(item["slug"]) or {}
        body = detail.get("body_md") or ""
        if re.search(r"\[\[wiki:", body):
            skipped += 1
            continue
        related = [rel for rel in (detail.get("related") or []) if rel["slug"] != item["slug"]][:3]
        if not related:
            skipped += 1
            continue
        block = ["", "## 相关页面", ""]
        block += [
            f"- [[wiki:{rel['slug']}|{rel['title']}]]（共享 {rel['shared']} 篇来源）"
            for rel in related
        ]
        new_body = body.rstrip() + "\n" + "\n".join(block) + "\n"
        if dry_run:
            updated += 1
            continue
        kb_store.set_wiki_body(item["slug"], new_body, links=[rel["slug"] for rel in related])
        kb_store.wiki_log_change(item["slug"], "link", "回填相关页面 " + "、".join(r["slug"] for r in related))
        updated += 1
    return {"ok": True, "dry_run": dry_run, "updated": updated, "skipped": skipped}
