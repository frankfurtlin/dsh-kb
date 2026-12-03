"""LLM Wiki（P12/P13）：由 DSH 默认模型撰写的知识长文，与知识图谱分层。

分工：
- 图谱（`kb_graph.py`）= 节点 + 共现边 + PPR：回答「谁和谁相关、从 A 能走到哪些报告」；
- 本模块 = AI 撰写的文章：回答「这个主题/实体目前我知道什么、各来源怎么说」。
  每篇带 [n] 来源引用、生成模型与时间、来源 hash（用于增量重写），并支持 lint。

数据：
- `wiki_article`（一篇文章一行）、`wiki_article_source`（[n] → 报告路径）、
  `wiki_article_job`（生成队列）；
- markdown 同时写到 `WIKI_ARTICLES_DIR`（默认 `<插件根>/wiki/`），可直接当 Obsidian vault 打开。

生成策略（按用户选择）：后台低频增量 + 手动「重新生成」。
候选来自标签覆盖数 ≥ `WIKI_MIN_REPORTS` 的主题，以及 AI 实体聚合同样的阈值；
每篇最多引用 `WIKI_MAX_SOURCES` 篇报告，来源摘要按 `WIKI_SOURCE_CHARS` 截断。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path

from app import config
from app.services import kb_ai, kb_store

logger = logging.getLogger("dsh-kb.wiki")

WIKI_VERSION = 1
_SYSTEM = (
    "你是知识库编辑，负责把多篇来源报告综合成一篇中文 Wiki 文章。"
    "只输出 JSON 对象，字段："
    '{"title": "文章标题",'
    ' "overview": "150-250 字的总览，概括这批来源的核心结论",'
    ' "sections": [{"heading": "小节标题", "body": "150-400 字，引用来源处写 [n]"}],'
    ' "takeaways": ["3-5 条关键结论"],'
    ' "changes": ["这次重写相对上一版改了什么，1-3 条；首次生成留空"]}。'
    "要求：只使用给定来源里的事实与数字，不要编造；[n] 必须对应给定来源编号；"
    "小节 2-5 个；语言简洁、面向决策，不要空话。"
    "「已有页面」里的条目可以在正文里用 [[wiki:slug|标题]] 交叉引用，"
    "只在确实相关时引用，最多 4 处。"
)


class WikiError(RuntimeError):
    """文章生成失败（候选不存在、模型不可用、输出非法）。"""


# ---------- 候选 ----------


def _slugify(text: str) -> str:
    text = (text or "").strip().lower()
    text = re.sub(r"[\s/\\]+", "-", text)
    text = re.sub(r"[^0-9a-z\u4e00-\u9fa5._-]+", "", text)
    return text.strip("-.") or "untitled"


def _candidates() -> list[dict]:
    """按覆盖报告数生成候选：主题（标签）与实体（AI 抽取）两类。"""
    conn = kb_store.connect()
    try:
        topic_rows = conn.execute(
            """
            SELECT t.name AS name, COUNT(*) AS n, MAX(r.date) AS latest
            FROM report_tags rt
            JOIN tags t ON t.id = rt.tag_id
            JOIN reports r ON r.id = rt.report_id
            GROUP BY t.name HAVING n >= ?
            ORDER BY n DESC, name
            """,
            (config.WIKI_MIN_REPORTS,),
        ).fetchall()
        report_rows = conn.execute(
            "SELECT path, title, date, category, summary, summary_ai, entities, body FROM reports"
        ).fetchall()
    finally:
        conn.close()

    entities: dict[str, dict] = {}
    for row in report_rows:
        try:
            items = json.loads(row["entities"] or "[]")
        except ValueError:
            items = []
        for item in items if isinstance(items, list) else []:
            name = (item.get("name") if isinstance(item, dict) else str(item)) or ""
            name = re.sub(r"\s+", " ", name).strip()
            if len(name) < 2:
                continue
            slot = entities.setdefault(name, {"name": name, "paths": [], "latest": ""})
            if row["path"] not in slot["paths"]:
                slot["paths"].append(row["path"])
            if row["date"] and row["date"] > slot["latest"]:
                slot["latest"] = row["date"]

    candidates = [
        {
            "slug": f"topic-{_slugify(row['name'])}",
            "kind": "topic",
            "subject": row["name"],
            "count": row["n"],
            "latest": row["latest"] or "",
        }
        for row in topic_rows
        if len(row["name"]) >= 2
    ]
    candidates += [
        {
            "slug": f"entity-{_slugify(item['name'])}",
            "kind": "entity",
            "subject": item["name"],
            "count": len(item["paths"]),
            "latest": item["latest"],
        }
        for item in entities.values()
        if len(item["paths"]) >= config.WIKI_MIN_REPORTS
    ]
    candidates.sort(key=lambda c: (-c["count"], c["subject"]))
    return candidates


def candidates(limit: int = 20) -> list[dict]:
    return _candidates()[: max(1, limit)]


def _candidate(slug: str) -> dict | None:
    for item in _candidates():
        if item["slug"] == slug:
            return item
    return None


# ---------- 来源 ----------


def _source_rows(candidate: dict) -> list[dict]:
    conn = kb_store.connect()
    try:
        if candidate["kind"] == "topic":
            rows = conn.execute(
                """
                SELECT r.path, r.title, r.date, r.category, r.summary, r.summary_ai, r.entities,
                       r.body, r.content_hash
                FROM report_tags rt
                JOIN tags t ON t.id = rt.tag_id
                JOIN reports r ON r.id = rt.report_id
                WHERE t.name = ?
                ORDER BY r.date DESC, r.path
                LIMIT ?
                """,
                (candidate["subject"], config.WIKI_MAX_SOURCES),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT path, title, date, category, summary, summary_ai, entities, body, content_hash "
                "FROM reports ORDER BY date DESC, path"
            ).fetchall()
    finally:
        conn.close()

    result = []
    needle = candidate["subject"]
    for row in rows:
        if candidate["kind"] == "entity":
            try:
                items = json.loads(row["entities"] or "[]")
            except ValueError:
                items = []
            names = {
                re.sub(r"\s+", " ", (item.get("name") if isinstance(item, dict) else str(item)) or "").strip()
                for item in (items if isinstance(items, list) else [])
            }
            if needle not in names:
                continue
        result.append(
            {
                "path": row["path"],
                "title": row["title"],
                "date": row["date"],
                "category": row["category"],
                "text": (row["summary_ai"] or row["summary"] or row["body"] or "")[
                    : config.WIKI_SOURCE_CHARS
                ],
                "content_hash": row["content_hash"] or "",
            }
        )
        if len(result) >= config.WIKI_MAX_SOURCES:
            break
    return result


def _source_hash(sources: list[dict]) -> str:
    payload = "\n".join(f"{src['path']}:{src['content_hash'] or src['title']}" for src in sources)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


# ---------- 生成 ----------


def _catalog(exclude_slug: str = "", limit: int = 24) -> list[dict]:
    """已有的其它页面，给模型做交叉引用用（V2：index 是模型导航的入口）。"""
    try:
        items = kb_store.wiki_article_list(limit=60, include_archived=False)["items"]
    except Exception:
        return []
    out = []
    for item in items:
        if item["slug"] == exclude_slug:
            continue
        out.append({
            "slug": item["slug"],
            "title": item["title"],
            "kind": item["kind"],
            "overview": (item.get("overview") or "").strip()[:60],
        })
        if len(out) >= limit:
            break
    return out


def _build_prompt(
    candidate: dict,
    sources: list[dict],
    catalog: list[dict] | None = None,
    previous: dict | None = None,
) -> str:
    kind_label = "标签主题" if candidate["kind"] == "topic" else "实体"
    lines = [
        f"主题：{candidate['subject']}",
        f"类型：{kind_label}，共 {len(sources)} 篇来源报告。",
        "",
        "来源列表：",
    ]
    for index, src in enumerate(sources, start=1):
        lines.append(f"[{index}] {src['title']}（{src['date'] or '无日期'} · {src['category']}）")
        if src["text"]:
            lines.append(src["text"].replace("\n", " ")[: config.WIKI_SOURCE_CHARS])
        lines.append("")

    if catalog:
        lines.append("已有页面（可交叉引用，格式 [[wiki:slug|标题]]）：")
        for item in catalog:
            suffix = f" —— {item['overview']}" if item.get("overview") else ""
            lines.append(f"- [[wiki:{item['slug']}|{item['title']}]]{suffix}")
        lines.append("")

    if previous:
        lines += [
            "上一版内容（写于 %s，%s 篇来源）：" % (previous.get("generated_at", "")[:10] or "未知", previous.get("source_count", 0)),
            (previous.get("body_md") or "")[:2500],
            "",
            "这次是增量重写：保留上一版里仍然成立的结论，只补充/修正新来源带来的信息，",
            "并在 changes 里用 1-3 条说明改了什么（不要整篇推翻重来）。",
        ]
    return "\n".join(lines)


def _parse_article(candidate: dict, payload: dict, model: str, now: str) -> dict:
    title = str(payload.get("title") or "").strip() or candidate["subject"]
    overview = str(payload.get("overview") or "").strip()
    sections = []
    for item in (payload.get("sections") or []) if isinstance(payload.get("sections") or [], list) else []:
        if not isinstance(item, dict):
            continue
        heading = str(item.get("heading") or "").strip()
        body = str(item.get("body") or "").strip()
        if heading and body:
            sections.append({"heading": heading[:80], "body": body})
    takeaways = [
        str(item).strip()
        for item in (payload.get("takeaways") or [])
        if str(item).strip()
    ][:6]
    changes = [
        str(item).strip()
        for item in (payload.get("changes") or [])
        if str(item).strip()
    ][:4] if isinstance(payload.get("changes") or [], list) else []
    if not overview and not sections:
        raise WikiError("模型输出缺少 overview 与 sections")

    meta = (
        f"> LLM Wiki · {'标签主题' if candidate['kind'] == 'topic' else '实体'}"
        f"「{candidate['subject']}」 · {len(sections)} 节 · 模型 {model or '未知'} · {now[:10]}"
    )
    parts = [f"# {title}", "", meta, "", overview]
    for section in sections:
        parts += ["", f"## {section['heading']}", "", section["body"]]
    if takeaways:
        parts += ["", "## 关键结论", ""]
        parts += [f"- {item}" for item in takeaways]
    body_md = "\n".join(parts).strip() + "\n"
    return {
        "title": title[:120],
        "overview": overview[:2000],
        "body_md": body_md,
        "sections": sections,
        "takeaways": takeaways,
        "changes": changes,
    }


_LINK = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")


def normalize_links(body_md: str, catalog: list[dict], self_slug: str) -> tuple[str, list[str]]:
    """把正文里的 [[slug]] / [[slug|文字]] 规范成 [[wiki:slug|文字]]，返回用到的 slug。

    模型可能写裸 slug，也可能写 wiki: 前缀；认不出来的（不在目录里）退化成纯文本，
    避免渲染出死链。
    """
    titles = {item["slug"]: item["title"] for item in catalog}
    used: list[str] = []

    def repl(match: re.Match) -> str:
        target = match.group(1).strip()
        label = (match.group(2) or "").strip()
        slug = target[len("wiki:"):] if target.startswith("wiki:") else target
        if slug == self_slug or slug not in titles:
            return label or target
        if slug not in used:
            used.append(slug)
        return f"[[wiki:{slug}|{label or titles[slug]}]]"

    return _LINK.sub(repl, body_md), used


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


def generate(slug: str, force: bool = False) -> dict:
    """生成/重写一篇文章。返回 {ok, slug, skipped, ...}。"""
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
    previous = kb_store.wiki_article_detail(slug) if existing else None

    def _call(sources_in: list[dict], max_tokens: int) -> dict:
        return kb_ai.chat_json(
            _SYSTEM,
            _build_prompt(candidate, sources_in, catalog=catalog, previous=previous),
            max_tokens=max_tokens,
        )

    try:
        try:
            payload = _call(sources, config.WIKI_MAX_TOKENS)
        except Exception as first_error:  # 推理模型偶尔把 token 全花在思考上 → 加预算 + 缩来源重试一次
            logger.warning("wiki 首次生成失败（%s），加大 token 预算重试", first_error)
            payload = _call(sources[: min(6, len(sources))], max(config.WIKI_MAX_TOKENS * 2, 4000))
        now = kb_store._now()
        model = kb_ai.model_label()
        article = _parse_article(candidate, payload, model, now)
        dated = sorted((src for src in sources if src.get("date")), key=lambda src: src["date"])
        if len(dated) >= 2:
            lines = ["", "## 时间线", ""]
            lines += [f"- {src['date']} · {src['title']}" for src in dated]
            article["body_md"] = article["body_md"].rstrip() + "\n" + "\n".join(lines) + "\n"
        article["body_md"], links = normalize_links(article["body_md"], catalog, slug)
        quality = quality_score(article, sources, links)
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
        )
        _write_markdown(slug, article, sources)
        logger.info("wiki 文章已生成：%s（%s 篇来源，%s 节）", slug, len(sources), len(article["sections"]))
        return {
            "ok": True,
            "slug": slug,
            "title": article["title"],
            "sources": len(sources),
            "sections": len(article["sections"]),
            "takeaways": len(article["takeaways"]),
            "quality": quality["score"],
            "links": len(links),
            "model": model,
        }
    except Exception as exc:  # 记录失败，交给下一轮重试
        kb_store.record_wiki_job(slug, "failed", f"{type(exc).__name__}: {exc}")
        logger.warning("wiki 文章生成失败 %s：%s", slug, exc)
        raise WikiError(str(exc)) from exc


def _write_markdown(slug: str, article: dict, sources: list[dict]) -> None:
    pages = Path(config.WIKI_DIR) / "articles"
    pages.mkdir(parents=True, exist_ok=True)
    lines = [article["body_md"].strip(), "", "## 来源", ""]
    for index, src in enumerate(sources, start=1):
        lines.append(
            f"{index}. [{src['title']}](reports/{src['path']}) — {src['date'] or '无日期'} · {src['category']}"
        )
    (pages / f"{slug}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    _write_index()


def _write_index() -> None:
    stats_row = kb_store.wiki_article_stats()
    listing = kb_store.wiki_article_list(limit=200)
    lines = [
        "# LLM Wiki",
        "",
        f"> {stats_row['articles']} 篇文章 · 来源 {stats_row['sources']} 条 · 过期 {stats_row['stale']} 篇",
        "",
    ]
    for item in listing["items"]:
        lines.append(
            f"- [{item['title']}](articles/{item['slug']}.md) — {item['source_count']} 篇来源 · {item['state']}"
        )
    Path(config.WIKI_DIR).mkdir(parents=True, exist_ok=True)
    (Path(config.WIKI_DIR) / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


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


# ---------- 读取/体检 ----------


def stats() -> dict:
    raw = kb_store.wiki_article_stats()
    configured = kb_ai.is_configured()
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
    return kb_store.wiki_article_detail(slug)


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
    """
    stale, empty, missing = [], [], []
    fixed: list[dict] = []
    known_paths = kb_store.existing_paths()
    for article in kb_store.wiki_articles_live():
        detail = kb_store.wiki_article_detail(article["slug"]) or {}
        sources = detail.get("sources") or []
        if not sources:
            empty.append(article["slug"])
            if fix:
                kb_store.archive_wiki_article(article["slug"])
                kb_store.wiki_log_change(article["slug"], "archive", "lint：没有来源")
                fixed.append({"slug": article["slug"], "action": "archive", "reason": "没有来源"})
            continue
        gone = [src["path"] for src in sources if src["path"] not in known_paths]
        if gone:
            missing.extend({"slug": article["slug"], "path": path} for path in gone)
        candidate = _candidate(article["slug"])
        reason = ""
        if not candidate:
            reason = "候选已不可达（来源减少）"
        elif article.get("source_hash") != _source_hash(_source_rows(candidate)):
            reason = "来源内容已变化"
        if reason:
            stale.append({"slug": article["slug"], "reason": reason})
            if fix and article.get("state") == "live":
                kb_store.mark_wiki_article_stale(article["slug"])
                kb_store.wiki_log_change(article["slug"], "lint", f"标记 stale：{reason}")
                fixed.append({"slug": article["slug"], "action": "stale", "reason": reason})
    return {
        "mode": "ai" if kb_ai.is_configured() else "disabled",
        "stale": stale,
        "empty": empty,
        "missing_sources": missing,
        "checked": len(kb_store.wiki_articles_live()),
        "fixed": fixed,
        "fix": fix,
    }


# ---------- 生命周期：衰减排序 / 索引 / 日志 ----------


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
    items = kb_store.wiki_article_list(limit=limit, include_archived=False)["items"]
    for item in items:
        item["retention"] = retention(item)
        item["score"] = page_score(item)
    items.sort(key=lambda item: item["score"], reverse=True)
    return items


def index_markdown(prefix: str = "") -> str:
    """index.md：给人看、也给模型当导航目录（V2：index 是模型的地图）。"""
    items = ranked_articles(limit=400)
    topics = [item for item in items if item.get("kind") == "topic"]
    entities = [item for item in items if item.get("kind") == "entity"]
    answers = [item for item in items if item.get("kind") == "answer"]
    lines = [
        "# LLM Wiki 索引",
        "",
        f"{len(items)} 篇文章 · {sum(int(item.get('source_count') or 0) for item in items)} 篇来源引用 · "
        f"更新于 {kb_store._now()[:16].replace('T', ' ')}",
        "",
        "由模型综合多篇来源报告写成，每段 [n] 对应末尾来源。引用格式 [[wiki:slug|标题]]。",
        "",
    ]
    for title, group in (("主题", topics), ("实体", entities), ("问答归档", answers)):
        if not group:
            continue
        lines.append(f"## {title}（{len(group)}）")
        lines.append("")
        for item in group:
            overview = (item.get("overview") or "").replace("\n", " ").strip()[:90]
            lines.append(
                f"- [{item['title']}]({prefix}wiki/{item['slug']}) — {overview}"
                f" · {item['source_count']} 篇来源 · 质量 {float(item.get('quality') or 0):.2f}"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def log_markdown(limit: int = 200) -> str:
    """log.md：追加式变更日志，`grep "^## \[" log.md | tail -5` 就能看最近动作。"""
    rows = kb_store.wiki_change_log(limit=limit)
    lines = ["# 变更日志", "", f"最近 {len(rows)} 条（最新的在最上面）。", ""]
    for row in rows:
        stamp = (row.get("created_at") or "")[:16].replace("T", " ")
        lines.append(f"## [{stamp}] {row.get('action') or 'change'} | {row.get('slug') or '-'}")
        detail = (row.get("detail") or "").strip()
        if detail:
            lines.append(f"- {detail}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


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
