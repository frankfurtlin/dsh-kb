"""入库即触发一次 AI 处理（替代按时间轮询的后台 worker）。

规则（2026-12-03，用户定）：
- **不做任何定时/周期轮询**；
- 只有新文档成功入库（`create_document` 之后）才排队一次：
  enrich（摘要/要点/实体/标签）→ classify（分类）；
- 一批入库处理完后最多补写 **一篇** Wiki（`KB_WIKI_ON_INGEST=0` 可关）；
- 用户手动触发的 `/kb/enrich`、`/kb/classify`、`/api/wiki/*` 与本模块互不影响。

实现：进程内一个 daemon 线程 + FIFO 队列，串行处理（并发 1）。
线程只在第一次有任务时创建，队列空了就阻塞等待，不产生任何空转请求。
"""

from __future__ import annotations

import logging
import queue
import threading

from app import config
from app.services import kb_ai, kb_classify, kb_enrich

logger = logging.getLogger("dsh-kb.on-ingest")

_queue: "queue.Queue[str]" = queue.Queue()
_wiki_dirty = threading.Event()
_worker_lock = threading.Lock()
_worker: threading.Thread | None = None


def enabled() -> bool:
    """入库自动处理是否可用（开关 + AI 桥已配置）。"""
    return bool(config.AI_ON_INGEST) and kb_ai.is_configured()


def schedule(paths) -> int:
    """把新入库的路径排进队列；返回实际入队的条数（0 表示没触发）。"""
    if not enabled():
        return 0
    added = 0
    for path in paths or []:
        text = str(path or "").strip()
        if not text:
            continue
        _queue.put(text)
        added += 1
    if added:
        _wiki_dirty.set()
        _ensure_worker()
    return added


def pending() -> int:
    """队列里还没处理的条数（诊断用）。"""
    return _queue.qsize()


def idle() -> bool:
    """队列与当前批次（含补写 Wiki）都处理完才为真（测试等待收尾用）。"""
    return _queue.unfinished_tasks == 0


def _ensure_worker() -> None:
    global _worker
    with _worker_lock:
        if _worker is not None and _worker.is_alive():
            return
        _worker = threading.Thread(target=_run, name="kb-on-ingest", daemon=True)
        _worker.start()
        logger.info("入库 AI 处理线程已启动（事件驱动，非轮询）")


def _run() -> None:
    while True:
        path = _queue.get()
        try:
            _process_one(path)
        except Exception:  # noqa: BLE001 - 后台线程不能把服务带崩
            logger.warning("入库 AI 处理失败：%s", path, exc_info=True)
        try:
            if _queue.empty() and _wiki_dirty.is_set():
                _wiki_dirty.clear()
                _maybe_wiki()
        finally:
            # task_done 放在补写 Wiki 之后：没做完的批次在 unfinished_tasks 里可见，
            # 等待方（测试 / 收尾）不会在 Wiki 还没跑完时误以为已空闲。
            _queue.task_done()


def _process_one(path: str) -> None:
    info = kb_ai.status()
    if not info.get("available"):
        logger.info("入库 AI 跳过（模型不可用）：%s", path)
        return
    enriched = kb_enrich.enrich_report(path)
    if enriched.get("ok") and not enriched.get("skipped"):
        logger.info("入库自动摘要完成：%s", path)
    classified = kb_classify.classify_report(path)
    if classified.get("ok") and not classified.get("skipped"):
        logger.info("入库自动分类完成：%s", path)


def _maybe_wiki() -> None:
    if not config.WIKI_ON_INGEST or not kb_ai.is_configured():
        return
    try:
        # 延迟导入：kb_wiki 依赖较重，且只在真有入库时才需要。
        from app.services import kb_wiki

        result = kb_wiki.build_pending(limit=1)
        logger.info("入库后补写一篇 Wiki：%s", result.get("slug") or result.get("ok"))
    except Exception:  # noqa: BLE001 - Wiki 失败不影响入库主流程
        logger.warning("入库后 Wiki 补写失败", exc_info=True)
