"""dsh-kb 的 LLM Wiki：对外呈现：磁盘 markdown、索引、日志、导出 zip。"""

from __future__ import annotations

import io
import logging
import zipfile
from pathlib import Path

from app import config
from app.services import kb_store
from .quality import ranked_articles

logger = logging.getLogger("dsh-kb.wiki")

def _write_markdown(slug: str, article: dict, sources: list[dict]) -> None:
    """把一篇文章写到磁盘（给人看、给 Obsidian 同步）。索引由 `_sync_wiki_dir()` 统一重建。"""
    pages = Path(config.WIKI_DIR) / "articles"
    pages.mkdir(parents=True, exist_ok=True)
    lines = [article["body_md"].strip(), "", "## 来源", ""]
    for index, src in enumerate(sources, start=1):
        lines.append(
            f"{index}. [{src['title']}](reports/{src['path']}) — {src['date'] or '无日期'}"
            f" · {src.get('category') or '未分类'}"
        )
    (pages / f"{slug}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    _write_index()


def _prune_markdown(keep: set[str], dry_run: bool = True) -> list[str]:
    """删掉数据库里已经没有的 .md。

    以前只写不删：实测 613 个文件 / 260 个 slug —— 353 个孤儿永久堆着。
    """
    pages = Path(config.WIKI_DIR) / "articles"
    if not pages.is_dir():
        return []
    doomed = sorted(p.name for p in pages.glob("*.md") if p.stem not in keep)
    if not dry_run:
        for name in doomed:
            (pages / name).unlink(missing_ok=True)
    return doomed


def _sync_wiki_dir(dry_run: bool = False) -> dict:
    """重建磁盘上的 wiki 目录：清孤儿 + 重写全部文章 + 索引。

    索引只有一套实现（`index_markdown()`），不再另写一份格式不同的 index.md。
    """
    # 磁盘目录只镜像 live + stale：archived 是「收起来」，不该继续占文件。
    pages = kb_store.wiki_articles_bulk(("live", "stale"))
    keep = {item["slug"] for item in pages}
    if not keep:
        # 空库 ≠ 目录里的文件都过期。多半是启动时指了别的数据目录（验收脚本就是），
        # 这时删文件等于替别人清空 wiki 目录。宁可不动。
        logger.warning("wiki 目录整理跳过：当前索引库没有文章，可能是数据目录不对")
        return {"pruned": [], "pages": 0, "dry_run": dry_run, "skipped": "empty-db"}
    pruned = _prune_markdown(keep, dry_run=dry_run)
    if dry_run:
        return {"pruned": pruned, "pages": len(keep), "dry_run": True}
    for item in pages:
        detail = kb_store.wiki_article_detail(item["slug"]) or {}
        _write_markdown(item["slug"], detail or item, detail.get("sources") or [])
    index_path = Path(config.WIKI_DIR) / "index.md"
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(index_markdown(page="articles/{slug}.md"), encoding="utf-8")
    return {"pruned": pruned, "pages": len(keep), "dry_run": False}


def _write_index() -> None:
    Path(config.WIKI_DIR).mkdir(parents=True, exist_ok=True)
    (Path(config.WIKI_DIR) / "index.md").write_text(index_markdown(), encoding="utf-8")


def index_markdown(prefix: str = "", page: str = "wiki/{slug}") -> str:
    """index.md：给人看、也给模型当导航目录（V2：index 是模型的地图）。

    `prefix` 是站点前缀（HTTP 用，如 `/kb/`），`page` 是页地址模板：
    网页端 `wiki/{slug}`，磁盘/导出 `articles/{slug}.md`。同一套内容，两种落点。
    """
    items = ranked_articles(limit=400)
    topics = [item for item in items if item.get("kind") == "topic"]
    entities = [item for item in items if item.get("kind") == "entity"]
    answers = [item for item in items if item.get("kind") == "answer"]
    lines = [
        "# LLM Wiki 索引",
        "",
        f"{len(items)} 篇文章 · {sum(int(item.get('source_count') or 0) for item in items)} 篇来源引用 · "
        f"更新于 {kb_store._now()[:16].replace('T', ' ')}",
        "",
        "由模型综合多篇来源报告写成，每段 [n] 对应末尾来源。引用格式 [[wiki:slug|标题]]。",
        "",
    ]
    for title, group in (("主题", topics), ("实体", entities), ("问答归档", answers)):
        if not group:
            continue
        lines.append(f"## {title}（{len(group)}）")
        lines.append("")
        for item in group:
            overview = (item.get("overview") or "").replace("\n", " ").strip()[:90]
            lines.append(
                f"- [{item['title']}]({prefix}{page.format(slug=item['slug'])}) — {overview}"
                f" · {item['source_count']} 篇来源 · 质量 {float(item.get('quality') or 0):.2f}"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def log_markdown(limit: int = 200) -> str:
    """log.md：追加式变更日志，`grep "^## \[" log.md | tail -5` 就能看最近动作。"""
    rows = kb_store.wiki_change_log(limit=limit)
    lines = ["# 变更日志", "", f"最近 {len(rows)} 条（最新的在最上面）。", ""]
    for row in rows:
        stamp = (row.get("created_at") or "")[:16].replace("T", " ")
        lines.append(f"## [{stamp}] {row.get('action') or 'change'} | {row.get('slug') or '-'}")
        detail = (row.get("detail") or "").strip()
        if detail:
            lines.append(f"- {detail}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def export_markdown_zip() -> tuple[bytes, dict]:
    """把 wiki 打成 markdown 包：每页一个 .md（OKF 风格 frontmatter）+ index.md + log.md。

    Karpathy/OpenWiki 的共识：wiki 应该是你能带走、能进 git 的 markdown，
    而不是只活在某套数据库里。
    """
    import io
    import zipfile

    items = kb_store.wiki_articles_bulk(("live", "stale"))
    relations_by_slug = kb_store.wiki_relations_bulk()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for item in items:
            front = [
                "---",
                f"type: {item['kind']}",
                f"title: {item['title']}",
                f"subject: {item['subject']}",
                f"slug: {item['slug']}",
                f"quality: {float(item.get('quality') or 0):.3f}",
                f"generated_at: {item.get('generated_at') or ''}",
                f"sources: {item.get('source_count') or 0}",
            ]
            relations = relations_by_slug.get(item["slug"]) or []
            if relations:
                front.append("relations:")
                for rel in relations:
                    front.append(f"  - {{ target: {rel['target_slug']}, kind: {rel['kind']} }}")
            front.append("---")
            body = (item.get("body_md") or "").strip()
            archive.writestr(f"{item['slug']}.md", "\n".join(front) + "\n\n" + body + "\n")
        archive.writestr("index.md", index_markdown(page="{slug}.md"))
        archive.writestr("log.md", log_markdown(limit=500))
    return buffer.getvalue(), {"pages": len(items), "bytes": buffer.tell()}
