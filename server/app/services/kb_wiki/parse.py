"""dsh-kb 的 LLM Wiki：把模型输出解析成文章结构（小节、要点、交叉链接）。"""

from __future__ import annotations

import re

from .errors import WikiError
from .relations import normalize_relations


_LINK = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")


def normalize_links(body_md: str, catalog: list[dict], self_slug: str) -> tuple[str, list[str]]:
    """把正文里的 [[slug]] / [[slug|文字]] 规范成 [[wiki:slug|文字]]，返回用到的 slug。

    模型可能写裸 slug，也可能写 wiki: 前缀；认不出来的（不在目录里）退化成纯文本，
    避免渲染出死链。
    """
    titles = {item["slug"]: item["title"] for item in catalog}
    used: list[str] = []

    def repl(match: re.Match) -> str:
        target = match.group(1).strip()
        label = (match.group(2) or "").strip()
        slug = target[len("wiki:"):] if target.startswith("wiki:") else target
        if slug == self_slug or slug not in titles:
            return label or target
        if slug not in used:
            used.append(slug)
        # 链接文字一律用目录里的标题：模型给的 label 经常和目标页标题对不上
        return f"[[wiki:{slug}|{titles[slug]}]]"

    return _LINK.sub(repl, body_md), used


def _parse_article(candidate: dict, payload: dict, model: str, now: str) -> dict:
    title = str(payload.get("title") or "").strip() or candidate["subject"]
    overview = str(payload.get("overview") or "").strip()
    sections = []
    for item in (payload.get("sections") or []) if isinstance(payload.get("sections") or [], list) else []:
        if not isinstance(item, dict):
            continue
        heading = str(item.get("heading") or "").strip()
        body = str(item.get("body") or "").strip()
        if heading and body:
            sections.append({"heading": heading[:80], "body": body})
    takeaways = [
        str(item).strip()
        for item in (payload.get("takeaways") or [])
        if str(item).strip()
    ][:6]
    changes = [
        str(item).strip()
        for item in (payload.get("changes") or [])
        if str(item).strip()
    ][:4] if isinstance(payload.get("changes") or [], list) else []
    if not overview and not sections:
        raise WikiError("模型输出缺少 overview 与 sections")

    meta = (
        f"> LLM Wiki · {'标签主题' if candidate['kind'] == 'topic' else '实体'}"
        f"「{candidate['subject']}」 · {len(sections)} 节 · 模型 {model or '未知'} · {now[:10]}"
    )
    parts = [f"# {title}", "", meta, "", overview]
    for section in sections:
        parts += ["", f"## {section['heading']}", "", section["body"]]
    if takeaways:
        parts += ["", "## 关键结论", ""]
        parts += [f"- {item}" for item in takeaways]
    body_md = "\n".join(parts).strip() + "\n"
    def _extras(key: str):
        value = payload.get(key) or []
        return value if isinstance(value, list) else []

    return {
        "title": title[:120],
        "overview": overview[:2000],
        "body_md": body_md,
        "sections": sections,
        "takeaways": takeaways,
        "changes": changes,
        "facts": _extras("facts"),
        "questions": _extras("questions"),
        "conflicts": _extras("conflicts"),
    }


def _parse_sections(body_md: str) -> list[dict]:
    """把正文按 ## 切成小节（含标题与正文）。"""
    parts = re.split(r"\n## ", body_md or "")
    if len(parts) <= 1:
        return []
    out = []
    for part in parts[1:]:
        lines = part.split("\n", 1)
        heading = lines[0].strip()
        text = (lines[1] if len(lines) > 1 else "").strip()
        if heading:
            out.append({"heading": heading, "body": text})
    return out


def _section_sources(body: str, source_count: int) -> set[int]:
    return {int(n) for n in re.findall(r"\[(\d+)\]", body or "") if 1 <= int(n) <= source_count}
