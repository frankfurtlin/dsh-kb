"""dsh-kb 的裁剪版 FastAPI 应用（知识库报告浏览服务）。

同一套路由注册两遍，供两种访问方式复用同一份实现：

- 直连后端（`http://127.0.0.1:8916/`）：`/`、`/api/kb`、`/static/*`、`/reports/*`
- DSH 反代 / iframe（`/kb/`）：`/kb/`、`/kb/api/kb`、`/kb/static/*`、`/kb/reports/*`

这样 `lib/index.js` 的 `/kb` 反代可以原样转发 `req.url`（不剥前缀），而验收脚本
直连 8916 时用 `/kb/` 打开页面就等于复现 iframe 内的相对路径环境。

启动（在 server/ 目录下）：

    /usr/bin/python3.11 -m uvicorn app.main:app --host 127.0.0.1 --port 8816
"""

from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import config
from app.api.routes import kb as kb_routes
from app.api.routes import pages as page_routes
from app.api.routes import public_site as public_routes
from app.api.routes import graph as graph_routes
from app.api.routes import wiki as wiki_routes
from app.api.routes import reports as report_routes
from app.api.routes import trace as trace_routes
from app.config import ROUTE_PREFIX, STATIC_DIR
from app.services import (
    kb_ai,
    kb_blob,
    kb_block,
    kb_classify,
    kb_embed,
    kb_enrich,
    kb_graph,
    kb_search,
    kb_store,
    kb_wiki,
)

logger = logging.getLogger("dsh-kb")
# 服务自己的日志默认只到 WARNING，导致 wiki 自维护、批处理进度这些 INFO 全部看不到。
# 统一配一次（uvicorn 的 access log 走它自己的 logger，不受影响）。
if not logging.getLogger().handlers:
    logging.basicConfig(
        level=(os.environ.get("KB_LOG_LEVEL") or "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _enrich_worker(stop_event: threading.Event) -> None:
    """低频后台补全 AI sidecar：每轮取一小批 pending，失败自动记录并跳过。"""
    while not stop_event.wait(config.AI_INTERVAL):
        if not kb_ai.guard():
            continue
        try:
            result = kb_enrich.enrich_pending(limit=config.AI_BATCH)
            if result.get("enriched") or result.get("failed"):
                logger.info(
                    "AI sidecar：enriched=%s failed=%s remaining=%s",
                    result.get("enriched"),
                    result.get("failed"),
                    result.get("remaining"),
                )
        except Exception:  # 后台线程不能把服务带崩
            logger.warning("AI sidecar 后台补全异常", exc_info=True)


def _classify_worker(stop_event: threading.Event) -> None:
    """低频后台补分类：每轮取一小批 pending，失败记录后跳过，下一轮重试。"""
    while not stop_event.wait(config.CLASSIFY_INTERVAL):
        if not kb_ai.guard():
            continue
        try:
            result = kb_classify.classify_pending(limit=config.CLASSIFY_BATCH)
            if result.get("ok") and (result.get("classified") or result.get("failed")):
                logger.info(
                    "AI 分类：本批 %s 篇，失败 %s，剩余 %s",
                    result.get("classified"),
                    result.get("failed"),
                    result.get("remaining"),
                )
        except Exception as exc:  # 后台线程不因单次失败退出
            logger.warning("AI 分类批次失败：%s", exc)


def _wiki_worker(stop_event: threading.Event) -> None:
    """低频后台补写 LLM Wiki 文章：每轮最多 WIKI_BATCH 篇，hash 命中跳过。"""
    while not stop_event.wait(config.WIKI_INTERVAL):
        if not kb_ai.guard():
            continue
        try:
            result = kb_wiki.build_pending(limit=config.WIKI_BATCH)
            generated = result.get("generated") or []
            if generated or result.get("failed"):
                logger.info(
                    "LLM Wiki：本批生成 %s 篇，跳过 %s，失败 %s",
                    len(generated),
                    result.get("skipped"),
                    len(result.get("failed") or []),
                )
        except Exception as exc:  # 后台线程不因单次失败退出
            logger.warning("LLM Wiki 批次失败：%s", exc)


def _sync_worker(stop_event: threading.Event) -> None:
    """低频增量同步索引。

    以前每个列表/树请求都先 sync() 一次（读接口带写副作用），并发一高就是排队；
    改成由这个线程定时扫，读接口只读，手动「重新扫描」仍走 ?refresh=1。
    """
    while not stop_event.wait(config.SYNC_INTERVAL):
        try:
            stats = kb_store.sync()
            if stats.get("indexed") or stats.get("removed"):
                logger.info(
                    "索引同步：新增/更新 %s 篇，移除 %s 篇", stats.get("indexed"), stats.get("removed")
                )
        except Exception:  # 后台线程不能把服务带崩
            logger.warning("索引同步线程异常", exc_info=True)


def _trace_worker(stop_event: threading.Event) -> None:
    """低频给新投喂的文档补块索引（解析原文 HTML，不加载模型）。"""
    while not stop_event.wait(config.TRACE_INTERVAL):
        try:
            result = kb_block.backfill(limit=config.TRACE_BATCH)
            if result.get("built") or result.get("failed"):
                logger.info(
                    "块索引：新建 %s 篇（%s 块），失败 %s，剩余 %s",
                    result.get("built"), result.get("blocks"), result.get("failed"), result.get("remaining"),
                )
        except Exception:  # 后台线程不能把服务带崩
            logger.warning("块索引后台任务异常", exc_info=True)


def _embed_worker(stop_event: threading.Event) -> None:
    """补齐向量：报告 → 图谱节点 → Wiki 文章 → 块。

    常驻线程：补完之后**不退出**，而是转成低频巡检——否则新投喂的文档永远等不到向量
    （旧版这里直接 return，实测新文档的块一直卡在 pending）。
    """
    model = config.EMBED_MODEL
    idle = False
    while not stop_event.is_set():
        try:
            stats = kb_store.embed_stats(model)
            nodes = kb_store.node_embed_stats(model)
            articles = kb_store.article_embed_stats(model)
            blocks = kb_block.block_embed_stats(model)
            pending = stats["pending"] + nodes["pending"] + articles["pending"] + blocks["pending"]
            if pending <= 0:
                if not idle:
                    logger.info(
                        "向量索引已完整：报告 %s/%s，图谱节点 %s/%s，Wiki 文章 %s/%s，块 %s/%s（转低频巡检）",
                        stats["embedded"], stats["total"], nodes["embedded"], nodes["total"],
                        articles["embedded"], articles["total"], blocks["embedded"], blocks["total"],
                    )
                    idle = True
                stop_event.wait(config.EMBED_IDLE_INTERVAL)
                continue
            idle = False
            if stats["pending"] > 0:
                result = kb_search.build_pending(config.EMBED_BATCH)
            elif nodes["pending"] > 0:
                result = kb_search.build_pending_nodes(config.EMBED_BATCH)
            elif articles["pending"] > 0:
                result = kb_search.build_pending_articles(config.EMBED_BATCH)
            else:
                result = kb_block.embed_pending(config.BLOCK_EMBED_BATCH)
            if not result.get("ok") or not result.get("embedded"):
                logger.warning("向量补齐未产生进展：%s", result)
                stop_event.wait(config.EMBED_IDLE_INTERVAL)
                continue
        except Exception:  # 后台线程不能把服务带崩
            logger.warning("向量补齐异常", exc_info=True)
            stop_event.wait(config.EMBED_IDLE_INTERVAL)
            continue
        stop_event.wait(config.EMBED_INTERVAL)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # 一次性迁移（分类轴拆分的 v0.19 迁移挂在这里，不再塞进每次 _connect）。
    try:
        kb_store.migrate()
    except Exception:  # 迁移失败不该拦住服务启动，但要留日志
        logger.warning("索引迁移失败", exc_info=True)
    # 启动时增量同步一次索引（首次会读全部报告，之后只读变化的文件）。
    kb_store.sync()
    # P10/P12：按内容 hash 增量重编图谱节点与共现边（hash 命中的节点直接跳过写盘）。
    try:
        summary = kb_graph.build()
        logger.info("Wiki 编译完成：%s 页（写 %s / 跳过 %s）", summary.get("pages"),
                    summary.get("written"), summary.get("skipped"))
    except Exception:  # 编译失败不影响检索与浏览
        logger.warning("Wiki 编译失败", exc_info=True)
    # wiki 自维护：复位被杀进程留下的 running 作业、清理作业表、重建磁盘目录（清孤儿文件）。
    try:
        kb_wiki.maintenance()
    except Exception:  # 自维护失败不影响主流程
        logger.warning("wiki 自维护失败", exc_info=True)
    stop_event = threading.Event()
    worker = None
    workers: list[threading.Thread] = []
    if config.AI_AUTO and kb_ai.is_configured():
        worker = threading.Thread(target=_enrich_worker, args=(stop_event,), name="kb-enrich", daemon=True)
        worker.start()
        workers.append(worker)
        logger.info("AI sidecar 后台补全已启动（每 %.0fs 处理 %s 篇）", config.AI_INTERVAL, config.AI_BATCH)
    if config.CLASSIFY_AUTO and kb_ai.is_configured():
        classifier = threading.Thread(
            target=_classify_worker, args=(stop_event,), name="kb-classify", daemon=True
        )
        classifier.start()
        workers.append(classifier)
        logger.info(
            "AI 分类后台补全已启动（每 %.0fs 处理 %s 篇）",
            config.CLASSIFY_INTERVAL,
            config.CLASSIFY_BATCH,
        )
    if config.WIKI_AUTO and kb_ai.is_configured():
        wiki_worker = threading.Thread(
            target=_wiki_worker, args=(stop_event,), name="kb-wiki", daemon=True
        )
        wiki_worker.start()
        workers.append(wiki_worker)
        logger.info(
            "LLM Wiki 后台补写已启动（每 %.0fs 最多 %s 篇）", config.WIKI_INTERVAL, config.WIKI_BATCH
        )
    elif not kb_ai.is_configured():
        logger.warning("LLM Wiki 后台补写未启动：AI 未配置")
    # 读路径不再自己 sync：由这个低频线程定期扫一次，读接口保持纯读。
    if config.SYNC_ENABLED:
        sync_worker = threading.Thread(
            target=_sync_worker, args=(stop_event,), name="kb-sync", daemon=True
        )
        sync_worker.start()
        workers.append(sync_worker)
        logger.info("索引同步线程已启动（每 %.0fs 扫一次）", config.SYNC_INTERVAL)
    if config.TRACE_ENABLED:
        trace_worker = threading.Thread(
            target=_trace_worker, args=(stop_event,), name="kb-trace", daemon=True
        )
        trace_worker.start()
        workers.append(trace_worker)
        logger.info("块索引后台补建已启动（每 %.0fs 最多 %s 篇）", config.TRACE_INTERVAL, config.TRACE_BATCH)
    if config.EMBED_ENABLED and kb_embed.available():
        embedder = threading.Thread(target=_embed_worker, args=(stop_event,), name="kb-embed", daemon=True)
        embedder.start()
        workers.append(embedder)
    else:
        logger.warning("向量索引未启用或不可用：%s", kb_embed.status().get("error") or "disabled")
    # v0.9：私有 blob 的 COS 加密镜像后台补传（失败不阻塞投喂）。
    kb_blob.start_worker()
    logger.info("blob 镜像线程已启动（阈值 %.0f MB，COS %s）",
                kb_blob.COS_THRESHOLD / 1048576, "可用" if kb_blob.cos_ready() else "未配置")
    try:
        yield
    finally:
        kb_blob.stop_worker()
        stop_event.set()
        for worker in workers:
            worker.join(timeout=3)


app = FastAPI(
    title="dsh-kb",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)

# 大响应压缩（kb.js 33KB、报告正文/JSON 列表），跳过小响应。
app.add_middleware(GZipMiddleware, minimum_size=500)


# 慢请求阈值：超过就记一条 warning 日志，给排查「面板卡住」留线索。
SLOW_REQUEST_MS = float(os.environ.get("KB_SLOW_REQUEST_MS", "300"))
http_logger = logging.getLogger("dsh-kb.http")


@app.middleware("http")
async def process_time_header(request: Request, call_next):
    started = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - started) * 1000
    response.headers["X-Process-Time"] = f"{elapsed_ms:.1f}"
    if elapsed_ms >= SLOW_REQUEST_MS:
        http_logger.warning(
            "[slow] %s %s %s %.1fms", request.method, request.url.path, response.status_code, elapsed_ms
        )
    return response


# 静态资源缓存策略：模板里的 URL 带 ?v=<ASSET_VERSION> 指纹，命中长缓存；
# 不带指纹的（直连调试、旧链接）只缓存 5 分钟，避免升级后长期拿到旧 JS/CSS。
_STATIC_PREFIXES = ("/static/", f"{ROUTE_PREFIX}/static/")


@app.middleware("http")
async def static_cache_headers(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if any(path.startswith(prefix) for prefix in _STATIC_PREFIXES):
        if request.query_params.get("v"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "public, max-age=300"
    return response


# 统一错误体：框架自产的 404/405/422 与路由里的 HTTPException 都收敛成
# {"ok": false, "error": "..."}，前端只解析一种形状（老站 errors.register 的做法）。
@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(_request: Request, exc: StarletteHTTPException):
    detail = exc.detail if isinstance(exc.detail, str) and exc.detail else "请求失败"
    return JSONResponse({"ok": False, "error": detail}, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_request: Request, exc: RequestValidationError):
    first = (exc.errors() or [{}])[0]
    where = ".".join(str(part) for part in first.get("loc", ())[1:]) or "参数"
    return JSONResponse(
        {"ok": False, "error": f"参数不合法：{where}"},
        status_code=422,
    )


# 静态资源两份挂载（先于路由注册，避免被前缀路由吞掉）。
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="kb-static-root")
app.mount(f"{ROUTE_PREFIX}/static", StaticFiles(directory=str(STATIC_DIR)), name="kb-static-prefixed")

for prefix in ("", ROUTE_PREFIX):
    app.include_router(page_routes.router, prefix=prefix)
    app.include_router(kb_routes.router, prefix=prefix)
    app.include_router(report_routes.router, prefix=prefix)
    app.include_router(graph_routes.router, prefix=prefix)
    app.include_router(wiki_routes.router, prefix=prefix)
    app.include_router(trace_routes.router, prefix=prefix)

# 公开报告站点：只注册一次（/kb-public/... 绝对路径），不随 ROUTE_PREFIX 复制，
# 因为它由 Caddy 直接访问，不经过 DSH 前缀。
app.include_router(public_routes.router)
