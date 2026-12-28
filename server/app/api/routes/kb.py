"""知识库接口：列表、层次树、全文检索、报告详情、已读/收藏状态、AI sidecar。"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

from app import config
from app.services import (kb_ai, kb_ask, kb_blob, kb_classify, kb_clip, kb_digest as kb_digest_service,
                          kb_diff, kb_dupes, kb_embed, kb_enrich, kb_evidence, kb_export,
                          kb_ingest as kb_ingest_service, kb_on_ingest, kb_public,
                          kb_search as kb_search_service, kb_source as kb_source_service,
                          kb_store, kb_tags as kb_tags_service, kb_trace)

logger = logging.getLogger("dsh-kb.routes")

router = APIRouter(prefix="/api")

MAX_LIMIT = 500
MAX_ENRICH = 50


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"ok": False, "error": message})


@router.get("/kb")
def list_kb(
    q: str = "",
    category: str = "",
    series: str = "",
    tag: str = "",
    date_from: str = "",
    date_to: str = "",
    view: str = "all",
    channel: str = "",
    credibility: str = "",
    sort: str = "date_desc",
    offset: int = 0,
    limit: int = 0,
    refresh: bool = False,
) -> dict:
    # 读接口保持纯读：定期同步由 kb-sync 线程负责，只有显式 refresh=1 才当场扫。
    stats = {"scan_total": 0}
    if refresh:
        stats = kb_store.sync(force=True)
    items, total = kb_store.list_reports(
        q=q,
        category=category,
        series=series,
        tag=tag,
        date_from=date_from,
        date_to=date_to,
        view=view,
        channel=channel,
        credibility=credibility,
        sort=sort,
        offset=max(0, offset),
        limit=max(0, min(MAX_LIMIT, limit)),
    )
    return {"items": items, "total": total, "scan_total": stats["scan_total"]}


@router.get("/kb/tree")
def kb_tree(
    q: str = "",
    category: str = "",
    date_from: str = "",
    date_to: str = "",
    view: str = "all",
    tag: str = "",
    channel: str = "",
    credibility: str = "",
    refresh: bool = False,
) -> dict:
    stats = {"scan_total": 0}
    if refresh:
        stats = kb_store.sync(force=True)
    payload = kb_store.tree(
        q=q, category=category, date_from=date_from, date_to=date_to, view=view, tag=tag,
        channel=channel, credibility=credibility,
    )
    payload["scan_total"] = stats["scan_total"]
    return payload


@router.get("/kb/search")
def kb_search(
    q: str = "",
    category: str = "",
    series: str = "",
    date_from: str = "",
    date_to: str = "",
    view: str = "all",
    tag: str = "",
    channel: str = "",
    credibility: str = "",
    scope: str = "all",
    sort: str = "",
    offset: int = 0,
    limit: int = 20,
    mode: str = "auto",
) -> dict:
    """检索：默认 auto（有向量就混合排序，否则词法）；可显式 lexical/hybrid。"""
    if not q.strip():
        return {"q": q, "items": [], "total": 0, "mode": "lexical"}
    result = kb_search_service.search(
        q,
        category=category,
        series=series,
        date_from=date_from,
        date_to=date_to,
        view=view,
        tag=tag,
        channel=channel,
        credibility=credibility,
        scope=scope,
        sort=sort,
        offset=max(0, offset),
        limit=max(1, min(100, limit)),
        mode=mode,
    )
    return {"q": q, "items": result["items"], "total": result["total"], "mode": result["mode"]}


@router.get("/kb/tags")
def kb_tag_list(q: str = "", limit: int = 200) -> dict:
    """标签列表（按报告数倒序）；用于左导航「标签」与筛选。"""
    return {"tags": kb_store.tags_overview(keyword=q, limit=max(1, min(500, limit)))}


@router.get("/kb/events")
def kb_events(path: str = "", limit: int = 50) -> dict:
    """变更轨迹（AI 重分类/改标签、状态变更）；path 为空时返回全局最近事件。"""
    return {"events": kb_store.events_for(path=path, limit=max(1, min(200, limit)))}


@router.get("/kb/embed/stats")
def kb_embed_stats() -> dict:
    status = kb_embed.status()
    status["stats"] = kb_store.embed_stats(config.EMBED_MODEL)
    return status


class KbAskFilters(BaseModel):
    category: str = ""
    series: str = ""
    date_from: str = ""
    date_to: str = ""
    view: str = "all"
    tag: str = ""
    channel: str = ""
    credibility: str = ""


class KbAskBody(BaseModel):
    question: str = ""
    limit: int = 6
    scope: str = "all"
    filters: KbAskFilters | None = None


class KbAiBody(BaseModel):
    provider: str = ""
    model: str = ""


class KbClipBody(BaseModel):
    text: str = ""


@router.get("/kb/ai")
def kb_ai_settings() -> dict:
    """模型设置：可用模型目录 + 当前选择 + 可用性。"""
    info = kb_ai.status(force=True)
    catalog = kb_ai.catalog(force=True)
    return {
        "ok": True,
        **info,
        "providers": catalog.get("providers") or [],
        "default": catalog.get("default"),
    }


@router.post("/kb/ai")
def kb_ai_save(body: KbAiBody) -> dict:
    """保存模型选择；provider/model 传空表示回到 DSH 默认模型。"""
    provider = (body.provider or "").strip()
    model = (body.model or "").strip()
    if not provider or not model:
        from app.services import kb_store as _store

        _store.set_setting("ai_selection", "")
        return {"ok": True, "selected": None, "status": kb_ai.status(force=True)}

    catalog = kb_ai.catalog(force=True)
    providers = {str(item.get("id")): item for item in catalog.get("providers") or []}
    entry = providers.get(provider)
    models = {str(item.get("id")) for item in (entry or {}).get("models") or []}
    if entry is None or model not in models:
        return {"ok": False, "error": f"模型不可用：{provider}/{model}"}

    kb_ai.save_selection(provider, model)
    return {
        "ok": True,
        "selected": {"provider": provider, "model": model},
        "status": kb_ai.status(force=True),
    }


@router.post("/kb/clip")
def kb_clip_text(body: KbClipBody) -> dict:
    """剪藏：从粘贴的分享文本里提链接，抓正文存成知识库报告（带出处）。"""
    text = (body.text or "").strip()
    if not text:
        return _error(400, "粘贴内容为空")
    result = kb_clip.clip_text(text[:20000])
    # 剪藏也是入库：跟 /kb/ingest、/kb/upload 一样触发一次（enrich + classify）。
    kb_on_ingest.schedule(
        [item["path"] for item in (result.get("items") or []) if item.get("ok") and item.get("path")]
    )
    return result


def _ask_kwargs(body: KbAskBody, limit: int) -> dict:
    """默认范围保持旧调用形态，避免旧 monkeypatch/调用方被迫接受新参数。"""
    kwargs: dict = {"limit": limit}
    scope = str(body.scope or "all").strip().lower()
    if scope != "all" or body.filters is not None:
        kwargs.update(scope=scope, filters=body.filters)
    return kwargs


@router.post("/kb/ask")
def kb_ask_question(body: KbAskBody) -> dict:
    """RAG 问答：语义检索 + 模型作答 + 出处（经 DSH AI 桥，无需单独配置密钥）。"""
    if not kb_ai.is_configured():
        return _error(503, "AI 未配置：缺少 DSH AI 桥密钥（server/.ai-secret）")
    return kb_ask.answer(body.question, **_ask_kwargs(body, max(1, min(6, int(body.limit or 6)))))


@router.post("/kb/ask/stream")
def kb_ask_stream(body: KbAskBody):
    """流式 RAG 问答（SSE）：先 citations，再逐段 delta，最后 done。

    前端用 fetch + ReadableStream 消费；不支持流式的客户端可以继续用 /api/kb/ask。
    """
    if not kb_ai.is_configured():
        return _error(503, "AI 未配置：缺少 DSH AI 桥密钥（server/.ai-secret）")
    limit = max(1, min(6, int(body.limit or 6)))

    def event_stream():
        try:
            for kind, payload in kb_ask.answer_stream(body.question, **_ask_kwargs(body, limit)):
                data = json.dumps(payload, ensure_ascii=False)
                yield f"event: {kind}\ndata: {data}\n\n"
        except Exception as exc:  # noqa: BLE001 - 流式响应里只能把错误写成事件
            logger.warning("流式问答异常：%s", exc)
            yield 'event: error\ndata: {"error": "服务端异常，请稍后重试"}\n\n'

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"cache-control": "no-cache", "x-accel-buffering": "no"},
    )


class KbEmbedBody(BaseModel):
    limit: int = 16
    force: bool = False


@router.post("/kb/embed")
def kb_embed_build(body: KbEmbedBody | None = None) -> dict:
    """手动补齐向量（后台线程也会自动补）。"""
    limit = max(1, min(128, int((body.limit if body else None) or config.EMBED_BATCH)))
    return kb_search_service.build_pending(limit)


@router.get("/kb/report/{path:path}")
def kb_report(path: str) -> dict:
    item = kb_store.get_report(path)
    if item is None:
        return _error(404, "报告不存在或尚未建立索引")
    return {"item": item}


class KbBulkBody(BaseModel):
    paths: list[str] = []
    read: bool | None = None
    starred: bool | None = None
    public: bool | None = None
    later: bool | None = None


class KbStateBody(BaseModel):
    path: str
    read: bool | None = None
    starred: bool | None = None
    later: bool | None = None


class KbSourceMetaBody(BaseModel):
    path: str
    source_credibility: str | None = None
    source_scope: str | None = None


@router.post("/kb/state")
def kb_set_state(body: KbStateBody):
    rel = (body.path or "").strip().lstrip("/")
    if not rel or ".." in rel.split("/") or not rel.lower().endswith((".html", ".htm")):
        return _error(400, "无效的报告路径")
    result = kb_store.set_state(rel, read=body.read, starred=body.starred, later=body.later)
    if result is None:
        return _error(404, "报告不存在或尚未建立索引")
    return result


@router.post("/kb/source-meta")
def kb_set_source_meta(body: KbSourceMetaBody):
    """人工设置来源可信度与适用范围（高 / 中 / 低 / 未标，+ 一句话边界）。"""
    rel = (body.path or "").strip().lstrip("/")
    if not rel or ".." in rel.split("/"):
        return _error(400, "无效的报告路径")
    if body.source_credibility is None and body.source_scope is None:
        return _error(400, "没有要更新的来源信息")
    try:
        result = kb_store.set_source_meta(
            rel,
            source_credibility=body.source_credibility,
            source_scope=body.source_scope,
        )
    except ValueError as exc:
        return _error(400, str(exc))
    if result is None:
        return _error(404, "报告不存在或尚未建立索引")
    return {"ok": True, **result}


@router.post("/kb/bulk")
def kb_bulk(body: KbBulkBody):
    """批量标记已读/收藏/公开（最多 500 篇，重复路径自动去重）。"""
    if body.read is None and body.starred is None and body.public is None and body.later is None:
        return _error(400, "没有要更新的字段")
    if not body.paths:
        return _error(400, "paths 不能为空")
    if len(body.paths) > 500:
        return _error(400, "一次最多批量更新 500 篇")
    valid: list[str] = []
    for raw in body.paths:
        rel = (raw or "").strip().lstrip("/")
        if not rel or ".." in rel.split("/") or not rel.lower().endswith((".html", ".htm")):
            continue
        valid.append(rel)
    if not valid:
        return _error(400, "无效的报告路径")
    result = kb_store.bulk_update(
        valid, read=body.read, starred=body.starred, public=body.public, later=body.later
    )
    return {"ok": True, **result}


# ---------- P1：AI sidecar ----------


@router.get("/kb/ai/stats")
def kb_ai_stats() -> dict:
    model = kb_ai.model_label()
    return {"configured": kb_ai.is_configured(), "model": model, **kb_store.ai_stats()}


class KbEnrichBody(BaseModel):
    path: str = ""
    limit: int = 3
    force: bool = False
    retry_failed: bool = False


@router.post("/kb/enrich")
def kb_enrich_reports(body: KbEnrichBody):
    """手动补 AI sidecar（默认小批量，适合前端「生成 AI 摘要」按钮和外部脚本）。"""
    if not kb_ai.is_configured():
        return _error(503, "AI 未配置：缺少 DSH AI 桥密钥（server/.ai-secret）")
    path = (body.path or "").strip().lstrip("/")
    if path:
        if ".." in path.split("/") or not path.lower().endswith((".html", ".htm")):
            return _error(400, "无效的报告路径")
        return kb_enrich.enrich_report(path, force=body.force)
    limit = max(1, min(MAX_ENRICH, int(body.limit or 3)))
    return kb_enrich.enrich_pending(limit=limit, include_failed=body.retry_failed or body.force)


# ---------- R1：AI 分类 ----------


@router.get("/kb/classify/stats")
def kb_classify_stats() -> dict:
    model = kb_ai.model_label()
    return {"configured": kb_ai.is_configured(), "model": model, **kb_store.classify_stats()}


class KbClassifyBody(BaseModel):
    path: str = ""
    limit: int = 3
    force: bool = False
    retry_failed: bool = False


@router.post("/kb/classify")
def kb_classify_reports(body: KbClassifyBody):
    """手动触发 AI 分类（单篇或小批量）；后台线程会自动补齐剩余。"""
    if not kb_ai.is_configured():
        return _error(503, "AI 未配置：缺少 DSH AI 桥密钥（server/.ai-secret）")
    path = (body.path or "").strip().lstrip("/")
    if path:
        if ".." in path.split("/") or not path.lower().endswith((".html", ".htm")):
            return _error(400, "无效的报告路径")
        result = kb_classify.classify_report(path, force=body.force)
        return {"ok": bool(result.get("ok")), **result}
    limit = max(1, min(MAX_ENRICH, int(body.limit or 3)))
    return kb_classify.classify_pending(limit=limit, include_failed=body.retry_failed or body.force)


# ---------- P5：周报 / 主题聚合 ----------


# ---------- v0.20：整理（标签合并 / 疑似重复） ----------


class TagMergeBody(BaseModel):
    canonical: str = ""
    aliases: list[str] = []


@router.get("/kb/tags/merges")
def kb_tag_merges(limit: int = 20) -> dict:
    """近重复标签的合并建议（只读，不写库）。"""
    groups = kb_tags_service.suggest_merges(limit=max(1, min(limit, 50)))
    return {"ok": True, "groups": groups, "total": len(groups)}


@router.post("/kb/tags/merge")
def kb_tag_merge(body: TagMergeBody) -> dict:
    result = kb_tags_service.apply_merge(body.canonical, body.aliases)
    if not result.get("ok"):
        return _error(400, result.get("error") or "合并失败")
    return result


@router.get("/kb/tags/aliases")
def kb_tag_aliases(limit: int = 200) -> dict:
    return {"ok": True, "aliases": kb_tags_service.list_aliases(limit=limit)}


@router.delete("/kb/tags/aliases/{alias}")
def kb_tag_alias_remove(alias: str) -> dict:
    return {"ok": kb_tags_service.remove_alias(alias)}


@router.get("/kb/neighbors")
def kb_neighbors(path: str = "", limit: int = 5) -> dict:
    """同系列的前后几期（对比用）。"""
    return {"ok": True, "items": kb_diff.neighbors(path, limit=max(1, min(limit, 10)))}


@router.get("/kb/diff")
def kb_diff_view(a: str = "", b: str = "") -> dict:
    """两期报告的正文差异。"""
    return kb_diff.diff_reports(a, b)


@router.get("/kb/evidence")
def kb_evidence_only(
    q: str = "",
    limit: int = 8,
    scope: str = "all",
    category: str = "",
    series: str = "",
    date_from: str = "",
    date_to: str = "",
    view: str = "all",
    tag: str = "",
    channel: str = "",
    credibility: str = "",
) -> dict:
    """只看证据：不生成结论，返回命中的原文段落与出处。"""
    filters = {
        "category": category,
        "series": series,
        "date_from": date_from,
        "date_to": date_to,
        "view": view,
        "tag": tag,
        "channel": channel,
        "credibility": credibility,
    }
    return kb_evidence.collect(
        q, limit=max(1, min(limit, 20)), scope=scope, filters=filters
    )


@router.get("/kb/source")
def kb_source_snippet(path: str = "", q: str = "", ord: int = -1):
    """取一条来源的展示片段：报告块 / wiki 文章 / 图谱节点。"""
    if not (path or "").strip():
        return _error(422, "path 不能为空")
    result = kb_source_service.source(path, q=q, ord=ord)
    if not result.get("ok"):
        return _error(404, result.get("error") or "来源不存在")
    return result


@router.get("/kb/recall")
def kb_recall(q: str = "", limit: int = 6, mode: str = "auto") -> dict:
    """召回测试：返回检索候选及报告的首个命中块（不调模型、不写库）。"""
    query = (q or "").strip()
    if not query:
        return _error(422, "查询不能为空")
    limit = max(1, min(12, limit))
    started = time.monotonic()
    result = kb_search_service.search(query, limit=limit, offset=0, mode=mode)
    items = result.get("items") or []
    report_paths = [
        str(item.get("path") or "")
        for item in items
        if (item.get("kind") or "report") == "report"
    ]
    try:
        block_map = kb_trace.best_blocks(query, report_paths, text_limit=280)
    except Exception as exc:  # noqa: BLE001 —— 块定位是增强项，失败仍返回检索结果
        logger.warning("召回块定位失败：%s", exc)
        block_map = {}
    out: list[dict] = []
    for item in items:
        kind = item.get("kind") or "report"
        path = str(item.get("path") or "")
        block = None
        if kind == "report":
            block = (block_map.get(path) or [None])[0]
        score = float(item.get("score") or 0)
        if score <= 0 and block:
            score = float(block.get("score") or 0)
        if score <= 0:
            # 词法兜底的报告列表不返回分数；用命中位置折算一个可比较的排序分，避免 UI 全是 0。
            score = {"title": 1.0, "body": 0.55}.get(str(item.get("match") or ""), 0)
        url = item.get("url") or ""
        if not url:
            if kind == "article":
                url = f"wiki/{item.get('slug') or path.removeprefix('article:')}"
            elif kind == "node":
                url = f"wiki/{item.get('slug') or path.removeprefix('node:')}"
            else:
                url = f"reports/{path}"
        out.append({
            "kind": kind,
            "title": item.get("title") or "",
            "path": path,
            "url": url,
            "date": item.get("date") or "",
            "category": item.get("category") or "",
            "score": round(score, 4),
            "semantic_score": float(item.get("semantic_score") or 0),
            "match": str(item.get("match") or ""),
            "snippet": item.get("snippet") or item.get("summary") or "",
            "summary": item.get("summary_ai") or item.get("summary") or "",
            "block": block,
        })
    return {
        "ok": True,
        "q": query,
        "mode": result.get("mode") or "lexical",
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "total": int(result.get("total") or 0),
        "items": out,
    }


@router.get("/kb/export")
def kb_export_markdown(category: str = "", channel: str = ""):
    """整库导出成 Markdown zip（每篇一个 .md + README 索引）。"""
    data, info = kb_export.build_markdown_zip(category=category, channel=channel)
    stamp = datetime.now().strftime("%Y%m%d")
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="dsh-kb-{stamp}.zip"',
            "X-Kb-Export-Count": str(info["count"]),
        },
    )


@router.get("/kb/duplicates")
def kb_duplicates(threshold: float = 0.8, limit: int = 20) -> dict:
    """疑似重复报告对：只报告，不自动处理。"""
    pairs = kb_dupes.find_duplicates(threshold=threshold, limit=max(1, min(limit, 50)))
    return {
        "ok": True,
        "pairs": list(pairs),
        "scanned": getattr(pairs, "scanned", 0),
        "pairs_checked": getattr(pairs, "pairs_checked", 0),
        "elapsed_ms": round(getattr(pairs, "elapsed_ms", 0.0), 1),
        "threshold": threshold,
    }


@router.get("/kb/review")
def kb_review(limit: int = 3, today: str = "", seed: int = 0) -> dict:
    """回顾：往年今天 / 还没读 / 随便翻翻，各取 limit 篇。

    默认按当天日期当种子（同一天结果稳定）；seed 非 0 时按它洗牌，「换一批」用。
    """
    return {"ok": True, **kb_store.review(limit=limit, today=today, seed=seed)}


@router.get("/kb/digest")
def kb_digest(days: int = 7, refresh: bool = False) -> dict:
    """窗口内报告的主题聚合 + 模型周报。

    有缓存直接返回；没有缓存且模型可用时起后台任务、返回 state=running，
    前端轮询——同步等模型写 60–90 秒会把这个请求和前端一起拖死。
    """
    result = kb_digest_service.build_async(days=days, refresh=refresh)
    if result.get("state") == "ready":
        return {"ok": True, "state": "ready", **result["digest"]}
    return {"ok": True, **result}


# ---------- P6：公开报告（对外只读共享） ----------


class KbPublicBody(BaseModel):
    path: str = ""
    public: bool = True


@router.get("/kb/public")
def kb_public_state() -> dict:
    """当前公开集合 + 外链基址，供前端显示「公开」徽标与复制链接。"""
    return {"ok": True, "base": config.PUBLIC_BASE_URL, "paths": sorted(kb_public.flags())}


@router.post("/kb/public")
def kb_set_public(body: KbPublicBody):
    """切换一篇报告的公开状态；只有真实存在的 .html/.htm 报告可以公开。"""
    rel = kb_public.normalize_rel(body.path)
    if rel is None or not kb_public.is_report_rel(rel):
        return _error(400, "无效的报告路径")
    if not kb_public.report_exists(rel):
        return _error(404, "报告不存在")
    try:
        result = kb_public.set_public(rel, bool(body.public))
    except ValueError as exc:
        return _error(409, str(exc))
    return {"ok": True, **result, "url": kb_public.public_url(rel) if body.public else ""}


# ---------- v0.9：投喂入口（DB-first，不写 reports/） ----------


class KbIngestBody(BaseModel):
    text: str = ""
    url: str = ""
    title: str = ""
    published_at: str = ""
    category: str = ""
    series: str = ""
    tags: list[str] = []
    source: str = "paste"


def _split_tags(raw: str) -> list[str]:
    return [item.strip().lstrip("#") for item in (raw or "").replace("，", ",").split(",") if item.strip()]


@router.post("/kb/ingest")
def kb_ingest(body: KbIngestBody):
    """投喂纯文本 / Markdown / 网页链接。"""
    tags = [t for t in (body.tags or []) if t.strip()]
    if (body.url or "").strip():
        result = kb_ingest_service.ingest_url(
            body.url.strip(),
            title=body.title,
            published_at=body.published_at,
            category=body.category,
            series=body.series,
            tags=tags,
            source=body.source or "url",
        )
    else:
        result = kb_ingest_service.ingest_text(
            body.text,
            title=body.title,
            published_at=body.published_at,
            category=body.category,
            series=body.series,
            tags=tags,
            source=body.source or "paste",
        )
    if not result.get("ok"):
        return _error(400, result.get("error") or "投喂失败")
    # 入库即触发一次（enrich + classify，一批结束补一篇 Wiki），不做定时轮询。
    kb_on_ingest.schedule([(result.get("document") or {}).get("path")])
    return result


@router.post("/kb/upload")
async def kb_upload(
    files: list[UploadFile] = File(...),
    title: str = Form(""),
    published_at: str = Form(""),
    category: str = Form(""),
    series: str = Form(""),
    tags: str = Form(""),
    transcribe: bool = Form(True),
):
    """上传文件投喂（HTML/MD/PDF/Word/Excel/PPT/图片/音视频；单次最多 20 个）。"""
    tag_list = _split_tags(tags)
    results: list[dict] = []
    ingest_paths: list[str] = []
    for upload in files[:20]:
        data = await upload.read()
        result = kb_ingest_service.ingest_bytes(
            data,
            name=upload.filename or "",
            mime=upload.content_type or "",
            title=title,
            published_at=published_at,
            source="upload",
            category=category,
            series=series,
            tags=tag_list,
            transcribe=bool(transcribe),
        )
        results.append({"name": upload.filename or "", **result})
        if result.get("ok"):
            path = (result.get("document") or {}).get("path")
            if path:
                ingest_paths.append(path)
    ok = sum(1 for item in results if item.get("ok"))
    # 一批文件入库后统一触发（每篇 enrich+classify，整批最多补一篇 Wiki）。
    kb_on_ingest.schedule(ingest_paths)
    return {"ok": ok > 0, "imported": ok, "failed": len(results) - ok, "items": results}


@router.get("/kb/doc/{uid}")
def kb_doc(uid: str):
    """按 uid 取一条 DB 型文档详情（与 /kb/report 返回同构）。"""
    item = kb_store.get_document((uid or "").strip())
    if item is None:
        return _error(404, "文档不存在")
    return {"item": item}


def _content_disposition(disposition: str, filename: str) -> str:
    """生成同时兼容中文与老客户端的 Content-Disposition（RFC 6266）。"""
    from urllib.parse import quote

    raw = re.sub(r"[\x00-\x1f\x7f]", "", str(filename or "")).strip()
    raw = raw.replace("\\", "_").replace("/", "_") or "download"
    ascii_name = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("_") or "download"
    if not ascii_name.lower().endswith((".html", ".htm", ".md", ".txt", ".pdf", ".png", ".jpg", ".jpeg",
                                        ".gif", ".webp", ".svg", ".mp4", ".mp3", ".zip", ".json")):
        ascii_name += ".bin"
    return f"{disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(raw)}"


_SCRIPT_RE = re.compile(r"(?is)<script\b[^>]*>.*?</script\s*>|<script\b[^>]*/>")
_HANDLER_RE = re.compile(r"""(?is)\s+on[a-z]+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""")


def _strip_scripts(data: bytes) -> bytes:
    """去掉 HTML 里的脚本与内联事件处理器（只用于文档查看器的 inline 展示）。"""
    try:
        text = data.decode("utf-8", "replace")
    except Exception:
        return data
    text = _SCRIPT_RE.sub("", text)
    text = _HANDLER_RE.sub("", text)
    return text.encode("utf-8")


@router.get("/kb/blob/{sha}")
def kb_blob_file(sha: str, download: int = 0, inline: int = 0, name: str = ""):
    """按 sha 取 blob 原始字节（私有：走同一套 DSH 鉴权与代理）。"""
    meta = kb_blob.meta((sha or "").strip())
    if not meta:
        return _error(404, "blob 不存在")
    data = kb_blob.get(sha)
    if data is None:
        return _error(404, "blob 不可读（本地与 COS 都没有）")
    mime = meta.get("mime") or "application/octet-stream"
    # 能内联渲染的类型：媒体 + 文本。text/html 已经在下面套了 CSP sandbox（禁脚本），
    # 所以 inline 是安全的；旧值漏了文本类型，导致「查看原文」的 iframe 收到
    # Content-Disposition: attachment 而白屏。
    inline_types = (
        "image/", "audio/", "video/", "application/pdf",
        "text/html", "text/plain", "text/markdown",
    )
    inline_ok = mime.startswith(inline_types) or mime in ("application/xhtml+xml",)
    disposition = "inline" if (inline_ok and not download) else "attachment"
    # 文件名可能是中文：HTTP 头只能 latin-1，必须走 RFC 6266 的 filename*。
    # 旧版直接把中文塞进 filename="…"，Starlette 编码时抛 UnicodeEncodeError → 500。
    headers = {
        "Content-Disposition": _content_disposition(disposition, name or meta.get("name") or sha[:12]),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=3600",
    }
    if mime.startswith("text/html"):
        # 原文可能是剪藏来的网页：沙箱化，禁脚本，避免在知识库同源里执行。
        headers["Content-Security-Policy"] = "sandbox; script-src 'none'; object-src 'none'"
        if inline:
            # 文档查看器用 inline=1：先把 <script> 与 on* 内联处理器摘掉再返回。
            # 这样浏览器根本不会去执行、也就不会在控制台打「Blocked script execution」，
            # CSP 仍然保留作为第二道防线。
            data = _strip_scripts(data)
    return Response(content=data, media_type=mime, headers=headers)


@router.get("/kb/ingest/stats")
def kb_ingest_stats() -> dict:
    return {"blob": kb_blob.stats(), "documents": kb_store.doc_stats()}
