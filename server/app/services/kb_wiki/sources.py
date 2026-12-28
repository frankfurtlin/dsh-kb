"""来源原文节选：优先用块索引里的报告原文块，而不是 900 字 AI 摘要。

报告原文在 `block` 表里按小节/段落/表格行切好；这里按当前主题挑相关块，
保留原顺序，拼到预算以内。没有块索引时退回摘要/正文，诊断信息尽量不抛错。
"""

from __future__ import annotations

from app import config
from app.services import kb_block, kb_store, text_match


def _report_row(path: str):
    try:
        return kb_store.get_row(path)
    except Exception:  # noqa: BLE001 - 来源读取失败不应该毁掉整次编译
        return None


def source_text(path: str, query: str = "", budget: int | None = None) -> str:
    """取一篇来源报告与 query 相关的原文节选（默认预算 WIKI_SOURCE_CHARS）。"""
    limit = max(200, int(budget or config.WIKI_SOURCE_CHARS))
    row = _report_row(path)
    summary = ""
    if row is not None:
        keys = row.keys()
        summary = str(
            (row["summary_ai"] if "summary_ai" in keys else "")
            or (row["summary"] if "summary" in keys else "")
            or ""
        ).strip()

    parts: list[str] = []
    used = 0
    if summary:
        head = summary[:400]
        parts.append(f"【摘要】{head}")
        used += len(head) + 4

    try:
        blocks = kb_block.blocks_for(path)
    except Exception:  # noqa: BLE001
        blocks = []

    if blocks:
        tokens = text_match.terms(query) if query else []
        ranked = list(blocks)
        if tokens:
            ranked.sort(
                key=lambda b: (
                    -text_match.score(f"{b.get('heading', '')} {b.get('text', '')}", tokens),
                    int(b.get("ord") or 0),
                )
            )
        selected: list[tuple[int, str]] = []
        remaining = max(200, limit - used)
        picked = 0
        for block in ranked:
            if picked >= 8:
                break
            heading = str(block.get("heading") or "").strip()
            text = str(block.get("text") or "").strip()
            if not text:
                continue
            chunk = (f"{heading}: " if heading else "") + text
            if selected and len(chunk) > remaining:
                continue
            if not selected and len(chunk) > remaining:
                chunk = chunk[:remaining]
            selected.append((int(block.get("ord") or 0), chunk))
            remaining -= len(chunk)
            picked += 1
            if remaining <= 0:
                break
        if selected:
            selected.sort(key=lambda item: item[0])
            parts.append("\n".join(chunk for _, chunk in selected))
            return "\n".join(parts)[:limit]

    # 没有块索引：退回摘要 + 正文
    body = ""
    if row is not None and "body" in row.keys():
        body = str(row["body"] or "").strip()
    tail = (body or summary)[: max(0, limit - used)]
    if tail:
        parts.append(tail)
    return "\n".join(parts)[:limit]


def source_excerpts(sources: list[dict], query: str = "", budget: int | None = None) -> list[dict]:
    """给来源列表补上 `text`（不修改入参），供 prompt / 回验 / 笔记共用。"""
    out = []
    for item in sources or []:
        copied = dict(item)
        if not copied.get("text"):
            copied["text"] = source_text(
                str(copied.get("path") or ""),
                query or str(copied.get("subject") or ""),
                budget,
            )
        out.append(copied)
    return out
