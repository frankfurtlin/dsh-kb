"""导出：把整个知识库打成 Markdown 包。

数据现在只活在 SQLite + 私有 blob 里，离开这台机器就带不走——「可迁移」是长期保险，
所以导出要能一键完成：每篇一份 .md（frontmatter + 摘要 + 要点 + 正文）+ 一个索引页。
"""

from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime

from app.services import kb_store

_BAD_NAME = re.compile(r'[\\/:*?"<>|\s]+')


def _safe_name(text: str, limit: int = 60) -> str:
    name = _BAD_NAME.sub("-", str(text or "").strip()).strip("-")
    return (name or "untitled")[:limit]


def _one_markdown(item: dict) -> str:
    lines = ["---"]
    lines.append(f"title: {item.get('title') or ''}")
    lines.append(f"date: {item.get('date') or ''}")
    lines.append(f"category: {item.get('category') or ''}")
    if item.get("series"):
        lines.append(f"series: {item['series']}")
    if item.get("channel"):
        lines.append(f"channel: {item['channel']}")
    tags = item.get("tags") or []
    if tags:
        lines.append("tags: [" + ", ".join(str(tag) for tag in tags) + "]")
    lines.append(f"source_path: {item.get('path') or ''}")
    lines.append("---")
    lines.append("")
    summary = (item.get("summary_ai") or item.get("summary") or "").strip()
    if summary:
        lines += ["## 摘要", "", summary, ""]
    points = item.get("key_points") or []
    if points:
        lines += ["## 要点", ""] + [f"- {point}" for point in points] + [""]
    body = (item.get("body") or "").strip()
    if body:
        lines += ["## 正文", "", body, ""]
    return "\n".join(lines)


def build_markdown_zip(category: str = "", channel: str = "") -> tuple[bytes, dict]:
    """打包成 zip（内存里完成，几十 MB 量级）。"""
    items, total = kb_store.list_reports(limit=0, category=category, channel=channel)
    buffer = io.BytesIO()
    index = ["# 知识库导出", "", f"导出时间：{datetime.now().isoformat(timespec='seconds')}", "", f"共 {total} 篇", ""]
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        used: dict[str, int] = {}
        for item in items:
            stem = f"{item.get('date') or 'undated'}-{_safe_name(item.get('title'))}"
            count = used.get(stem, 0)
            used[stem] = count + 1
            name = stem + (f"-{count + 1}" if count else "") + ".md"
            archive.writestr(name, _one_markdown(item))
            index.append(f"- [{item.get('title') or name}]({name}) — {item.get('date') or ''}")
        archive.writestr("README.md", "\n".join(index) + "\n")
    return buffer.getvalue(), {"count": total, "bytes": buffer.tell()}
