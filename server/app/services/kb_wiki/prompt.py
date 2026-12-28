"""dsh-kb 的 LLM Wiki：给模型的指令与输入组装。"""

from __future__ import annotations

from app import config
from app.services import kb_store
from .candidates import _source_rows

_JSON_ONLY = "直接输出 JSON 本体：不要 ``` 围栏、不要在 JSON 前后写任何解释。"


_SYSTEM = (
    "你是知识库编辑，负责把多篇来源报告综合成一篇中文 Wiki 文章。"
    "只输出 JSON 对象，字段："
    '{"title": "文章标题",'
    ' "overview": "150-250 字的总览，概括这批来源的核心结论",'
    ' "sections": [{"heading": "小节标题", "body": "150-400 字，引用来源处写 [n]"}],'
    ' "takeaways": ["3-5 条关键结论"],'
    ' "changes": ["这次重写相对上一版改了什么，1-3 条；首次生成留空"],'
    ' "facts": [{"claim": "事实/结论", "value": "数值", "unit": "单位", '
    '"basis": "口径/定义", "period": "期间", "source": 1, "as_of": "YYYY-MM-DD"}],'
    ' "questions": ["来源没有回答但读者会问的缺口"],'
    ' "conflicts": [{"topic": "冲突主题", "claim_a": "说法A", "claim_b": "说法B", '
    '"source_a": 1, "source_b": 2, "evidence": "依据"}]}。'
    "要求：只使用给定来源里的事实与数字，不要编造；[n] 必须对应给定来源编号；"
    "小节 2-5 个；语言简洁、面向决策，不要空话。"
    "输入里每个来源给的是报告原文节选（不是摘要），来源原文是唯一事实依据；"
    "同一指标口径或期间不同不要合并；来源之间矛盾时写进 conflicts 并保留双方，不要自行裁决；"
    "来源没有说清的缺口写进 questions；有明确数值/口径/期间的内容抽成 facts 并带上对应 source 编号。"
    + _JSON_ONLY
    + "「已有页面」里的条目可以在正文里用 [[wiki:slug|标题]] 交叉引用，"
    "只在确实相关时引用，最多 4 处。"
    "relations 只能填「已有页面」里的 slug，kind 取 uses / depends_on / contradicts / supersedes / related，"
    "必须有正文依据；没有明确依据就不写，最多 6 条。"
)


def _catalog(exclude_slug: str = "", limit: int = 24) -> list[dict]:
    """已有的其它页面，给模型做交叉引用用（V2：index 是模型导航的入口）。"""
    try:
        items = kb_store.wiki_article_list(limit=60, include_archived=False)["items"]
    except Exception:
        return []
    out = []
    for item in items:
        if item["slug"] == exclude_slug:
            continue
        subject = item["slug"].split("-", 1)[1] if "-" in item["slug"] else item["title"]
        out.append({
            "slug": item["slug"],
            "title": item["title"],
            "subject": subject,
            "kind": item["kind"],
            "overview": (item.get("overview") or "").strip()[:60],
        })
        if len(out) >= limit:
            break
    return out


def _build_prompt(
    candidate: dict,
    sources: list[dict],
    catalog: list[dict] | None = None,
    previous: dict | None = None,
    notes: dict | None = None,
) -> str:
    kind_label = "标签主题" if candidate["kind"] == "topic" else "实体"
    lines = [
        f"主题：{candidate['subject']}",
        f"类型：{kind_label}，共 {len(sources)} 篇来源报告。",
        "",
        "来源列表：",
    ]
    for index, src in enumerate(sources, start=1):
        lines.append(f"[{index}] {src['title']}（{src['date'] or '无日期'} · {src['category']}）")
        if src["text"]:
            lines.append(src["text"].replace("\n", " ")[: config.WIKI_SOURCE_CHARS])
        note = (notes or {}).get(str(src.get("path") or ""))
        if isinstance(note, dict):
            payload = note.get("payload") if isinstance(note.get("payload"), dict) else {}
            summary = str(payload.get("summary") or note.get("summary") or "").strip()
            if summary:
                lines.append(f"来源笔记：{summary[:300]}")
            note_facts = payload.get("facts") or []
            if isinstance(note_facts, list) and note_facts:
                brief = [
                    str(item.get("claim") or item)[:120] if isinstance(item, dict) else str(item)[:120]
                    for item in note_facts[:4]
                ]
                lines.append("来源笔记事实：" + "；".join(brief))
        lines.append("")

    if catalog:
        lines.append("已有页面（可交叉引用，格式 [[wiki:slug|标题]]）：")
        for item in catalog:
            suffix = f" —— {item['overview']}" if item.get("overview") else ""
            lines.append(f"- [[wiki:{item['slug']}|{item['title']}]]{suffix}")
        lines.append("")

    if previous:
        lines += [
            "上一版内容（写于 %s，%s 篇来源）：" % (previous.get("generated_at", "")[:10] or "未知", previous.get("source_count", 0)),
            (previous.get("body_md") or "")[:2500],
            "",
            "这次是增量重写：保留上一版里仍然成立的结论，只补充/修正新来源带来的信息，",
            "并在 changes 里用 1-3 条说明改了什么（不要整篇推翻重来）。",
        ]
    return "\n".join(lines)


_OUTLINE_SYSTEM = (
    "你是知识库编辑。只输出 JSON："
    '{"title": "标题", "overview": "150-250 字总览", '
    '"sections": [{"heading": "小节标题", "sources": [1,2]}], '
    '"takeaways": ["3-5 条结论"]}。'
    "sections 2-5 个；每个小节必须标注它依赖的来源编号（来源列表里的 [n]）。"
    + _JSON_ONLY
)


_SECTION_SYSTEM = (
    "你是知识库编辑，只写一个小节的正文。只输出 JSON："
    '{"body": "150-400 字，事实后写 [n]"}。'
    "只使用给定来源，不要编造；不要写标题。" + _JSON_ONLY
)
