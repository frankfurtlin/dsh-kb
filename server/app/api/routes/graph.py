"""知识图谱接口：节点（实体/主题）列表、节点详情、邻居、相关报告、体检、重建与浏览页。

P12 起「知识图谱」与「LLM Wiki」分成两层：本模块只提供图（节点/边/PPR 相关查询），
不产出任何长文；LLM 撰写的文章在 `routes/wiki.py`（下一阶段接入）。
"""

from __future__ import annotations

import html
import json
import re

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from app.api.routes.page_shell import page_head_html, render_page
from app.config import ASSET_VERSION, ROUTE_PREFIX
from app.services import kb_graph, kb_store

router = APIRouter()


class CompileBody(BaseModel):
    force: bool = False


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"ok": False, "error": message})


def _prefix(request: Request) -> str:
    """根据访问路径决定内链前缀：DSH iframe 用 /kb，直连后端用空。"""
    path = request.url.path
    if path.startswith(ROUTE_PREFIX + "/"):
        return ROUTE_PREFIX
    return ""


@router.get("/api/graph/nodes")
def graph_nodes(kind: str = "", state: str = "", q: str = "", limit: int = 50, offset: int = 0):
    return kb_graph.page_list(kind=kind, state=state, q=q, limit=min(max(limit, 1), 400),
                              offset=max(offset, 0))


@router.get("/api/graph/node/{slug:path}")
def graph_node(slug: str):
    page = kb_graph.page_detail(slug)
    if not page:
        return _error(404, "节点不存在")
    return page


@router.get("/api/graph/neighbors/{slug:path}")
def graph_neighbors(slug: str, limit: int = 20):
    result = kb_graph.neighbors(slug, limit=min(max(limit, 1), 100))
    if not result.get("ok"):
        return _error(404, result.get("error", "节点不存在"))
    return result


@router.get("/api/graph/related/{slug:path}")
def graph_related(slug: str, limit: int = 20):
    result = kb_graph.related_reports(slug, limit=min(max(limit, 1), 100))
    if not result.get("ok"):
        return _error(404, result.get("error", "节点不存在"))
    return result


@router.get("/api/graph/stats")
def graph_stats():
    return kb_graph.graph_stats()


@router.get("/api/graph/lint")
def graph_lint():
    return kb_graph.lint()


@router.post("/api/graph/compile")
def graph_compile(body: CompileBody | None = None):
    try:
        result = kb_graph.build(force=bool(body.force) if body else False)
    except Exception as exc:  # 编译失败回结构化错误
        return _error(500, f"{type(exc).__name__}: {exc}")
    return {"ok": True, **result}


# ---------- 可直接浏览的节点页 ----------

_LINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")


def _inline(text: str, prefix: str = "") -> str:
    text = html.escape(text, quote=False)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)

    def link(match: re.Match) -> str:
        target = match.group(1).strip()
        label = html.escape((match.group(2) or target).strip())
        if target.startswith("report:"):
            path = target[len("report:"):]
            return f'<a href="{html.escape(prefix + "/reports/" + path)}">{label}</a>'
        return f'<a href="{html.escape(prefix + "/graph/" + target)}">{label}</a>'

    return _LINK_RE.sub(link, text)


def render_markdown(markdown: str, prefix: str = "") -> str:
    """极简 markdown 渲染（够节点页用：标题/列表/引用/段落/链接/粗体/行内代码）。"""
    out: list[str] = []
    in_ul = False
    lines = markdown.splitlines()
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                lines = lines[index + 1:]
                break
    for raw_line in lines:
        line = raw_line.rstrip()
        if line.startswith("---") and not out:
            continue
        if line.startswith("# "):
            html_line = f"<h1>{_inline(line[2:], prefix)}</h1>"
        elif line.startswith("## "):
            html_line = f"<h2>{_inline(line[3:], prefix)}</h2>"
        elif line.startswith("### "):
            html_line = f"<h3>{_inline(line[4:], prefix)}</h3>"
        elif line.startswith(">"):
            html_line = f"<blockquote>{_inline(line[1:].strip(), prefix)}</blockquote>"
        elif re.match(r"^\s*[-*]\s+", line):
            item = _inline(re.sub(r"^\s*[-*]\s+", "", line), prefix)
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            html_line = f"<li>{item}</li>"
        else:
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if not line.strip():
                continue
            html_line = f"<p>{_inline(line, prefix)}</p>"
        if in_ul and not html_line.startswith("<li>"):
            out.append("</ul>")
            in_ul = False
        out.append(html_line)
    if in_ul:
        out.append("</ul>")
    return "\n".join(out)


_PAGE_CSS = """
/* 图谱页：与主面板 / 追溯页共用 tokens.css 的 DSH alias，不再有自己的暖纸 + 宋体 + 金色。
   版式（标题、统计条、列表面板、画布条）沿用原来的类名，只换视觉。 */
html { background: var(--dsw-alias-bg-base); }
body {
  margin: 0; padding: 32px clamp(20px, 4vw, 48px) 72px; max-width: 1180px;
  font: 14px/1.7 -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC",
    "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  color: var(--dsw-alias-label-primary); background: var(--dsw-alias-bg-base);
  -webkit-font-smoothing: antialiased;
}
.nav { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin: 0 0 24px;
  font-size: 12px; color: var(--dsw-alias-label-tertiary); }
.nav a { color: var(--dsw-alias-label-secondary); border: 0; }
.nav a:hover { color: var(--dsw-alias-state-business-primary); }
.eyebrow { margin: 0 0 8px; font-size: 11px; letter-spacing: .18em; font-weight: 600;
  text-transform: uppercase; color: var(--dsw-alias-state-business-primary); }
.eyebrow span { margin-left: 10px; letter-spacing: .04em; font-weight: 400;
  text-transform: none; color: var(--dsw-alias-label-tertiary); }
h1 { margin: 0 0 10px; font-size: clamp(24px, 3vw, 30px); font-weight: 600; line-height: 1.3;
  letter-spacing: -.01em; }
.lead { margin: 0 0 20px; max-width: 72ch; font-size: 14px; color: var(--dsw-alias-label-secondary); }
.stats { display: flex; flex-wrap: wrap; gap: 10px; margin: 18px 0 20px; }
.stat { flex: 1 1 130px; padding: 14px 16px; border: 1px solid var(--dsw-alias-border-l1);
  border-radius: var(--dsw-radius-lg); background: var(--dsw-alias-bg-layer-1); }
.stat b { display: block; font-size: 24px; font-weight: 600; line-height: 1.1;
  color: var(--dsw-alias-label-primary); font-variant-numeric: tabular-nums; }
.stat span { display: block; margin-top: 6px; font-size: 12px; color: var(--dsw-alias-label-tertiary); }
.panel { margin: 0 0 16px; padding: 16px 20px; border: 1px solid var(--dsw-alias-border-l1);
  border-radius: var(--dsw-radius-xl); background: var(--dsw-alias-bg-layer-1); }
.legend { display: flex; flex-wrap: wrap; gap: 8px 18px; margin: 0; font-size: 12.5px;
  color: var(--dsw-alias-label-secondary); }
.legend i { display: inline-block; width: 9px; height: 9px; margin-right: 7px; border-radius: 50%;
  vertical-align: 1px; }
.legend .line { display: inline-block; width: 18px; height: 2px; margin-right: 7px;
  vertical-align: 4px; border-radius: 2px; }
h2 { margin: 26px 0 10px; font-size: 16px; font-weight: 600; }
ul { padding-left: 18px; margin: 0; columns: 2; column-gap: 34px; }
li { margin: 5px 0; break-inside: avoid; font-size: 13.5px; }
a { color: inherit; text-decoration: none; }
a:hover { color: var(--dsw-alias-state-business-primary); }
blockquote { margin: 0; padding: 0; border: 0; background: none;
  color: var(--dsw-alias-label-secondary); font-size: 13.5px; }
code { padding: 1px 6px; border-radius: var(--dsw-radius-xs);
  background: var(--dsw-alias-bg-subtle); font-size: 12.5px; }
.muted { color: var(--dsw-alias-label-tertiary); font-size: 12px; }
.pill { display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px;
  border: 1px solid var(--dsw-alias-border-l2); border-radius: 999px; font-size: 11px;
  letter-spacing: .04em; color: var(--dsw-alias-label-tertiary); }
.canvas-wrap { padding: 12px; background: var(--dsw-alias-bg-layer-1); }
#kb-canvas { display: block; width: 100%; height: clamp(420px, 62vh, 720px);
  border-radius: var(--dsw-radius-md); background: transparent; cursor: grab; }
.canvas-bar { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin: 0 0 12px; }
.canvas-bar input { flex: 0 1 240px; padding: 8px 12px;
  border: 1px solid var(--dsw-alias-border-l2); border-radius: var(--dsw-radius-sm);
  background: var(--dsw-alias-bg-base); color: var(--dsw-alias-label-primary);
  font: 13px/1.4 inherit; outline: none; }
.canvas-bar input:focus { border-color: var(--dsw-alias-state-business-primary); }
.canvas-bar button { padding: 8px 14px; border: 1px solid var(--dsw-alias-border-l2);
  border-radius: var(--dsw-radius-sm); background: var(--dsw-alias-bg-layer-1);
  color: var(--dsw-alias-label-secondary); font: 13px inherit; cursor: pointer; }
.canvas-bar button:hover { border-color: var(--dsw-alias-state-business-primary);
  color: var(--dsw-alias-state-business-primary); }
#kb-meta { font-size: 12px; color: var(--dsw-alias-label-tertiary); font-variant-numeric: tabular-nums; }
.kb-progress { height: 2px; margin: -6px 0 10px; background: var(--dsw-alias-border-l1);
  border-radius: 2px; overflow: hidden; transition: opacity var(--dsw-duration) var(--dsw-ease); }
.kb-progress i { display: block; height: 100%; width: 0;
  background: var(--dsw-alias-state-business-primary); transition: width .12s linear; }
.kb-progress.is-idle { opacity: 0; }
#kb-panel { margin: 16px 0 0; min-height: 64px; font-size: 13.5px;
  color: var(--dsw-alias-label-secondary); }
#kb-panel h3 { margin: 0 0 6px; font-size: 17px; font-weight: 600;
  color: var(--dsw-alias-label-primary); }
#kb-panel .meta { font-size: 12px; color: var(--dsw-alias-label-tertiary); margin-bottom: 8px; }
button { font: inherit; font-size: 13px; cursor: pointer; }
.panel h3 a { color: var(--dsw-alias-label-primary); }
@media (max-width: 760px) { ul { columns: 1; } body { padding: 24px 18px 56px; } }
"""



def _shell(title: str, body: str, prefix: str, description: str = "", *, scripts: str = "") -> str:
    desc = description or "从知识库报告派生的实体与主题图谱：浏览节点、关系、共现边，并跳转到相关报告。"
    stats = kb_graph.graph_stats()
    total = int(stats.get("entities") or 0) + int(stats.get("topics") or 0)
    return render_page(
        title=title,
        document_title=f"{title} · 知识图谱",
        prefix=prefix,
        active="graph",
        content=body,
        description=desc,
        crumb=[("知识库", f"{prefix}/"), ("知识图谱", f"{prefix}/graph/"), (title, None)],
        inline_css=_PAGE_CSS,
        scripts=scripts,
        view_value=f"知识图谱 · {total} 个节点",
        counts={"graph": total},
        footer_note="节点与边由报告库确定性编译",
        top_note="知识图谱",
    )


def _node_index_links(pages: list[dict], prefix: str) -> str:
    return "".join(
        f'<a class="vk-index-link" href="{prefix}/graph/{html.escape(str(item["slug"]), quote=True)}">'
        f'<span>{html.escape(str(item["title"]))}</span>'
        f'<span>{html.escape(str(item["entity_type"] or item["kind"]))} · {int(item["report_count"])} 篇</span></a>'
        for item in pages
    )


@router.get("/graph/index", response_class=HTMLResponse)
def graph_index_html(request: Request):
    pages = kb_graph.page_list(limit=400)["items"]
    stats = kb_graph.graph_stats()
    prefix = _prefix(request)
    total = int(stats.get("entities") or 0) + int(stats.get("topics") or 0)

    def _list(kind: str) -> str:
        entries = [item for item in pages if item["kind"] == kind]
        return "".join(
            f'<li><a href="{prefix}/graph/{html.escape(str(item["slug"]), quote=True)}">{html.escape(item["title"])}</a>'
            f' <span class="muted">{html.escape(item["entity_type"] or "")} · {int(item["report_count"])} 篇</span></li>'
            for item in entries
        ) or "<li>暂无节点</li>"

    actions = (
        f'<span class="vk-tag">{total} 个节点</span>'
        f'<a class="vk-btn" href="{prefix}/graph/">打开可视化画布</a>'
    )
    body = (
        '<div class="stats">'
        f'<div class="stat"><b>{stats.get("entities", 0)}</b><span>实体节点</span></div>'
        f'<div class="stat"><b>{stats.get("topics", 0)}</b><span>主题节点</span></div>'
        f'<div class="stat"><b>{stats["links"]}</b><span>节点互链</span></div>'
        f'<div class="stat"><b>{stats.get("edges", 0)}</b><span>共现边</span></div>'
        "</div>"
        '<div class="panel"><p class="legend">'
        '<span><i style="background:var(--dsw-alias-state-business-primary)"></i>实体节点</span>'
        '<span><i style="background:var(--cat-essay)"></i>主题节点</span>'
        '<span><i class="line" style="background:var(--dsw-alias-label-tertiary)"></i>共现边</span>'
        '<span><i class="line" style="background:var(--dsw-alias-border-l3)"></i>互链边</span>'
        f'<span class="muted">{stats["sources"]} 条报告引用</span>'
        "</p></div>"
        f'<h2>实体节点（按提及报告数排序）</h2><div class="panel"><ul>{_list("entity")}</ul></div>'
        f'<h2>主题节点（按标签覆盖报告数排序）</h2><div class="panel"><ul>{_list("topic")}</ul></div>'
        '<p class="muted">节点与共现边由 <code>reports/</code> 的 AI 实体与标签确定性编译；'
        "重新编译见 <code>POST /api/graph/compile</code>。"
        "长文阅读与 AI 综述在「LLM Wiki」入口。</p>"
    )
    return HTMLResponse(render_page(
        title="节点索引",
        document_title="节点索引 · 知识图谱",
        prefix=prefix,
        active="graph",
        page_head=page_head_html(
            "KNOWLEDGE GRAPH · INDEX",
            "节点索引",
            "实体与主题节点的确定性索引；点击节点看详情，或打开可视化画布。",
            actions,
        ),
        content=body,
        description="知识图谱的实体与主题节点索引。",
        crumb=[("知识库", f"{prefix}/"), ("知识图谱", f"{prefix}/graph/"), ("节点索引", None)],
        inline_css=_PAGE_CSS,
        view_value=f"知识图谱 · {total} 个节点",
        counts={"graph": total},
        footer_note="节点与边由报告库确定性编译",
        top_note="知识图谱",
    ))


@router.get("/api/graph/graph")
def graph_data(limit: int = 140, min_weight: int = 0):
    return kb_store.graph_data(limit=min(max(limit, 20), 400), min_weight=max(0, min_weight))




@router.get("/graph/", response_class=HTMLResponse)
@router.get("/graph", response_class=HTMLResponse)
@router.get("/graph/canvas", response_class=HTMLResponse)
def graph_canvas_html(request: Request, q: str = "", focus: str = "", node: str = ""):
    """知识图谱主视图。带 q 时用追溯检索点亮命中报告引用的节点（检索 → 图谱的连法）。"""
    prefix = _prefix(request)
    stats = kb_graph.graph_stats()
    total = int(stats.get("entities") or 0) + int(stats.get("topics") or 0)
    pages = kb_graph.page_list(limit=400)["items"]

    lit: list[str] = []
    banner = ""
    query = (q or "").strip()
    if query:
        try:
            from app.services import kb_trace

            result = kb_trace.graph_focus(query, nodes=40)
            lit = [str(node["slug"]) for node in result.get("nodes") or []]
            banner = (
                f'<span>检索「{html.escape(query)}」命中 {len(result.get("paths") or [])} 篇报告，'
                f'点亮 {len(lit)} 个引用节点。</span>'
                f'<a href="{prefix}/trace?q={html.escape(query)}">回到追溯 →</a>'
            )
        except Exception:  # 点亮失败不影响画布本身
            banner = ""
    elif focus:
        lit = [part for part in focus.split(",") if part]
        banner = f'<span>点亮 {len(lit)} 个指定节点。</span><a href="{prefix}/graph/index">节点索引 →</a>'

    actions = (
        f'<span class="vk-tag">{total} 个节点 · {stats.get("links", 0)} 条互链</span>'
        f'<a class="vk-btn" href="{prefix}/graph/index">节点索引</a>'
    )
    layout = (
        '<div class="graph-layout">'
        '<section class="graph-card" aria-label="知识图谱画布">'
        '<div class="canvas-bar">'
        '<input id="kb-search" type="search" placeholder="过滤节点…" aria-label="过滤图谱节点" autocomplete="off">'
        '<button type="button" class="vk-btn sm" id="kb-refit">重新布局</button>'
        '<span id="kb-meta"></span>'
        '</div>'
        '<div class="kb-progress is-idle" id="kb-progress" aria-hidden="true"><i></i></div>'
        '<div class="graph-canvas"><canvas id="kb-canvas" aria-label="知识图谱"></canvas></div>'
        '<div id="kb-legend" class="graph-legend"></div>'
        '</section>'
        '<aside class="graph-side" aria-label="节点详情与索引">'
        '<div id="kb-panel">'
        '<div class="vk-side-card"><h3>选一个节点</h3>'
        '<p class="vk-side-muted">点击画布里的节点，查看类型、相邻关系与来源报告。</p></div>'
        '</div>'
        '<details class="vk-side-card vk-graph-index">'
        f'<summary>节点索引 <span class="vk-index-count">{len(pages)} 个</span></summary>'
        f'<div class="vk-index-list">{_node_index_links(pages, prefix)}</div>'
        '</details>'
        '</aside>'
        '</div>'
    )
    # 查询/聚焦态保留 p.lead 横幅（追溯页 e2e 与旧链接文案都依赖这个元素）；无查询时是说明条。
    if banner:
        toolrow = f'<p class="lead vk-graph-banner">{banner}</p>'
    else:
        toolrow = (
            '<div class="vk-toolrow"><span>滚轮缩放 · 拖拽平移 · 输入过滤只压暗不重排 · 点击节点看详情</span>'
            f'<a href="{prefix}/graph/index">节点索引 →</a></div>'
        )
    lit_json = json.dumps(lit).replace("<", "\\u003c")
    select_json = json.dumps((node or "").strip()[:200]).replace("<", "\\u003c")
    scripts = (
        f"<script>window.__KB_PREFIX__={prefix!r};window.__KB_LIT__={lit_json};"
        f"window.__KB_SELECT__={select_json};</script>"
        f'<script src="{prefix}/static/graph-canvas.js?v={ASSET_VERSION}"></script>'
    )
    return HTMLResponse(render_page(
        title="知识图谱",
        document_title="知识图谱 · 知识库",
        prefix=prefix,
        active="graph",
        page_head=page_head_html(
            "KNOWLEDGE GRAPH",
            "知识图谱",
            "节点是抽取出的对象，连线是关系。点一个节点，看它的类型、相邻关系与来源报告；颜色就是实体分组。",
            actions,
        ),
        content=toolrow + layout,
        description="知识图谱：实体与主题节点、共现与互链关系，可追溯来源报告。",
        crumb=[("知识库", f"{prefix}/"), ("知识图谱", None)],
        inline_css=_PAGE_CSS,
        scripts=scripts,
        view_value=f"知识图谱 · {total} 个节点",
        counts={"graph": total},
        footer_note="节点与边由报告库确定性编译",
        top_note="知识图谱",
    ))


@router.get("/graph/{slug:path}", response_class=HTMLResponse)
def graph_node_html(slug: str, request: Request):
    page = kb_graph.page_detail(slug)
    if not page:
        return HTMLResponse(_shell("未找到", "<h1>未找到该节点</h1>", _prefix(request)), status_code=404)
    body = render_markdown(page["body_md"], _prefix(request))
    node_desc = (page.get("summary") or "").strip()[:140] or f'{page.get("title", "")}：知识图谱节点与相关报告。'
    return HTMLResponse(_shell(page["title"], f'<article class="vk-node-doc">{body}</article>', _prefix(request), node_desc))
