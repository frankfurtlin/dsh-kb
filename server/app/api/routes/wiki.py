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
import re

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel

from app.api.routes import wiki_sections as sections
from app.api.routes.graph import render_markdown
from app.config import ASSET_VERSION, ROUTE_PREFIX
from app.services import kb_ai, kb_store, kb_wiki
from app.services.kb_wiki import WikiError

router = APIRouter()


class CompileBody(BaseModel):
    slug: str = ""
    limit: int = 1
    force: bool = False
    two_stage: bool = False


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


# ---------- HTML ----------

_PAGE_CSS = """
/* LLM Wiki：与主面板 / 图谱 / 追溯共用 tokens.css 的 DSH alias */
html { background: var(--dsw-alias-bg-base); }
body { margin: 0; padding: 28px clamp(20px, 4vw, 48px) 72px; max-width: 1180px;
  font: 15px/1.75 -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC",
    "Microsoft YaHei", sans-serif;
  color: var(--dsw-alias-label-primary); background: var(--dsw-alias-bg-base); }
a { color: var(--dsw-alias-state-business-primary); text-decoration: none;
  border-bottom: 1px solid transparent; }
a:hover { border-bottom-color: currentColor; }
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
.toc a { color: inherit; border-bottom: 1px dotted var(--dsw-alias-border-l3); }
.toc a:hover { border-bottom-style: solid; }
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
.card h3 a { color: var(--dsw-alias-label-primary); border-bottom: 0; }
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


def _shell(title: str, body: str, prefix: str) -> str:
    page_title = title if title == "LLM Wiki" else f"{title} · LLM Wiki"
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<link rel="icon" type="image/svg+xml" href="{prefix}/static/icon-book.svg?v={ASSET_VERSION}" />
<title>{html_lib.escape(page_title)}</title>
<link rel="stylesheet" href="{prefix}/static/tokens.css?v={ASSET_VERSION}" />
<script>(function(){{try{{var s=localStorage.getItem('bl_theme');var d=window.matchMedia('(prefers-color-scheme: dark)').matches;document.documentElement.setAttribute('data-theme',s||(d?'dark':'light'));}}catch(e){{}}}})();</script>
<style>{_PAGE_CSS}</style></head>
<body><div class="nav"><a href="{prefix}/wiki/">LLM Wiki</a> · <a href="{prefix}/graph/">知识图谱</a>
 · <a href="{prefix}/">返回知识库</a></div>
{body}</body></html>"""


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
    listing = {"items": kb_wiki.ranked_articles(limit=200)}
    cards = []
    for item in listing["items"]:
        stale = item["state"] != "live"
        state = '<span class="badge warn">来源已变 · 建议重新生成</span>' if stale else ""
        if item.get("needs_review"):
            state += '<span class="badge warn">待复核 · 质量偏低</span>'
        kind = {"topic": "主题", "entity": "实体", "answer": "问答"}.get(item["kind"], "文章")
        excerpt = html_lib.escape((item["overview"] or "")[:160])
        slug = html_lib.escape(item["slug"])
        # P1-4：索引页只给「失败/过期」的文章留重新生成按钮，正常文章点进去再操作，
        # 避免 90+ 张卡片各挂一个高成本按钮。
        actions = f'<a class="card-link" href="{prefix}/wiki/{slug}">打开 →</a>'
        if stale:
            actions += f'<button onclick="gen(\'{slug}\', this)">重新生成</button>'
        cards.append(
            f'<div class="card"><h3><a href="{prefix}/wiki/{slug}">{html_lib.escape(item["title"])}</a></h3>'
            f'<div class="meta">{state}<span class="badge">{kind}</span>'
            f'{item["source_count"]} 篇来源 · 质量 {float(item.get("quality") or 0):.2f} · '
            f'{html_lib.escape(item["generated_at"][:10])}</div>'
            f'<div class="excerpt">{excerpt}…</div>'
            f'<div class="actions">{actions}</div></div>'
        )
    if not cards:
        cards.append(
            "<blockquote>还没有文章。点上方「生成一篇」会从覆盖报告最多的主题开始写第一篇；"
            "每篇约需 20-60 秒（调用 DSH 默认模型）。也可以等后台按增量慢慢补。</blockquote>"
        )
    ai_note = (
        " · 模型 " + html_lib.escape(stats.get("model") or "")
        if stats.get("mode") == "ai"
        else ' · <span class="warn">AI 未配置</span>'
    )
    head = (
        "<h1>LLM Wiki</h1>"
        f'<p><a href="{prefix}/wiki/export.zip">导出全部 Markdown</a>'
        f' · <a href="{prefix}/wiki/index.md">index.md</a>'
        f' · <a href="{prefix}/wiki/log.md">log.md</a></p>' 
        f"<blockquote>{stats['articles']} 篇文章 · 来源 {stats['sources']} 条 · "
        f"可达标候选 {stats.get('candidates', 0)} 个{ai_note}</blockquote>"
        f'<div class="actions"><button class="primary" onclick="gen(\'\', this)">生成一篇</button>'
        f'<a href="{prefix}/graph/" style="align-self:center;font-size:13px">去知识图谱看节点与关系 →</a></div>'
        '<p style="font-size:13px;color:var(--muted)">文章由模型综合多篇来源报告写成，每段 [n] 对应页尾来源；'
        "来源内容变化时文章会被标记为过期，可重新生成。</p>"
    )
    prefix_js = f"<script>window.__KB_PREFIX__={prefix!r};</script>"
    return HTMLResponse(
        _shell("LLM Wiki", prefix_js + head + _GEN_JS + '<div class="cards">' + "".join(cards) + "</div>", prefix)
    )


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


@router.get("/wiki/{slug:path}", response_class=HTMLResponse)
def wiki_article_html(slug: str, request: Request):
    """文章页：取数 → 拼块 → 套外壳。块的 HTML 在 `wiki_sections`，这里只做编排。"""
    prefix = _prefix(request)
    article = kb_wiki.article_detail(slug)
    if not article:
        return HTMLResponse(
            _shell(
                "文章不存在",
                "<h1>文章不存在</h1><p>这篇文章还没有生成，或已被清理。</p>"
                f'<p><a href="{prefix}/wiki/">返回 LLM Wiki 索引</a> · '
                f'<a href="{prefix}/graph/">去知识图谱浏览节点</a></p>',
                prefix,
            ),
            status_code=404,
        )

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

    # 正文：去重标题 → markdown → [n] 引用 → 每节支撑数 → H2 锚点 + 目录
    body = render_markdown(sections.strip_leading_title(article["body_md"]), prefix)
    body = sections.link_citations(body, sections.decode_anchors(article.get("citation_anchors")), prefix)
    body = sections.add_section_cite_counts(body)
    body, toc = sections.add_section_anchors(body)

    timeline_rows = (
        [] if "## 时间线" in (article.get("body_md") or "")
        else sections.timeline_rows(article.get("timeline") or [], prefix)
    )
    changes = [] if viewing else sections.decode_changes(article.get("changes"))

    blocks = "".join([
        sections.block("本次更新", [f"<li>{sections.esc(item)}</li>" for item in changes], ordered=False),
        sections.block("时间线", timeline_rows),
        sections.block(
            "关系",
            sections.relation_rows(
                kb_store.wiki_relations(slug), kb_store.wiki_relations(slug, incoming=True),
                kb_wiki.RELATION_LABELS, prefix,
            ),
            ordered=False,
        ),
        sections.block("相关文章", sections.related_rows(article.get("related") or [], prefix)),
        sections.block("被这些页面引用", sections.backlink_rows(kb_store.wiki_backlinks(slug), prefix)),
        sections.entity_attr_html(article, rank=rank, retention=retention, quality=quality),
        sections.block("历史版本", sections.history_rows(versions, article["slug"], prefix)),
        sections.block("来源", sections.sources_rows(article.get("sources") or [], prefix)),
    ])
    return HTMLResponse(
        _shell(
            article["title"],
            f"<script>window.__KB_PREFIX__={prefix!r};</script>"
            + sections.READBAR
            + sections.header_html(article, bits, prefix, viewing=viewing)
            + sections.toc_html(toc)
            + body
            + blocks
            + _GEN_JS,
            prefix,
        )
    )
