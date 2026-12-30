"""Wiki 文章页的 HTML 片段构造。

从 `routes/wiki.py` 里 224 行的 `wiki_article_html()` 抽出来的一层：这里只做
「数据结构 → HTML 片段」的纯转换，不查库、不写库、不带路由。好处是每个块
都能单独测，路由函数只剩编排（取数、组合、返回）。

约定：所有插值都过 `html_lib.escape`；`prefix` 是站点前缀（如 `/kb`）。
"""

from __future__ import annotations

import html as html_lib
import json
import re

KIND_LABELS = {"topic": "标签主题", "entity": "实体", "answer": "问答归档"}

# 页面尾部这些「列表块」长得一样：<div class="sources"><h2>标题</h2><ol>…</ol></div>
_BLOCK = '<div class="sources"><h2>{title}</h2>{body}</div>'


def block(title: str, rows: list[str], *, ordered: bool = True) -> str:
    """一段带标题的列表；rows 为空时返回空串（调用方不用再判空）。"""
    if not rows:
        return ""
    tag = "ol" if ordered else "ul"
    return _BLOCK.format(title=html_lib.escape(title), body=f'<{tag} style="padding-left:20px">{"".join(rows)}</{tag}>')


def esc(value: object) -> str:
    return html_lib.escape(str(value if value is not None else ""))


def strip_leading_title(markdown: str) -> str:
    """去掉正文开头重复的 `# 标题` 与 `> LLM Wiki …` 元信息行（页面头部已经展示）。"""
    lines = markdown.lstrip().splitlines()
    while lines and lines[0].startswith("# "):
        lines.pop(0)
        while lines and not lines[0].strip():
            lines.pop(0)
    if lines and lines[0].startswith("> LLM Wiki"):
        lines.pop(0)
        while lines and not lines[0].strip():
            lines.pop(0)
    return "\n".join(lines)


def _cite_html(number: str, anchor: dict | None, prefix: str, q: str = "") -> str:
    attrs = ""
    if anchor and anchor.get("path"):
        href = f"{prefix}/trace?path={esc(anchor['path'])}&ord={int(anchor.get('ord') or 0)}"
        title = "跳到原文这一块"
        attrs = (
            f' data-kb-source data-path="{esc(anchor["path"])}"'
            f' data-ord="{int(anchor.get("ord") or 0)}"'
        )
    else:
        href = f"#src-{number}"
        title = "查看来源片段"
    if q:
        attrs += f' data-q="{esc(q)}"'
    return f'<sup class="cite"><a href="{href}" title="{title}"{attrs}>[{number}]</a></sup>'


def cite_sup(number: str, anchors: dict, prefix: str, q: str = "") -> str:
    """`[n]` → 上标链接：有块锚点就跳到追溯页原文块，否则退回页尾来源列表。

    同时带 data-kb-source 属性：主站/子页的共享来源抽屉会拦截点击，展示原文片段；
    保留 href 让无 JS 环境仍能跳到追溯页或页尾来源。
    """
    anchor = anchors.get(number) if isinstance(anchors, dict) else None
    return _cite_html(number, anchor, prefix, q)


def link_citations(body_html: str, anchors: dict, prefix: str, q: str = "") -> str:
    occurrences = anchors.get("_occurrences") if isinstance(anchors, dict) else None
    seen = {"index": 0}

    def repl(match: "re.Match") -> str:
        number = match.group(1)
        index = seen["index"]
        seen["index"] += 1
        anchor = None
        if isinstance(occurrences, list) and index < len(occurrences):
            item = occurrences[index]
            if isinstance(item, dict):
                anchor = item
        if anchor is None and isinstance(anchors, dict):
            anchor = anchors.get(number)
        return _cite_html(number, anchor, prefix, q)

    return re.sub(r"\[(\d+)\]", repl, body_html)


def add_section_cite_counts(body_html: str) -> str:
    """每节标题后标注「引用 k 篇来源」——用支撑数当置信度的粗略替代。"""

    def repl(match: "re.Match") -> str:
        inner = match.group(0)
        section_html = match.group(2)
        numbers = {int(n) for n in re.findall(r'<sup class="cite"><a href="#src-(\d+)"', section_html)}
        if not numbers:
            return inner
        return inner.replace("</h2>", f'<span class="sec-cite"> · 引用 {len(numbers)} 篇来源</span></h2>')

    return re.sub(r"<h2>(.*?)</h2>((?:(?!<h2>).)*)", repl, body_html, flags=re.S)


def add_section_anchors(body_html: str) -> tuple[str, list[tuple[str, str]]]:
    """给 H2 生成锚点 id 并抽出目录。返回 (body, [(id, 标题)])。"""
    toc: list[tuple[str, str]] = []

    def repl(match: "re.Match") -> str:
        sid = f"sec-{len(toc) + 1}"
        label = re.sub(r'<span class="sec-cite">.*?</span>', "", match.group(1))
        label = re.sub(r"<[^>]+>", "", label).strip()
        toc.append((sid, label))
        return f'<h2 id="{sid}">{match.group(1)}</h2>'

    return re.sub(r"<h2>(.*?)</h2>", repl, body_html, flags=re.S), toc


def toc_html(toc: list[tuple[str, str]]) -> str:
    """只有两节以上才值得显示目录。"""
    if len(toc) < 2:
        return ""
    items = "".join(f'<li><a href="#{sid}">{esc(label)}</a></li>' for sid, label in toc)
    return f'<nav class="toc" aria-label="文章目录"><span class="toc-title">目录</span><ol>{items}</ol></nav>'


READBAR = (
    '<div class="readbar" aria-hidden="true"><i id="readbar-i"></i></div>'
    "<script>(function(){var bar=document.getElementById('readbar-i');if(!bar)return;"
    "function up(){var h=document.documentElement;var max=(h.scrollHeight-h.clientHeight)||1;"
    "var p=Math.min(1,Math.max(0,((window.scrollY||h.scrollTop||0))/max));"
    "bar.style.width=(p*100).toFixed(1)+'%';}"
    "window.addEventListener('scroll',up,{passive:true});window.addEventListener('resize',up);up();})();</script>"
)


def meta_bits(article: dict, *, quality: float, retention: float, generated: str, viewing: dict | None) -> list[str]:
    kind_label = KIND_LABELS.get(article["kind"], article["kind"])
    bits = [
        f'{esc(kind_label)}「{esc(article["subject"])}」',
        f'{article["source_count"]} 篇来源',
        f'质量 <b title="引用覆盖 / 引用可映射 / 来源深度 / 篇幅 的加权分">{quality:.2f}</b>',
        f'留存 {retention:.2f}',
        f'{int(article.get("views") or 0)} 次阅读',
        f'模型 {esc(article.get("model") or "")}',
        generated,
    ]
    if article.get("state") != "live":
        bits.insert(0, '<span class="warn">（来源已变化，建议重新生成）</span>')
    if viewing:
        bits.append(f'<span class="warn">正在查看历史版本 {esc(viewing["archived_at"][:16].replace("T", " "))}</span>')
    return bits


def header_html(article: dict, bits: list[str], prefix: str, *, viewing: dict | None,
                preview: bool = False, graph_href: str = "") -> str:
    slug = esc(article["slug"])
    actions = []
    if graph_href:
        actions.append(f'<a class="btn" href="{esc(graph_href)}">查看关联图谱</a>')
    if viewing:
        actions.append(f'<a class="btn" href="{prefix}/wiki/{slug}">回到最新版</a>')
    if preview:
        actions.append(f'<a class="btn" href="{prefix}/wiki/{slug}">打开全文 →</a>')
    else:
        actions.append(f'<button type="button" onclick="gen(\'{slug}\', this)">重新生成</button>')
    summary = article.get("overview") or ""
    summary_html = f'<p class="wr-summary">{esc(summary)}</p>' if summary else ""
    return (
        '<header class="wiki-reader-head">'
        '<div class="wr-main">'
        f'<div class="nav">{" · ".join(bits)}</div>'
        f'<h1>{esc(article["title"])}</h1>'
        f'{summary_html}'
        '</div>'
        f'<div class="actions">{"".join(actions)}</div>'
        '</header>'
    )

def sources_rows(sources: list[dict], prefix: str, q: str = "") -> list[str]:
    q_attr = f' data-q="{esc(q)}"' if q else ""
    return [
        f'<li id="src-{src["n"]}" data-kb-source data-path="{esc(src["path"])}"{q_attr}>'
        f'{src["n"]}. '
        f'<a href="{prefix}/{esc(src["url"])}" data-kb-source data-path="{esc(src["path"])}"{q_attr}>'
        f'{esc(src["title"])}</a> '
        f'<span style="opacity:.7">（{esc(src["path"])}）</span></li>'
        for src in sources
    ]


def related_rows(related: list[dict], prefix: str) -> list[str]:
    return [
        f'<li><a href="{prefix}/{esc(item["url"])}">{esc(item["title"])}</a>'
        f' <span style="opacity:.7">（共享 {item["shared"]} 篇来源）</span></li>'
        for item in related
    ]


def timeline_rows(timeline: list[dict], prefix: str) -> list[str]:
    return [
        f'<li><span style="opacity:.7">{esc(src["date"])}</span> · '
        f'<a href="{prefix}/{esc(src["url"])}">{esc(src["title"])}</a></li>'
        for src in timeline
    ]


def backlink_rows(backlinks: list[dict], prefix: str) -> list[str]:
    return [
        f'<li><a href="{prefix}/wiki/{esc(item["slug"])}">{esc(item["title"])}</a></li>'
        for item in backlinks
    ]


def history_rows(versions: list[dict], slug: str, prefix: str) -> list[str]:
    return [
        f'<li><a href="{prefix}/wiki/{esc(slug)}?v={item["id"]}">'
        f'{esc((item["archived_at"] or "")[:16].replace("T", " "))}</a> · '
        f'{item["source_count"]} 篇来源 · 质量 {float(item["quality"] or 0):.2f} · '
        f'<button class="linkbtn" onclick="restore(\'{esc(slug)}\', {item["id"]})">回滚到此版</button></li>'
        for item in versions[:5]
    ]


def relation_rows(outgoing: list[dict], incoming: list[dict], labels: dict, prefix: str) -> list[str]:
    rows = []
    for rel in outgoing:
        label = labels.get(rel["kind"], rel["kind"])
        title = rel.get("target_title") or rel["target_slug"]
        evidence = f' <span style="opacity:.7">—— {esc(rel["evidence"])}</span>' if rel["evidence"] else ""
        rows.append(
            f'<li><b>{esc(label)}</b> '
            f'<a href="{prefix}/wiki/{esc(rel["target_slug"])}">{esc(title)}</a>{evidence}</li>'
        )
    for rel in incoming:
        label = labels.get(rel["kind"], rel["kind"])
        title = rel.get("source_title") or rel["source_slug"]
        rows.append(
            f'<li><span style="opacity:.7">被</span> '
            f'<a href="{prefix}/wiki/{esc(rel["source_slug"])}">{esc(title)}</a> '
            f'<span style="opacity:.7">{esc(label)}</span></li>'
        )
    return rows


def entity_attr_html(article: dict, *, rank: float, retention: float, quality: float) -> str:
    if article["kind"] != "entity":
        return ""
    return _BLOCK.format(
        title="实体属性",
        body='<ul style="padding-left:20px">'
        f'<li>名称：{esc(article["subject"])}</li>'
        f'<li>提及报告：{article["source_count"]} 篇</li>'
        f'<li>综合排序分：{rank:.2f}（留存 {retention:.2f} × 质量 {quality:.2f}）</li>'
        "</ul>",
    )


def decode_anchors(raw: str) -> dict:
    try:
        value = json.loads(raw or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def decode_changes(raw: str) -> list:
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        return []
    return value if isinstance(value, list) else []
