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
    for raw_line in markdown.splitlines():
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
  margin: 0; padding: 32px clamp(20px, 4vw, 48px) 72px; max-width: 960px;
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
.lead { margin: 0 0 20px; max-width: 58ch; font-size: 14px; color: var(--dsw-alias-label-secondary); }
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
a { color: inherit; text-decoration: none; border-bottom: 1px solid var(--dsw-alias-border-l2); }
a:hover { color: var(--dsw-alias-state-business-primary); border-bottom-color: currentColor; }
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



def _shell(title: str, body: str, prefix: str, description: str = "") -> str:
    desc = html.escape(
        description
        or "从知识库报告派生的实体与主题图谱：浏览节点、关系、共现边，并跳转到相关报告。"
    )
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<meta name="description" content="{desc}" />
<meta property="og:type" content="article" />
<meta property="og:title" content="{html.escape(title)} · 知识图谱" />
<meta property="og:description" content="{desc}" />
<title>{html.escape(title)} · 知识图谱</title>
<link rel="icon" type="image/svg+xml" href="{prefix}/static/icon-book.svg?v={ASSET_VERSION}" />
<link rel="stylesheet" href="{prefix}/static/tokens.css?v={ASSET_VERSION}" />
<script>(function(){{try{{var s=localStorage.getItem('bl_theme');var d=window.matchMedia('(prefers-color-scheme: dark)').matches;document.documentElement.setAttribute('data-theme',s||(d?'dark':'light'));}}catch(e){{}}}})();</script>
<style>{_PAGE_CSS}</style>{'<style>body{max-width:none}</style>' if title == "图谱画布" else ''}</head>
<body><div class="nav"><a href="{prefix}/graph/">知识图谱索引</a> · <a href="{prefix}/">返回知识库</a></div>
{body}</body></html>"""


@router.get("/graph/", response_class=HTMLResponse)
@router.get("/graph", response_class=HTMLResponse)
def graph_index_html(request: Request):
    pages = kb_graph.page_list(limit=400)["items"]
    stats = kb_graph.graph_stats()

    def _list(kind: str) -> str:
        entries = [item for item in pages if item["kind"] == kind]
        return "".join(
            f'<li><a href="{_prefix(request)}/graph/{item["slug"]}">{html.escape(item["title"])}</a>'
            f' <span class="muted">{html.escape(item["entity_type"] or "")} · {item["report_count"]} 篇</span></li>'
            for item in entries
        ) or "<li>暂无节点</li>"

    body = (
        '<p class="eyebrow">Knowledge graph<span>知识图谱 · 确定性编译</span></p>'
        "<h1>每一篇报告，都在这里长成网。</h1>"
        '<p class="lead">节点来自报告的 AI 实体与标签，边来自共现与互链；没有模型参与也能重建、可追溯到来源报告。</p>'
        '<div class="stats">'
        f'<div class="stat"><b>{stats.get("entities", 0)}</b><span>实体节点</span></div>'
        f'<div class="stat"><b>{stats.get("topics", 0)}</b><span>主题节点</span></div>'
        f'<div class="stat"><b>{stats["links"]}</b><span>节点互链</span></div>'
        f'<div class="stat"><b>{stats.get("edges", 0)}</b><span>共现边</span></div>'
        "</div>"
        '<div class="panel"><p class="legend">'
        f'<span><i style="background:var(--dsw-alias-state-business-primary)"></i>实体节点（{stats.get("entities", 0)}）</span>'
        f'<span><i style="background:var(--cat-essay)"></i>主题节点（{stats.get("topics", 0)}）</span>'
        '<span><i class="line" style="background:var(--dsw-alias-label-tertiary)"></i>共现边</span>'
        '<span><i class="line" style="background:var(--dsw-alias-border-l3)"></i>互链边</span>'
        f'<span class="muted">{stats["sources"]} 条报告引用</span>'
        "</p></div>"
        f'<div class="panel"><p><a href="{_prefix(request)}/graph/canvas">打开可视化画布 →</a>'
        '<span class="pill" style="margin-left:10px">canvas · force layout</span></p></div>'
        f'<h2>实体节点（按提及报告数排序）</h2><div class="panel"><ul>{_list("entity")}</ul></div>'
        f'<h2>主题节点（按标签覆盖报告数排序）</h2><div class="panel"><ul>{_list("topic")}</ul></div>'
        '<p class="muted">节点与共现边由 <code>reports/</code> 的 AI 实体与标签确定性编译；'
        "重新编译见 <code>POST /api/graph/compile</code>。"
        "长文阅读与 AI 综述在「LLM Wiki」入口。</p>"
    )
    return HTMLResponse(_shell("知识图谱索引", body, _prefix(request)))


@router.get("/api/graph/graph")
def graph_data(limit: int = 140, min_weight: int = 0):
    return kb_store.graph_data(limit=min(max(limit, 20), 400), min_weight=max(0, min_weight))




@router.get("/graph/canvas", response_class=HTMLResponse)
def graph_canvas_html(request: Request, q: str = "", focus: str = ""):
    """图谱画布。带 q 时用追溯检索点亮命中报告引用的节点（检索 → 图谱的连法）。"""
    prefix = _prefix(request)
    lit: list[str] = []
    banner = ""
    query = (q or "").strip()
    if query:
        try:
            from app.services import kb_trace

            result = kb_trace.graph_focus(query, nodes=40)
            lit = [str(node["slug"]) for node in result.get("nodes") or []]
            banner = (
                f'<p class="lead">检索「{html.escape(query)}」命中 {len(result.get("paths") or [])} 篇报告，'
                f'点亮 {len(lit)} 个引用它们的节点。'
                f'<a href="{prefix}/trace?q={html.escape(query)}">回到追溯 →</a></p>'
            )
        except Exception:  # 点亮失败不影响画布本身
            banner = ""
    elif focus:
        lit = [part for part in focus.split(",") if part]
        banner = f'<p class="lead">点亮 {len(lit)} 个指定节点。<a href="{prefix}/graph/">回到节点索引 →</a></p>'
    body = (
        '<p class="eyebrow">Graph studio<span>可视化画布 · 分组簇 + 力导向</span></p>'
        "<h1>看清楚，链接往哪里生长。</h1>"
        + (banner or '<p class="lead">滚轮缩放、拖拽平移、输入过滤（只压暗不重排）；点节点看详情与相关节点；颜色就是实体分组（主题/产品/公司/指数/人物/地点）。'
           f'<a href="{prefix}/graph/">回到节点索引 →</a></p>')
        + '<div class="panel canvas-wrap">'
        '<div class="canvas-bar"><input id="kb-search" placeholder="过滤节点…">'
        '<button id="kb-refit">重新布局</button>'
        '<span id="kb-meta"></span></div>'
        '<div class="kb-progress is-idle" id="kb-progress" aria-hidden="true"><i></i></div>'
        '<canvas id="kb-canvas"></canvas>'
        '<div id="kb-legend" class="legend"></div>'
        "</div>"
        '<div class="panel" id="kb-panel">点一个节点，这里显示它的类型、提及报告数与相关节点。</div>'
        f"<script>window.__KB_PREFIX__={prefix!r};window.__KB_LIT__={json.dumps(lit)};</script>"
        f'<script src="{prefix}/static/graph-canvas.js?v={ASSET_VERSION}"></script>'
    )
    return HTMLResponse(_shell("图谱画布", body, prefix))


@router.get("/graph/{slug:path}", response_class=HTMLResponse)
def graph_node_html(slug: str, request: Request):
    page = kb_graph.page_detail(slug)
    if not page:
        return HTMLResponse(_shell("未找到", "<h1>未找到该节点</h1>", _prefix(request)), status_code=404)
    body = render_markdown(page["body_md"], _prefix(request))
    node_desc = (page.get("summary") or "").strip()[:140] or f'{page.get("title", "")}：知识图谱节点与相关报告。'
    return HTMLResponse(_shell(page["title"], body, _prefix(request), node_desc))
