"""LLM Wiki 接口与浏览页（P13）：模型撰写的知识长文。

- API：`/api/wiki/articles`、`/api/wiki/article/{slug}`、`/api/wiki/stats`、
  `/api/wiki/lint`、`POST /api/wiki/compile`；
- HTML：`/wiki/` 索引（文章卡片 + 「生成/重新生成」按钮）、`/wiki/{slug}` 文章页
  （[n] 引用跳到页尾来源列表）。

文章由 `services/kb_wiki.py` 生成：后台按 source_hash 增量、或手动触发。
"""

from __future__ import annotations

import html as html_lib
import json as json_lib
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel

from app.api.routes import wiki_sections as sections
from app.api.routes.graph import render_markdown
from app.api.routes.page_shell import page_head_html, render_page
from app.config import ROUTE_PREFIX
from app.services import kb_ai, kb_graph, kb_store, kb_wiki
from app.services.kb_wiki import WikiError

router = APIRouter()


class CompileBody(BaseModel):
    slug: str = ""
    limit: int = 1
    force: bool = False
    two_stage: bool = False


class VerifyBody(BaseModel):
    slug: str = ""
    limit: int = 1
    force: bool = False
    budget_tokens: int | None = None


class NotesBody(BaseModel):
    limit: int = 5
    force: bool = False
    budget_tokens: int | None = None


class ResolveQuestionsBody(BaseModel):
    slug: str = ""
    limit: int = 5
    budget_tokens: int | None = None


class WikiAskBody(BaseModel):
    question: str = ""
    limit: int = 6
    budget_tokens: int | None = None


class WikiEvalBody(BaseModel):
    questions: list[str] = []
    limit: int = 6
    budget_tokens: int | None = None


class WikiAnswerSource(BaseModel):
    path: str = ""
    title: str = ""


class WikiAnswerBody(BaseModel):
    question: str = ""
    answer: str = ""
    sources: list[WikiAnswerSource] = []


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"ok": False, "error": message})


def _prefix(request: Request) -> str:
    """根据访问路径决定内链前缀：DSH iframe 用 /kb，直连后端用空。"""
    path = request.url.path
    if path.startswith(ROUTE_PREFIX + "/"):
        return ROUTE_PREFIX
    return ""


# ---------- API ----------


@router.get("/api/wiki/articles")
def wiki_articles(kind: str = "", q: str = "", limit: int = 50, offset: int = 0,
                  include_archived: bool = False):
    return kb_wiki.article_list(
        kind=kind, q=q, limit=min(max(limit, 1), 200), offset=max(offset, 0),
        include_archived=include_archived,
    )


@router.get("/api/wiki/article/{slug:path}")
def wiki_article(slug: str):
    article = kb_wiki.article_detail(slug)
    if not article:
        return _error(404, "wiki 文章不存在")
    return article


@router.get("/api/wiki/stats")
def wiki_stats():
    return kb_wiki.stats()


@router.get("/api/wiki/archive-stale")
def wiki_archive_preview():
    """预览：阈值提高后有多少文章会被归档（不写库）。"""
    return kb_wiki.archive_below_threshold(dry_run=True)


@router.post("/api/wiki/archive-stale")
def wiki_archive_stale():
    return kb_wiki.archive_below_threshold(dry_run=False)


@router.get("/api/wiki/lint")
def wiki_lint(fix: bool = False):
    """体检；fix=1 时自动归档孤儿页、标记 stale（自愈 lint）。"""
    return kb_wiki.lint(fix=fix)


@router.get("/api/wiki/compile/stream")
def wiki_compile_stream(slug: str = "", limit: int = 1, force: bool = False):
    """SSE 版生成：前端可以实时看到「开始 → 完成/失败」，不必干等一分钟。"""
    import queue
    import threading

    events: "queue.Queue[tuple[str, dict]]" = queue.Queue()

    def worker() -> None:
        try:
            if slug:
                result = kb_wiki.generate(slug, force=force)
            else:
                result = kb_wiki.build_pending(limit=max(1, min(limit, 5)), force=force)
            events.put(("done", result if isinstance(result, dict) else {"ok": True, "result": result}))
        except Exception as exc:  # noqa: BLE001 - 生成失败要回给前端，不是 500
            events.put(("error", {"ok": False, "error": str(exc)[:300]}))

    def stream():
        start = {"slug": slug, "limit": limit, "force": force}
        yield f"event: start\ndata: {json_lib.dumps(start, ensure_ascii=False)}\n\n"
        threading.Thread(target=worker, daemon=True).start()
        while True:
            kind, payload = events.get()
            yield f"event: {kind}\ndata: {json_lib.dumps(payload, ensure_ascii=False)}\n\n"
            if kind in ("done", "error"):
                break

    return StreamingResponse(stream(), media_type="text/event-stream")


@router.post("/api/wiki/compile")
def wiki_compile(body: CompileBody | None = None):
    body = body or CompileBody()
    if kb_wiki.stats().get("mode") != "ai":
        return _error(503, "AI 未配置：缺少 DSH AI 桥密钥（server/.ai-secret）")
    try:
        if body.slug:
            return kb_wiki.generate(body.slug, force=body.force,
                                    two_stage=body.two_stage or None)
        return kb_wiki.build_pending(limit=max(1, min(body.limit, 10)), force=body.force)
    except WikiError as exc:
        return _error(400, str(exc))


@router.get("/api/wiki/facts/{slug:path}")
def wiki_facts_api(slug: str):
    detail = kb_wiki.article_detail(slug)
    if not detail:
        return _error(404, "wiki 文章不存在")
    return {
        "ok": True,
        "slug": slug,
        "facts": detail.get("facts") or [],
        "fact_history": detail.get("fact_history") or [],
        "questions": detail.get("questions") or [],
        "conflicts": detail.get("conflicts") or [],
        "verification": detail.get("verification"),
    }


@router.post("/api/wiki/verify")
def wiki_verify(body: VerifyBody | None = None):
    body = body or VerifyBody()
    if not kb_ai.is_configured():
        return _error(503, "AI 未配置：缺少 DSH AI 桥密钥（server/.ai-secret）")
    if body.slug:
        try:
            return kb_wiki.verify_article(
                body.slug, force=body.force, budget_tokens=body.budget_tokens
            )
        except WikiError as exc:
            return _error(400, str(exc))
    return kb_wiki.verify_pages(
        limit=body.limit,
        force=body.force,
        budget_tokens=body.budget_tokens,
    )


@router.get("/api/wiki/questions")
def wiki_questions_api(status: str = "", slug: str = "", limit: int = 200):
    statuses = (
        (status,)
        if status in ("open", "resolved", "unresolvable")
        else ("open", "unresolvable")
    )
    return {
        "ok": True,
        "items": kb_wiki.list_questions(
            article_slug=slug, statuses=statuses, limit=max(1, min(limit, 500))
        ),
    }


@router.post("/api/wiki/questions/resolve")
def wiki_questions_resolve(body: ResolveQuestionsBody | None = None):
    body = body or ResolveQuestionsBody()
    return kb_wiki.resolve_questions(
        limit=body.limit, slug=body.slug, budget_tokens=body.budget_tokens
    )


@router.get("/api/wiki/conflicts")
def wiki_conflicts_api(status: str = "", slug: str = "", limit: int = 200):
    statuses = (
        (status,)
        if status in ("open", "resolved", "ignored")
        else ("open",)
    )
    return {
        "ok": True,
        "items": kb_wiki.list_conflicts(
            article_slug=slug, statuses=statuses, limit=max(1, min(limit, 500))
        ),
    }


@router.get("/api/wiki/escalations")
def wiki_escalations_api(limit: int = 30):
    return kb_wiki.escalations(limit=max(1, min(limit, 100)))


@router.post("/api/wiki/notes")
def wiki_notes_build(body: NotesBody | None = None):
    body = body or NotesBody()
    return kb_wiki.build_notes(
        limit=body.limit, force=body.force, budget_tokens=body.budget_tokens
    )


@router.post("/api/wiki/organize")
def wiki_organize(body: NotesBody | None = None):
    body = body or NotesBody()
    return kb_wiki.organize(
        limit=body.limit, force=body.force, budget_tokens=body.budget_tokens
    )


@router.post("/api/wiki/ask")
def wiki_ask_api(body: WikiAskBody):
    return kb_wiki.ask_wiki(
        body.question, limit=body.limit, budget_tokens=body.budget_tokens
    )


@router.post("/api/wiki/eval")
def wiki_eval_api(body: WikiEvalBody):
    if not body.questions:
        return _error(400, "questions 不能为空")
    return kb_wiki.evaluate_wiki(
        body.questions, limit=body.limit, budget_tokens=body.budget_tokens
    )


@router.get("/api/wiki/runs")
def wiki_runs_api(limit: int = 20, kind: str = "", slug: str = ""):
    return {
        "ok": True,
        "items": kb_wiki.runs.list_runs(
            limit=max(1, min(limit, 100)), kind=kind, article_slug=slug
        ),
    }


# ---------- HTML ----------

_PAGE_CSS = """
/* LLM Wiki：与主面板 / 图谱 / 追溯共用 tokens.css 的 DSH alias */
html { background: var(--dsw-alias-bg-base); }
body { margin: 0; padding: 28px clamp(20px, 4vw, 48px) 72px; max-width: 1180px;
  font: 15px/1.75 -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC",
    "Microsoft YaHei", sans-serif;
  color: var(--dsw-alias-label-primary); background: var(--dsw-alias-bg-base); }
a { color: var(--dsw-alias-state-business-primary); text-decoration: none; }
a:hover { color: var(--dsw-alias-label-primary); }
h1 { font-size: 27px; font-weight: 600; letter-spacing: -.01em; margin: 0 0 10px; }
h2 { font-size: 19px; font-weight: 600; margin: 26px 0 8px; }
.readbar { position: fixed; top: 0; left: 0; right: 0; height: 2px; background: transparent; z-index: 20; }
.readbar i { display: block; height: 100%; width: 0;
  background: var(--dsw-alias-state-business-primary); transition: width .12s linear; }
.toc { border: 1px solid var(--dsw-alias-border-l1); border-radius: var(--dsw-radius-md);
  padding: 12px 16px; margin: 18px 0 6px; background: var(--dsw-alias-bg-subtle); font-size: 13px; }
.toc-title { display: block; font-size: 11px; letter-spacing: .14em;
  color: var(--dsw-alias-label-tertiary); text-transform: uppercase; margin-bottom: 6px; }
.toc ol { margin: 0; padding-left: 18px; } .toc li { margin: 4px 0; }
.toc a { color: inherit; }
.toc a:hover { color: var(--dsw-alias-state-business-primary); }
h3 { font-size: 16px; margin: 20px 0 6px; }
.nav { margin-bottom: 18px; font-size: 13px; color: var(--dsw-alias-label-tertiary); }
blockquote { margin: 14px 0; padding: 10px 14px; border-left: 3px solid var(--dsw-alias-state-business-primary);
  color: var(--dsw-alias-label-secondary); background: var(--dsw-alias-bg-subtle);
  border-radius: var(--dsw-radius-xs); font-size: 13.5px; }
.cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
  gap: 14px; margin-top: 20px; }
.card { border: 1px solid var(--dsw-alias-border-l1); border-radius: var(--dsw-radius-lg);
  padding: 14px 16px; background: var(--dsw-alias-bg-layer-1); }
.card h3 { margin: 0 0 6px; font-size: 16px; }
.card h3 a { color: var(--dsw-alias-label-primary); }
.card h3 a:hover { color: var(--dsw-alias-state-business-primary); }
button { font: inherit; font-size: 13px; padding: 6px 12px; cursor: pointer;
  border: 1px solid var(--dsw-alias-border-l2); border-radius: var(--dsw-radius-sm);
  background: var(--dsw-alias-bg-layer-1); color: var(--dsw-alias-label-primary);
  transition: background var(--dsw-duration) var(--dsw-ease),
              border-color var(--dsw-duration) var(--dsw-ease); }
button:hover { background: var(--dsw-alias-interactive-bg-hover);
  border-color: var(--dsw-alias-state-business-primary); }
button:disabled { opacity: .55; cursor: default; }
.card .meta { font-size: 12.5px; color: var(--dsw-alias-label-tertiary); margin-bottom: 8px; }
.card .excerpt { font-size: 13.5px; color: var(--dsw-alias-label-secondary); }
.badge { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 11.5px;
  background: color-mix(in srgb, var(--dsw-alias-state-business-primary) 12%, transparent);
  color: var(--dsw-alias-state-business-primary); margin: 0 6px 0 0; }
.badge.warn { background: color-mix(in srgb, var(--dsw-alias-state-warning-primary) 14%, transparent);
  color: var(--dsw-alias-state-warning-primary); }
code { padding: 1px 6px; border-radius: var(--dsw-radius-xs);
  background: var(--dsw-alias-bg-subtle); font-size: 13px; }
"""


_KIND_LABELS = {"topic": "主题", "entity": "实体", "answer": "问答"}
_KIND_ORDER = ("topic", "entity", "answer")


def _esc(value: object) -> str:
    return html_lib.escape(str(value if value is not None else ""), quote=True)


def _kind_label(kind: str) -> str:
    return _KIND_LABELS.get(kind, "文章")


def _wiki_item_html(item: dict, prefix: str, selected_slug: str) -> str:
    slug = str(item.get("slug") or "")
    href = f"{prefix}/wiki/{_esc(slug)}"
    stale = item.get("state") != "live"
    overview = str(item.get("overview") or "").strip()
    short = overview[:160] + ("…" if len(overview) > 160 else "")
    kind = str(item.get("kind") or "")
    label = _kind_label(kind)
    generated = str(item.get("generated_at") or "")[:10]
    search = " ".join([str(item.get("title") or ""), overview, str(item.get("subject") or ""), label]).lower()
    flags = []
    if stale:
        flags.append('<span class="badge warn">来源已变 · 建议重新生成</span>')
    if item.get("needs_review"):
        flags.append('<span class="badge warn">待复核 · 质量偏低</span>')
    if stale:
        flags.append(f'<button type="button" class="wiki-regen" onclick="gen(\'{_esc(slug)}\', this)">重新生成</button>')
    flags_html = f'<div class="wi-flags">{"".join(flags)}</div>' if flags else ""
    active = " active" if slug == selected_slug else ""
    return (
        f'<article class="card wiki-item{active}" data-kind="{_esc(kind)}" '
        f'data-search="{_esc(search)}" data-href="{href}">'
        f'<div class="wi-head"><h3 class="wi-title"><a href="{href}">{_esc(item.get("title"))}</a></h3>'
        f'<span class="badge">{_esc(label)}</span></div>'
        f'<p class="wi-sum">{_esc(short or "暂无摘要")}</p>'
        f'<div class="wi-meta"><span>{_esc(generated)}</span><span>{int(item.get("source_count") or 0)} 篇来源</span>'
        f'<a class="card-link" href="{href}">打开 →</a></div>'
        f'{flags_html}</article>'
    )


def _wiki_list_html(items: list[dict], prefix: str, selected_slug: str) -> str:
    counts: dict[str, int] = {"": len(items)}
    for item in items:
        key = str(item.get("kind") or "")
        counts[key] = counts.get(key, 0) + 1
    filters = [f'<button type="button" class="wiki-filter active" data-kind="">全部 {len(items)}</button>']
    for key in _KIND_ORDER:
        if counts.get(key):
            filters.append(
                f'<button type="button" class="wiki-filter" data-kind="{_esc(key)}">'
                f'{_esc(_kind_label(key))} {counts[key]}</button>'
            )
    cards = "".join(_wiki_item_html(item, prefix, selected_slug) for item in items)
    if items:
        empty = '<p class="wiki-empty" id="wiki-empty" hidden>没有匹配的词条。换个关键词，或切回「全部」。</p>'
    else:
        empty = '<p class="wiki-empty" id="wiki-empty">还没有词条。点右上角「生成一篇」，或等待后台按来源增量编译。</p>'
    return (
        '<aside class="wiki-list" aria-label="LLM Wiki 词条列表">'
        '<div class="wiki-list-head">'
        '<input class="vk-input" id="wiki-q" type="search" placeholder="搜索词条…" '
        'aria-label="搜索 LLM Wiki 词条" autocomplete="off">'
        '<button type="button" class="wiki-search-btn" id="wiki-search-btn" aria-label="筛选词条">'
        '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" '
        'stroke-linecap="round" aria-hidden="true"><circle cx="7" cy="7" r="4"/><path d="m10.1 10.1 3.3 3.3"/></svg>'
        '</button></div>'
        f'<div class="wiki-filters" id="wiki-filters">{"".join(filters)}</div>'
        f'<div id="wiki-items">{cards}</div>{empty}'
        '</aside>'
    )


def _wiki_toolrow(stats: dict, prefix: str) -> str:
    if stats.get("mode") == "ai":
        ai_note = " · 模型 " + _esc(stats.get("model") or "")
    else:
        ai_note = ' · <span class="warn">AI 未配置</span>'
    return (
        '<div class="vk-toolrow">'
        f'<span>{int(stats.get("articles") or 0)} 篇文章 · 来源 {int(stats.get("sources") or 0)} 条 · '
        f'事实 {int(stats.get("facts") or 0)} 条 · 未决问题 {int(stats.get("questions") or 0)} · '
        f'冲突 {int(stats.get("conflicts") or 0)} · 可达标候选 {int(stats.get("candidates") or 0)} 个{ai_note}</span>'
        '<span class="spacer"></span>'
        f'<a href="{prefix}/wiki/escalations">待处理与体检</a>'
        f'<a href="{prefix}/wiki/escalations.md">escalations.md</a>'
        f'<a href="{prefix}/wiki/export.zip">导出 Markdown</a>'
        f'<a href="{prefix}/wiki/index.md">index.md</a>'
        f'<a href="{prefix}/wiki/log.md">log.md</a>'
        '</div>'
    )


def _wiki_page(prefix: str, *, page_head: str, content: str, document_title: str,
               crumb: list[tuple[str, str | None]], stats: dict, scripts: str) -> str:
    total = int(stats.get("articles") or 0)
    return render_page(
        title="LLM Wiki",
        document_title=document_title,
        prefix=prefix,
        active="wiki",
        page_head=page_head,
        content=content,
        description="LLM Wiki：模型综合多篇来源报告写成的可追溯词条知识。",
        crumb=crumb,
        inline_css=_PAGE_CSS,
        scripts=scripts,
        view_value=f"LLM Wiki · {total} 篇文章",
        counts={"wiki": total},
        footer_note="词条由报告库编译，引用可追溯",
        top_note="LLM Wiki",
    )


def _wiki_empty_reader() -> str:
    return (
        '<article class="wiki-reader"><div class="vk-empty-card"><strong>还没有词条</strong>'
        '点右上角「生成一篇」，会从覆盖报告最多的主题开始写第一篇；每篇约需 20–60 秒。</div></article>'
    )


def _facts_html(article: dict) -> str:
    rows = []
    for item in article.get("facts") or []:
        claim = _esc(item.get("claim") or "")
        value = " ".join(
            part for part in (str(item.get("value") or ""), str(item.get("unit") or "")) if part
        )
        text = f"<b>{claim}</b>"
        if value:
            text += f"：{_esc(value)}"
        meta = []
        if item.get("basis"):
            meta.append(f"口径：{_esc(item['basis'])}")
        if item.get("period"):
            meta.append(f"期间：{_esc(item['period'])}")
        source = item.get("source_title") or item.get("source_path")
        if source:
            meta.append(f"来源：{_esc(source)}")
        if item.get("as_of"):
            meta.append(f"as-of {_esc(item['as_of'])}")
        if item.get("valid_from") or item.get("valid_to"):
            meta.append(
                f"有效期 {_esc(item.get('valid_from') or '?')} → {_esc(item.get('valid_to') or '今')}"
            )
        if meta:
            text += f' <span style="opacity:.7">（{"；".join(meta)}）</span>'
        rows.append(f"<li>{text}</li>")
    return sections.block("当前活跃事实", rows)


def _fact_history_html(article: dict) -> str:
    rows = []
    labels = {"superseded": "已被取代", "conflict": "冲突"}
    for item in article.get("fact_history") or []:
        status = str(item.get("status") or "")
        if status == "active":
            continue
        claim = _esc(item.get("claim") or "")
        value = " ".join(
            part for part in (str(item.get("value") or ""), str(item.get("unit") or "")) if part
        )
        meta = [labels.get(status, status)]
        if item.get("as_of"):
            meta.append(f"as-of {_esc(item['as_of'])}")
        if item.get("valid_to"):
            meta.append(f"截至 {_esc(item['valid_to'])}")
        source = item.get("source_title") or item.get("source_path")
        if source:
            meta.append(f"来源：{_esc(source)}")
        text = f"{claim}" + (f"：{_esc(value)}" if value else "")
        rows.append(f"<li>{text} <span style='opacity:.7'>（{'；'.join(meta)}）</span></li>")
    return sections.block("事实历史（已被取代 / 冲突）", rows)


def _conflicts_html(article: dict) -> str:
    rows = []
    status_labels = {"open": "未解决", "resolved": "已解决", "ignored": "已忽略"}
    for item in article.get("conflicts") or []:
        status = str(item.get("status") or "open")
        text = (
            f"<b>{_esc(item.get('topic') or '冲突')}</b>："
            f"{_esc(item.get('claim_a') or '')} ↔ {_esc(item.get('claim_b') or '')}"
        )
        extra = []
        if item.get("source_a") or item.get("source_b"):
            extra.append(f"{_esc(item.get('source_a') or '?')} / {_esc(item.get('source_b') or '?')}")
        if item.get("evidence"):
            extra.append(f"依据：{_esc(item['evidence'])}")
        if extra:
            text += f" <span style='opacity:.7'>（{'；'.join(extra)}）</span>"
        rows.append(f"<li>[{_esc(status_labels.get(status, status))}] {text}</li>")
    return sections.block("冲突", rows)


def _questions_html(article: dict) -> str:
    rows = []
    labels = {"open": "未决", "unresolvable": "待补材料", "resolved": "已解决"}
    for item in article.get("questions") or []:
        status = str(item.get("status") or "open")
        text = f"[{_esc(labels.get(status, status))}] {_esc(item.get('question') or '')}"
        if item.get("answer"):
            sources = "、".join(str(s) for s in (item.get("answer_sources") or []))
            text += f" <span style='opacity:.7'>—— {_esc(item['answer'])}"
            if sources:
                text += f"（{_esc(sources)}）"
            text += "</span>"
        rows.append(f"<li>{text}</li>")
    return sections.block("缺口与未决问题", rows)


def _verification_html(article: dict) -> str:
    slug = str(article.get("slug") or "")
    verification = article.get("verification") or {}
    if verification:
        when = str(verification.get("verified_at") or "")[:16].replace("T", " ")
        summary = verification.get("summary") or ""
        note = (
            f"{_esc(when)} · 问题 {int(verification.get('issues') or 0)} · "
            f"{_esc(summary or '已回验')} · 模型 {_esc(verification.get('model') or '')}"
        )
    else:
        note = "还没有回验过：拿来源原文核对事实、补缺口、记冲突。"
    button = (
        f'<button type="button" onclick="verify(\'{_esc(slug)}\', this)">回验当前词条</button>'
    )
    return (
        '<div class="sources"><h2>回验</h2>'
        f'<p style="font-size:13px;opacity:.8">{note} {button}</p></div>'
    )


def _graph_href_for(article: dict, prefix: str) -> str:
    """按 subject/title 匹配图谱节点；没有匹配返回空串（头部不显示链接）。"""
    try:
        pages = kb_graph.page_list(limit=500).get("items") or []
    except Exception:  # noqa: BLE001 - 图谱匹配失败不影响 Wiki 阅读
        return ""
    if not pages:
        return ""

    def norm(value) -> str:
        return " ".join(str(value or "").split()).lower()

    candidates = []
    for value in (article.get("subject"), article.get("title")):
        text = norm(value)
        if text and text not in candidates:
            candidates.append(text)
    if not candidates:
        return ""
    matches = []
    for page in pages:
        title = str(page.get("title") or "")
        names = {norm(title)}
        if title.startswith("主题 · "):
            names.add(norm(title[len("主题 · "):]))
        names.add(norm(page.get("slug")))
        if names & set(candidates):
            matches.append(page)
    if not matches:
        return ""
    prefer = str(article.get("kind") or "")
    chosen = next(
        (page for page in matches if prefer and str(page.get("kind") or "") == prefer),
        matches[0],
    )
    slug = str(chosen.get("slug") or "").strip()
    if not slug:
        return ""
    return f"{prefix}/graph/?node={quote(slug)}"


def _article_reader_html(article: dict, prefix: str, versions: list[dict] | None,
                         viewing: dict | None, *, preview: bool = False) -> str:
    quality = float(article.get("quality") or 0)
    retention = kb_wiki.retention(article)
    rank = kb_wiki.page_score(article)
    bits = sections.meta_bits(
        article,
        quality=quality,
        retention=retention,
        generated=sections.esc((article.get("generated_at") or "")[:16].replace("T", " ")),
        viewing=viewing,
    )
    source_q = str(article.get("title") or article.get("subject") or "")
    body = render_markdown(sections.strip_leading_title(article["body_md"]), prefix)
    body = sections.link_citations(
        body, sections.decode_anchors(article.get("citation_anchors")), prefix, source_q
    )
    body = sections.add_section_cite_counts(body)
    body, toc = sections.add_section_anchors(body)
    header = sections.header_html(
        article,
        bits,
        prefix,
        viewing=viewing,
        preview=preview,
        graph_href=_graph_href_for(article, prefix),
    )
    toc_html = sections.toc_html(toc)
    if preview:
        facts_html = _facts_html(article)
        sources = sections.block("来源", sections.sources_rows(article.get("sources") or [], prefix, source_q))
        return (
            '<article class="wiki-reader">' + header + toc_html +
            '<div class="wiki-body">' + body + '</div>' + facts_html + sources + '</article>'
        )
    timeline_rows = (
        [] if "## 时间线" in (article.get("body_md") or "")
        else sections.timeline_rows(article.get("timeline") or [], prefix)
    )
    changes = [] if viewing else sections.decode_changes(article.get("changes"))
    blocks = "".join([
        _facts_html(article),
        _fact_history_html(article),
        _conflicts_html(article),
        _questions_html(article),
        _verification_html(article),
        sections.block("本次更新", [f"<li>{sections.esc(item)}</li>" for item in changes], ordered=False),
        sections.block("时间线", timeline_rows),
        sections.block(
            "关系",
            sections.relation_rows(
                kb_store.wiki_relations(article["slug"]), kb_store.wiki_relations(article["slug"], incoming=True),
                kb_wiki.RELATION_LABELS, prefix,
            ),
            ordered=False,
        ),
        sections.block("相关文章", sections.related_rows(article.get("related") or [], prefix)),
        sections.block("被这些页面引用", sections.backlink_rows(kb_store.wiki_backlinks(article["slug"]), prefix)),
        sections.entity_attr_html(article, rank=rank, retention=retention, quality=quality),
        sections.block("历史版本", sections.history_rows(versions or [], article["slug"], prefix)),
        sections.block("来源", sections.sources_rows(article.get("sources") or [], prefix, source_q)),
    ])
    return (
        '<article class="wiki-reader">' + sections.READBAR + header + toc_html +
        '<div class="wiki-body">' + body + '</div>' + blocks + '</article>'
    )


def _wiki_scripts(prefix: str) -> str:
    return f"<script>window.__KB_PREFIX__={prefix!r};</script>" + _GEN_JS + _WIKI_LIST_JS


_GEN_JS = """
<script>
async function gen(slug, btn) {
  const label = btn.textContent;
  btn.disabled = true; btn.textContent = '生成中…（约 20-60 秒）';
  try {
    const C = window.__KB_PREFIX__ || '';
    const resp = await fetch(C + '/api/wiki/compile', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(slug ? {slug: slug} : {limit: 1}),
    });
    const data = await resp.json();
    if (!data.ok) { alert(data.error || '生成失败'); }
    else { location.reload(); }
  } catch (err) { alert('生成失败：' + err); }
  btn.disabled = false; btn.textContent = label;
}

async function verify(slug, btn) {
  const label = btn.textContent;
  btn.disabled = true; btn.textContent = '回验中…（约 20-60 秒）';
  try {
    const C = window.__KB_PREFIX__ || '';
    const resp = await fetch(C + '/api/wiki/verify', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({slug: slug, force: true}),
    });
    const data = await resp.json();
    if (!data.ok) { alert(data.error || '回验失败'); }
    else { location.reload(); }
  } catch (err) { alert('回验失败：' + err); }
  btn.disabled = false; btn.textContent = label;
}

async function wikiAction(path, body, btn) {
  const label = btn.textContent;
  btn.disabled = true; btn.textContent = '处理中…（会调用模型）';
  try {
    const C = window.__KB_PREFIX__ || '';
    const resp = await fetch(C + path, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body || {}),
    });
    const data = await resp.json();
    if (!data.ok) { alert(JSON.stringify(data).slice(0, 500)); }
    else { location.reload(); }
  } catch (err) { alert('操作失败：' + err); }
  btn.disabled = false; btn.textContent = label;
}
</script>
"""


_WIKI_LIST_JS = """
<script>
(function () {
  var input = document.getElementById('wiki-q');
  var items = Array.prototype.slice.call(document.querySelectorAll('#wiki-items .wiki-item'));
  var filters = Array.prototype.slice.call(document.querySelectorAll('#wiki-filters .wiki-filter'));
  var empty = document.getElementById('wiki-empty');
  var kind = '';
  function apply() {
    var q = (input && input.value || '').trim().toLowerCase();
    var shown = 0;
    items.forEach(function (el) {
      var ok = (!kind || el.getAttribute('data-kind') === kind) &&
        (!q || (el.getAttribute('data-search') || '').toLowerCase().indexOf(q) >= 0);
      el.hidden = !ok;
      if (ok) shown += 1;
    });
    if (empty) empty.hidden = shown > 0;
  }
  if (input) input.addEventListener('input', apply);
  var searchBtn = document.getElementById('wiki-search-btn');
  if (searchBtn) searchBtn.addEventListener('click', function () {
    if (input) input.focus();
    apply();
  });
  filters.forEach(function (btn) {
    btn.addEventListener('click', function () {
      kind = btn.getAttribute('data-kind') || '';
      filters.forEach(function (other) { other.classList.toggle('active', other === btn); });
      apply();
    });
  });
  items.forEach(function (el) {
    el.addEventListener('click', function (event) {
      if (event.target.closest && event.target.closest('a, button, input, select, label')) return;
      var link = el.querySelector('.wi-title a');
      if (link) link.click();
    });
  });
  apply();
})();
</script>
"""


@router.get("/wiki/index.md", response_class=PlainTextResponse)
def wiki_index_md(request: Request):
    """机器可读目录：模型/脚本用它导航全库（人看的版本在 /wiki/）。"""
    prefix = _prefix(request)
    body = kb_wiki.index_markdown(prefix=f"{prefix}/")
    return PlainTextResponse(body, media_type="text/markdown; charset=utf-8")


@router.get("/wiki/log.md", response_class=PlainTextResponse)
def wiki_log_md(limit: int = 200):
    """追加式变更日志：grep "^## \[" 就能看最近动作。"""
    return PlainTextResponse(
        kb_wiki.log_markdown(limit=max(1, min(limit, 500))),
        media_type="text/markdown; charset=utf-8",
    )


@router.get("/wiki/escalations.md", response_class=PlainTextResponse)
def wiki_escalations_md(limit: int = 45):
    return PlainTextResponse(
        kb_wiki.escalations_markdown(limit=max(1, min(limit, 100))),
        media_type="text/markdown; charset=utf-8",
    )


@router.get("/wiki/SKILL.md", response_class=PlainTextResponse)
def wiki_skill_md():
    return PlainTextResponse(kb_wiki.skill_markdown(), media_type="text/markdown; charset=utf-8")


@router.get("/wiki/_schema.md", response_class=PlainTextResponse)
def wiki_schema_md():
    return PlainTextResponse(kb_wiki.schema_markdown(), media_type="text/markdown; charset=utf-8")


@router.post("/api/wiki/answer")
def wiki_save_answer(body: WikiAnswerBody) -> dict:
    """把一次问答存成 wiki 页（探索回流）。"""
    try:
        result = kb_wiki.save_answer(
            body.question,
            body.answer,
            [{"n": index + 1, "path": item.path, "title": item.title}
             for index, item in enumerate(body.sources)],
            model=kb_ai.model_label() if kb_ai.is_configured() else "",
        )
    except kb_wiki.WikiError as exc:
        return _error(400, str(exc))
    return result


@router.post("/api/wiki/restore/{slug:path}")
def wiki_restore(slug: str, version: int = 0) -> dict:
    try:
        return kb_wiki.restore_version(slug, version or None)
    except kb_wiki.WikiError as exc:
        return _error(400, str(exc))


@router.get("/api/wiki/contradictions")
def wiki_contradictions(limit: int = 20, min_shared: int = 3) -> dict:
    """共享来源 >=N 的页面配对——它们本来就该说同样的事，值得逐对比对。"""
    items = kb_wiki.contradiction_pairs(limit=max(1, min(limit, 50)),
                                       min_shared=max(1, min(min_shared, 20)))
    return {"ok": True, "items": items, "total": len(items)}


@router.get("/api/wiki/relations/{slug:path}")
def wiki_relations_api(slug: str) -> dict:
    return {
        "ok": True,
        "out": kb_store.wiki_relations(slug),
        "in": kb_store.wiki_relations(slug, incoming=True),
        "labels": kb_wiki.RELATION_LABELS,
    }


@router.get("/api/wiki/versions/{slug:path}")
def wiki_versions(slug: str) -> dict:
    return {"ok": True, "items": kb_store.wiki_article_versions(slug, limit=5)}


@router.get("/api/wiki/changelog")
def wiki_changelog(limit: int = 50, slug: str = "") -> dict:
    return {"ok": True, "items": kb_store.wiki_change_log(limit=max(1, min(limit, 200)), slug=slug)}


@router.get("/wiki/", response_class=HTMLResponse)
@router.get("/wiki", response_class=HTMLResponse)
def wiki_index_html(request: Request):
    prefix = _prefix(request)
    stats = kb_wiki.stats()
    items = kb_wiki.ranked_articles(limit=200)
    selected_slug = str(items[0]["slug"]) if items else ""
    reader = _wiki_empty_reader()
    if selected_slug:
        first = kb_wiki.article_detail(selected_slug)
        if first:
            reader = _article_reader_html(first, prefix, None, None, preview=True)
    layout = f'<div class="wiki-layout">{_wiki_list_html(items, prefix, selected_slug)}{reader}</div>'
    actions = (
        f'<span class="vk-tag">{int(stats.get("articles") or 0)} 篇文章</span>'
        '<button type="button" class="vk-btn primary" onclick="gen(\'\', this)">生成一篇</button>'
    )
    head = page_head_html(
        "LLM WIKI",
        "LLM Wiki",
        "模型综合多篇来源报告写成的可追溯词条知识；每段 [n] 对应页尾来源，来源变化会标记为过期。",
        actions,
    )
    content = _wiki_toolrow(stats, prefix) + layout
    return HTMLResponse(_wiki_page(
        prefix,
        page_head=head,
        content=content,
        document_title="LLM Wiki · 知识库",
        crumb=[("知识库", f"{prefix}/"), ("LLM Wiki", None)],
        stats=stats,
        scripts=_wiki_scripts(prefix),
    ))


@router.get("/wiki/export.zip")
def wiki_export_zip():
    """整库 Markdown 导出：每页 .md（带 frontmatter）+ index.md + log.md。"""
    data, info = kb_wiki.export_markdown_zip()
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="llm-wiki.zip"',
            "X-Kb-Pages": str(info["pages"]),
        },
    )


def _escalations_html(payload: dict, prefix: str) -> str:
    def slug_link(slug: str, label: str = "") -> str:
        slug = str(slug or "")
        if not slug:
            return _esc(label or "-")
        return f'<a href="{prefix}/wiki/{_esc(slug)}">{_esc(label or slug)}</a>'

    conflict_rows = [
        f"<li>{slug_link(item.get('article_slug'))} · {_esc(item.get('topic') or '冲突')}："
        f"{_esc(item.get('claim_a') or '')} ↔ {_esc(item.get('claim_b') or '')}"
        f" <span style='opacity:.7'>（{_esc(item.get('source_a') or '?')} / "
        f"{_esc(item.get('source_b') or '?')}）</span></li>"
        for item in payload.get("conflicts") or []
    ]
    question_rows = [
        f"<li>{slug_link(item.get('article_slug'))} "
        f"<span class='badge warn'>{_esc(item.get('status') or 'open')}</span> "
        f"{_esc(item.get('question') or '')}"
        + (
            f" <span style='opacity:.7'>—— {_esc(item.get('answer'))}</span>"
            if item.get("answer")
            else ""
        )
        + "</li>"
        for item in payload.get("questions") or []
    ]
    stale_rows = [
        f"<li>{slug_link(item.get('slug'))} — {_esc(item.get('reason') or '来源已变化')}</li>"
        for item in payload.get("stale") or []
    ]
    missing_rows = [
        f"<li>{slug_link(item.get('slug'))} — 缺少来源 {_esc(item.get('path') or '')}</li>"
        for item in payload.get("missing_sources") or []
    ]
    run_rows = [
        f"<li>#{int(item.get('id') or 0)} · {_esc(item.get('kind'))} · "
        f"{_esc(item.get('state'))} · {_esc(item.get('article_slug'))} · "
        f"{int(item.get('done') or 0)}/{int(item.get('total') or 0)} · "
        f"tokens {int(item.get('spent_input') or 0) + int(item.get('spent_output') or 0)} · "
        f"{_esc((item.get('started_at') or '')[:16])}</li>"
        for item in payload.get("runs") or []
    ]
    blocks = "".join(
        [
            '<div class="vk-toolrow"><span>可执行的维护动作（会调用模型，默认小批量）</span>'
            '<span class="spacer"></span>'
            '<button type="button" onclick="wikiAction(\'/api/wiki/verify\', {limit: 3}, this)">批量回验 3 篇</button>'
            '<button type="button" onclick="wikiAction(\'/api/wiki/questions/resolve\', {limit: 5}, this)">消解 5 个缺口</button>'
            '<button type="button" onclick="wikiAction(\'/api/wiki/organize\', {limit: 3}, this)">整理 3 篇来源笔记</button>'
            '</div>',
            sections.block("未解决冲突", conflict_rows),
            sections.block("未决问题", question_rows),
            sections.block("来源已变化 / 待重写", stale_rows),
            sections.block("缺失来源", missing_rows),
            sections.block("最近运行", run_rows, ordered=False),
        ]
    )
    if not (conflict_rows or question_rows or stale_rows or missing_rows or run_rows):
        blocks += '<div class="vk-empty-card"><strong>没有待处理项</strong>当前没有冲突、未决问题或过期词条。</div>'
    return blocks


@router.get("/wiki/escalations", response_class=HTMLResponse)
@router.get("/wiki/escalations/", response_class=HTMLResponse)
def wiki_escalations_html(request: Request):
    prefix = _prefix(request)
    payload = kb_wiki.escalations(limit=50)
    stats = kb_wiki.stats()
    head = page_head_html(
        "LLM WIKI",
        "待处理与待复核",
        "未解决冲突、未决问题、来源已变化的词条和最近运行；按影响优先处理。",
        f'<a class="vk-btn" href="{prefix}/wiki/escalations.md">escalations.md</a>',
    )
    content = _wiki_toolrow(stats, prefix) + _escalations_html(payload, prefix)
    return HTMLResponse(_wiki_page(
        prefix,
        page_head=head,
        content=content,
        document_title="待处理 · LLM Wiki",
        crumb=[("知识库", f"{prefix}/"), ("LLM Wiki", f"{prefix}/wiki/"), ("待处理", None)],
        stats=stats,
        scripts=_wiki_scripts(prefix),
    ))


@router.get("/wiki/{slug:path}", response_class=HTMLResponse)
def wiki_article_html(slug: str, request: Request):
    """文章页：左侧词条列表 + 右侧正文；同一套 shell 与索引页共用。"""
    prefix = _prefix(request)
    stats = kb_wiki.stats()
    items = kb_wiki.ranked_articles(limit=200)
    article = kb_wiki.article_detail(slug)
    if not article:
        layout = f'<div class="wiki-layout">{_wiki_list_html(items, prefix, "")}{_wiki_empty_reader()}</div>'
        head = page_head_html(
            "LLM WIKI", "LLM Wiki", "这篇文章还没有生成，或已被清理。",
            f'<span class="vk-tag">{int(stats.get("articles") or 0)} 篇文章</span>',
        )
        return HTMLResponse(_wiki_page(
            prefix,
            page_head=head,
            content=layout,
            document_title="文章不存在 · LLM Wiki",
            crumb=[("知识库", f"{prefix}/"), ("LLM Wiki", f"{prefix}/wiki/"), ("文章不存在", None)],
            stats=stats,
            scripts=_wiki_scripts(prefix),
        ), status_code=404)

    versions = kb_store.wiki_article_versions(slug, limit=5)
    version_id = request.query_params.get("v") or ""
    viewing = (
        next((item for item in versions if str(item["id"]) == version_id), None)
        if version_id.isdigit()
        else None
    )
    if viewing:
        article["body_md"] = viewing["body_md"]
    else:
        kb_store.wiki_bump_view(slug)
        article["views"] = int(article.get("views") or 0) + 1

    reader = _article_reader_html(article, prefix, versions, viewing)
    layout = f'<div class="wiki-layout">{_wiki_list_html(items, prefix, slug)}{reader}</div>'
    head = page_head_html(
        "LLM WIKI",
        "LLM Wiki",
        "词条正文；每段 [n] 对应页尾来源，来源变化会标记为过期，可重新生成。",
        f'<span class="vk-tag">{int(stats.get("articles") or 0)} 篇文章</span>',
    )
    return HTMLResponse(_wiki_page(
        prefix,
        page_head=head,
        content=layout,
        document_title=f"{article['title']} · LLM Wiki",
        crumb=[("知识库", f"{prefix}/"), ("LLM Wiki", f"{prefix}/wiki/"), (article["title"], None)],
        stats=stats,
        scripts=_wiki_scripts(prefix),
    ))
