"""检索追溯接口与页面：`/kb/trace` 与 `/api/kb/trace*`。

页面形态：左边是「命中的块」，右边是「原文的块流」，中间用光线把命中块连到它在原文里的
位置。数据全部来自块索引（`kb_block`），不重新解析文档。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from fastapi.templating import Jinja2Templates

from app.config import APP_VERSION, ASSET_VERSION, ROUTE_PREFIX, TEMPLATES_DIR
from app.services import kb_block, kb_trace

logger = logging.getLogger("dsh-kb.trace.routes")

router = APIRouter()
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"ok": False, "error": message})


def _prefix(request: Request) -> str:
    """根据访问路径决定内链前缀：DSH iframe 用 /kb，直连后端用空。"""
    if request.url.path.startswith(ROUTE_PREFIX + "/"):
        return ROUTE_PREFIX
    return ""


@router.get("/kb/trace")
def trace_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="trace.html",
        context={
            "app_title": "检索追溯",
            "app_version": APP_VERSION,
            "asset_version": ASSET_VERSION,
            "prefix": _prefix(request),
        },
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/api/kb/trace")
def trace_search(q: str = "", docs: int = 12, per_doc: int = 4, limit: int = 16):
    result = kb_trace.search(
        q,
        limit_docs=min(max(docs, 1), 30),
        per_doc=min(max(per_doc, 1), 12),
        limit_hits=min(max(limit, 1), 60),
    )
    if not result.get("ok"):
        return _error(422, result.get("error") or "查询失败")
    return result


@router.get("/api/kb/trace/doc")
def trace_doc(path: str = ""):
    result = kb_trace.doc_blocks(path)
    if not result.get("ok"):
        return _error(404, result.get("error") or "报告不存在")
    return result


@router.get("/api/kb/trace/graph")
def trace_graph(q: str = "", nodes: int = 40):
    if not (q or "").strip():
        return _error(422, "查询不能为空")
    return kb_trace.graph_focus(q, nodes=min(max(nodes, 1), 120))


@router.get("/api/kb/trace/stats")
def trace_stats():
    return kb_trace.stats()


@router.post("/api/kb/trace/build")
def trace_build(force: bool = False, path: str = "", limit: int = 0):
    if path:
        return kb_block.rebuild(path)
    return kb_block.backfill(limit=limit or None, force=force)


@router.post("/api/kb/trace/embed")
def trace_embed(limit: int = 0):
    return kb_block.embed_pending(limit=limit or None)
