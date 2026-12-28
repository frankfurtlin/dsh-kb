"""dsh-kb 的 LLM Wiki：生成一篇 Wiki（一段式 / 两段式）与问答归档。"""

from __future__ import annotations

import hashlib
import json
import logging

from app import config
from app.services import kb_ai, kb_store
from . import conflicts, facts, notes as notes_mod, questions, runs
from .anchors import compute_anchors
from .candidates import _candidate, _slugify, _source_hash, _source_rows
from .parse import _parse_article, _parse_sections, _section_sources, normalize_links
from .errors import WikiError
from .prompt import _OUTLINE_SYSTEM, _SECTION_SYSTEM, _SYSTEM, _build_prompt, _catalog
from .quality import quality_score
from .relations import normalize_relations, relations_from_links
from .render import _write_markdown

logger = logging.getLogger("dsh-kb.wiki")

WIKI_VERSION = 1


def generate_two_stage(slug: str, force: bool = False, budget_tokens: int | None = None) -> dict:
    """两段式：先出大纲（每节标来源），再逐节写正文。

    长文更稳、可局部重写；代价是多几次模型调用。失败时由调用方回退到一段式。
    """
    candidate = _candidate(slug)
    if not candidate:
        raise WikiError(f"没有可达标的候选：{slug}（阈值 {config.WIKI_MIN_REPORTS} 篇）")
    if not kb_ai.is_configured():
        raise WikiError("AI 未配置：缺少 DSH AI 桥密钥（server/.ai-secret）")
    sources = _source_rows(candidate)
    if len(sources) < config.WIKI_MIN_REPORTS:
        raise WikiError(f"来源不足：{len(sources)} 篇")
    catalog = _catalog(exclude_slug=slug)
    now = kb_store._now()
    model = kb_ai.model_label()
    notes_map = notes_mod.notes_for([str(src.get("path") or "") for src in sources])
    run = runs.start("generate", article_slug=slug, total=1, budget_tokens=budget_tokens)

    try:
        outline = runs.chat_json(
            run,
            "generate",
            _OUTLINE_SYSTEM,
            _build_prompt(candidate, sources, catalog=catalog, notes=notes_map),
            max_tokens=config.WIKI_MAX_TOKENS,
        )
        sections = []
        for item in (outline.get("sections") or [])[:6]:
            if not isinstance(item, dict):
                continue
            heading = str(item.get("heading") or "").strip()
            if not heading:
                continue
            picked = [int(n) for n in (item.get("sources") or []) if str(n).isdigit()]
            picked = [n for n in picked if 1 <= n <= len(sources)] or list(range(1, min(len(sources), 6) + 1))
            sub_sources = [sources[n - 1] for n in picked]
            payload = runs.chat_json(
                run,
                "generate",
                _SECTION_SYSTEM,
                _build_prompt(candidate, sub_sources, catalog=None, notes=notes_map),
                max_tokens=max(1200, config.WIKI_MAX_TOKENS // 2),
            )
            body = str(payload.get("body") or "").strip()
            if body:
                sections.append({"heading": heading[:80], "body": body})
        if not sections:
            raise WikiError("两段式生成没有产出小节")

        article = {
            "title": str(outline.get("title") or candidate["subject"])[:120],
            "overview": str(outline.get("overview") or "").strip()[:2000],
            "sections": sections,
            "takeaways": [str(x).strip() for x in (outline.get("takeaways") or []) if str(x).strip()][:6],
            "body_md": "",
            "changes": [],
        }
        article["body_md"] = _assemble_body(candidate, article, model, now)
        result = _persist_article(slug, candidate, sources, article, catalog, model, now)
        if notes_map:
            result["notes_merged"] = notes_mod.merge_notes(slug)
        result["run_id"] = run["id"]
        result["tokens"] = int(run.get("spent_input") or 0) + int(run.get("spent_output") or 0)
        runs.finish(run, "done", detail={"slug": slug, "sources": len(sources)})
        return result
    except runs.BudgetExceeded as exc:
        runs.finish(run, "budget_exceeded", error=str(exc))
        raise
    except Exception as exc:
        runs.finish(run, "failed", error=str(exc))
        raise


def _rebuild_body(article: dict) -> str:
    """按当前 sections 重排正文（保留标题、元信息、结论）。"""
    title = article.get("title") or ""
    lines = []
    for line in (article.get("body_md") or "").splitlines():
        if line.startswith("## ") and not line.startswith("## 关键结论") and not line.startswith("## 时间线"):
            break
        lines.append(line)
    head = "\n".join(lines).rstrip()
    body = [head, ""]
    for section in article.get("sections") or []:
        body += [f"## {section['heading']}", "", section["body"], ""]
    if article.get("takeaways"):
        body += ["## 关键结论", ""] + [f"- {item}" for item in article["takeaways"]]
    return "\n".join(body).rstrip() + "\n"


def _assemble_body(candidate: dict, article: dict, model: str, now: str) -> str:
    meta = (
        f"> LLM Wiki · {'标签主题' if candidate['kind'] == 'topic' else '实体'}"
        f"「{candidate['subject']}」 · {len(article['sections'])} 节 · 两段式 · 模型 {model or '未知'} · {now[:10]}"
    )
    parts = [f"# {article['title']}", "", meta, "", article["overview"]]
    for section in article["sections"]:
        parts += ["", f"## {section['heading']}", "", section["body"]]
    if article.get("takeaways"):
        parts += ["", "## 关键结论", ""] + [f"- {item}" for item in article["takeaways"]]
    return "\n".join(parts).strip() + "\n"


def _persist_extras(slug: str, extras: dict | None, sources: list[dict]) -> dict:
    """保存模型产出的结构化事实/缺口/冲突；无内容时不碰表。"""
    out = {"facts": 0, "superseded": 0, "fact_conflicts": 0, "questions": 0, "conflicts": 0}
    if not isinstance(extras, dict):
        return out
    if extras.get("facts"):
        saved = facts.save_facts(slug, extras.get("facts"), sources)
        out["facts"] = saved.get("facts", 0)
        out["superseded"] = saved.get("superseded", 0)
        out["fact_conflicts"] = saved.get("conflicts", 0)
    if extras.get("questions"):
        out["questions"] = questions.save_questions(slug, extras.get("questions"), sources)
    if extras.get("conflicts"):
        out["conflicts"] = len(conflicts.save_conflicts(slug, extras.get("conflicts"), sources))
    return out


def _persist_article(slug, candidate, sources, article, catalog, model, now, extras=None) -> dict:
    """落库 + 质量/锚点/关系/版本，两个入口共用。"""
    article["body_md"], links = normalize_links(article["body_md"], catalog, slug)
    relations = relations_from_links(links, catalog, [])
    anchors = compute_anchors(article["body_md"], sources)
    quality = quality_score(article, sources, links)
    hashes = {src["path"]: hashlib.sha1((src.get("text") or "").encode("utf-8")).hexdigest()[:16]
              for src in sources}
    kb_store.save_wiki_article(
        slug, title=article["title"], kind=candidate["kind"], subject=candidate["subject"],
        overview=article["overview"], body_md=article["body_md"], source_hash=_source_hash(sources),
        sources=sources, model=model, takeaways=len(article.get("takeaways") or []),
        quality=quality["score"], changes=article.get("changes") or [], links=links,
        relations=relations, citation_anchors=anchors, source_hashes=hashes,
    )
    kb_store.record_wiki_job(slug, "done")
    saved_extras = _persist_extras(slug, extras, sources)
    return {"ok": True, "slug": slug, "title": article["title"], "sources": len(sources),
            "sections": len(article["sections"]), "quality": quality["score"],
            "links": len(links), "relations": len(relations), "anchors": len(anchors),
            **saved_extras}


def generate(
    slug: str,
    force: bool = False,
    two_stage: bool | None = None,
    budget_tokens: int | None = None,
) -> dict:
    """生成/重写一篇文章。two_stage=None 时看 config.WIKI_TWO_STAGE。

    重写时做章节级增量：来源指纹没变的小节原文保留，只让模型重写受影响的部分。
    """
    use_two_stage = config.WIKI_TWO_STAGE if two_stage is None else bool(two_stage)
    if use_two_stage:
        try:
            return generate_two_stage(slug, force=force, budget_tokens=budget_tokens)
        except runs.BudgetExceeded as exc:
            raise WikiError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - 两段式失败退回一段式
            logger.warning("两段式生成失败（%s），退回一段式", exc)
    candidate = _candidate(slug)
    if not candidate:
        raise WikiError(f"没有可达标的候选：{slug}（阈值 {config.WIKI_MIN_REPORTS} 篇）")
    if not kb_ai.is_configured():
        raise WikiError("AI 未配置：缺少 DSH AI 桥密钥（server/.ai-secret）")
    sources = _source_rows(candidate)
    if len(sources) < config.WIKI_MIN_REPORTS:
        raise WikiError(f"来源不足：{len(sources)} 篇（阈值 {config.WIKI_MIN_REPORTS}）")
    source_hash = _source_hash(sources)

    existing = kb_store.wiki_article_detail(slug)
    if existing and not force and existing.get("source_hash") == source_hash and existing.get("state") == "live":
        return {"ok": True, "slug": slug, "skipped": True, "reason": "hash 命中", "title": existing["title"]}

    kb_store.record_wiki_job(slug, "running")

    catalog = _catalog(exclude_slug=slug)
    notes_map = notes_mod.notes_for([str(src.get("path") or "") for src in sources])
    run = runs.start("generate", article_slug=slug, total=1, budget_tokens=budget_tokens)
    previous = kb_store.wiki_article_detail(slug) if existing else None
    kept: dict[str, str] = {}
    if previous and previous.get("source_hashes"):
        try:
            old_hashes = json.loads(previous["source_hashes"])
        except ValueError:
            old_hashes = {}
        new_hashes = {src["path"]: hashlib.sha1((src.get("text") or "").encode("utf-8")).hexdigest()[:16]
                      for src in sources}
        changed = {path for path in set(old_hashes) | set(new_hashes)
                   if old_hashes.get(path) != new_hashes.get(path)}
        old_paths = [src["path"] for src in previous.get("sources") or []]
        for section in _parse_sections(previous.get("body_md") or ""):
            picked = _section_sources(section["body"], len(old_paths))
            paths = {old_paths[n - 1] for n in picked if n - 1 < len(old_paths)}
            if picked and paths and not (paths & changed):
                kept[section["heading"]] = section["body"]

    def _call(sources_in: list[dict], max_tokens: int) -> dict:
        return runs.chat_json(
            run,
            "generate",
            _SYSTEM,
            _build_prompt(
                candidate, sources_in, catalog=catalog, previous=previous, notes=notes_map
            ),
            max_tokens=max_tokens,
        )

    try:
        try:
            payload = _call(sources, config.WIKI_MAX_TOKENS)
        except runs.BudgetExceeded:
            raise
        except Exception as first_error:  # 推理模型偶尔把 token 全花在思考上 → 加预算 + 缩来源重试一次
            logger.warning("wiki 首次生成失败（%s），加大 token 预算重试", first_error)
            payload = _call(sources[: min(6, len(sources))], max(config.WIKI_MAX_TOKENS * 2, 4000))
        now = kb_store._now()
        model = kb_ai.model_label()
        article = _parse_article(candidate, payload, model, now)
        if kept:
            restored = 0
            for section in article["sections"]:
                if section["heading"] in kept:
                    section["body"] = kept[section["heading"]]
                    restored += 1
            if restored:
                article["changes"] = (article.get("changes") or []) + [
                    f"{restored} 个小节来源未变，保留原文"
                ]
                article["body_md"] = _rebuild_body(article)
        dated = sorted((src for src in sources if src.get("date")), key=lambda src: src["date"])
        if len(dated) >= 2:
            lines = ["", "## 时间线", ""]
            lines += [f"- {src['date']} · {src['title']}" for src in dated]
            article["body_md"] = article["body_md"].rstrip() + "\n" + "\n".join(lines) + "\n"
        article["body_md"], links = normalize_links(article["body_md"], catalog, slug)
        relations = normalize_relations(payload.get("relations") or [], catalog, slug)
        relations = relations_from_links(links, catalog, relations)
        anchors = compute_anchors(article["body_md"], sources)
        quality = quality_score(article, sources, links)
        # 质量守卫：新版本明显更差就保留旧版（V2 的 supersession 反例——别用差的覆盖好的）
        kept = float((existing or {}).get("quality") or 0)
        if existing and existing.get("state") == "live" and kept >= 0.5 and quality["score"] + 0.15 < kept:
            kb_store.record_wiki_job(slug, "done")
            kb_store.wiki_log_change(
                slug, "reject",
                f"新版本质量 {quality['score']:.2f} 明显低于现值 {kept:.2f}，保留旧版",
            )
            result = {
                "ok": True, "slug": slug, "skipped": True,
                "reason": "新版本质量更低，已保留旧版",
                "quality": quality["score"], "kept_quality": kept,
                "title": existing.get("title") or "",
            }
            runs.finish(run, "done", detail=result)
            return result
        kb_store.save_wiki_article(
            slug,
            title=article["title"],
            kind=candidate["kind"],
            subject=candidate["subject"],
            overview=article["overview"],
            body_md=article["body_md"],
            source_hash=source_hash,
            sources=sources,
            model=model,
            takeaways=len(article["takeaways"]),
            quality=quality["score"],
            changes=article.get("changes") or [],
            links=links,
            relations=relations,
            citation_anchors=anchors,
            source_hashes={src["path"]: hashlib.sha1((src.get("text") or "").encode("utf-8")).hexdigest()[:16]
                           for src in sources},
        )
        extras = {
            "facts": article.get("facts") or [],
            "questions": article.get("questions") or [],
            "conflicts": article.get("conflicts") or [],
        }
        saved_extras = _persist_extras(slug, extras, sources)
        _write_markdown(slug, article, sources)
        if notes_map:
            saved_extras["notes"] = notes_mod.merge_notes(slug)
        logger.info("wiki 文章已生成：%s（%s 篇来源，%s 节）", slug, len(sources), len(article["sections"]))
        result = {
            "ok": True,
            "slug": slug,
            "title": article["title"],
            "sources": len(sources),
            "sections": len(article["sections"]),
            "takeaways": len(article["takeaways"]),
            "quality": quality["score"],
            "links": len(links),
            "relations": len(relations),
            "anchors": len(anchors),
            "model": model,
            **saved_extras,
            "run_id": run["id"],
            "tokens": int(run.get("spent_input") or 0) + int(run.get("spent_output") or 0),
        }
        runs.finish(run, "done", detail={"slug": slug, "quality": quality["score"]})
        if config.WIKI_VERIFY_ON_GENERATE:
            try:
                from .verify import verify_article

                result["verification"] = verify_article(slug, force=True)
            except Exception as verify_error:  # noqa: BLE001 - 自动回验失败不影响生成
                logger.warning("自动回验失败 %s：%s", slug, verify_error)
        return result
    except runs.BudgetExceeded as exc:
        runs.finish(run, "budget_exceeded", error=str(exc))
        kb_store.record_wiki_job(slug, "failed", f"BudgetExceeded: {exc}")
        raise WikiError(str(exc)) from exc
    except Exception as exc:  # 记录失败，交给下一轮重试
        if run.get("state") == "running":
            runs.finish(run, "failed", error=str(exc))
        kb_store.record_wiki_job(slug, "failed", f"{type(exc).__name__}: {exc}")
        logger.warning("wiki 文章生成失败 %s：%s", slug, exc)
        raise WikiError(str(exc)) from exc


def save_answer(question: str, answer_md: str, sources: list[dict], model: str = "") -> dict:
    """把一次问答存成 wiki 页（Karpathy：好答案应该回流成知识，而不是消失在聊天里）。"""
    question = (question or "").strip()
    answer_md = (answer_md or "").strip()
    if not question or not answer_md:
        raise WikiError("问题和答案都不能为空")
    slug = "answer-" + _slugify(question)[:40] + "-" + str(abs(hash(question)) % 10000)
    now = kb_store._now()
    body = [
        f"# {question[:80]}",
        "",
        f"> 问答归档 · {now[:10]} · {len(sources)} 篇来源 · 模型 {model or '未知'}",
        "",
        answer_md,
    ]
    if sources:
        body += ["", "## 来源", ""]
        body += [f"- [{src['n']}] {src.get('title') or src.get('path')}" for src in sources]
    body_md = "\n".join(body) + "\n"
    catalog = _catalog()
    body_md, links = normalize_links(body_md, catalog, slug)
    quality = quality_score({"sections": [], "body_md": body_md}, sources, links)
    kb_store.save_wiki_article(
        slug,
        title=question[:80],
        kind="answer",
        subject=question[:60],
        overview=answer_md.replace("\n", " ")[:260],
        body_md=body_md,
        source_hash="",
        sources=[{"path": src["path"], "title": src.get("title") or src["path"]} for src in sources],
        model=model,
        takeaways=0,
        quality=quality["score"],
        changes=["问答归档"],
        links=links,
    )
    kb_store.wiki_log_change(slug, "answer", question[:200])
    return {"ok": True, "slug": slug, "title": question[:80], "quality": quality["score"]}
