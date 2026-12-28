"""单写者来源笔记：每篇报告一份结构化笔记，生成/回验复用，organizer 再合并。"""

from __future__ import annotations

from app import config
from app.services import kb_ai, kb_store
from app.services.kb_store import wiki_ext

from . import facts, runs
from .sources import source_text

_NOTE_SYSTEM = (
    "你是知识库的来源笔记整理员。只读给你的一篇来源报告节选，抽取可核验的结构化信息。"
    "只能使用文中明确出现的事实，不要推断新数字，不要把不同口径/期间的数字合并。"
    "只输出 JSON："
    '{"summary": "一句话说明这篇材料讲了什么", '
    '"facts": [{"claim": "事实/结论", "value": "数值（没有就留空）", "unit": "单位", '
    '"basis": "口径/定义", "period": "期间", "as_of": "YYYY-MM-DD（没写留空）"}], '
    '"questions": ["文中没有回答但读者会问的缺口"], '
    '"relations": [{"subject": "实体/主题", "relation": "关系", "object": "实体/主题"}]}'
)


def _as_list(value) -> list:
    return value if isinstance(value, list) else []


def _normalize_note(payload: dict) -> dict:
    return {
        "summary": str(payload.get("summary") or "").strip()[:2000],
        "facts": [item for item in _as_list(payload.get("facts")) if isinstance(item, (dict, str))][:40],
        "questions": [
            str(item.get("question") if isinstance(item, dict) else item).strip()
            for item in _as_list(payload.get("questions"))
            if str(item.get("question") if isinstance(item, dict) else item).strip()
        ][:30],
        "relations": [item for item in _as_list(payload.get("relations")) if isinstance(item, dict)][:40],
    }


def notes_for(source_paths: list[str]) -> dict[str, dict]:
    return wiki_ext.wiki_notes(source_paths)


def note_facts(note_map: dict[str, dict], sources: list[dict]) -> list[dict]:
    """把来源笔记里的 facts 转成文章事实（带 source/as_of）。"""
    by_path = {str(item.get("path") or ""): item for item in sources or []}
    out: list[dict] = []
    for path, note in (note_map or {}).items():
        source = by_path.get(path) or {"path": path, "title": path, "date": ""}
        payload = note.get("payload") if isinstance(note, dict) else {}
        for raw in _as_list((payload or {}).get("facts")):
            if not isinstance(raw, (dict, str)):
                continue
            item = dict(raw) if isinstance(raw, dict) else {"claim": raw}
            item.setdefault("source", {"path": path, "title": source.get("title") or path})
            if not item.get("as_of"):
                item["as_of"] = source.get("date") or ""
            out.append(item)
    return out


def note_questions(note_map: dict[str, dict]) -> list[dict]:
    out: list[dict] = []
    for path, note in (note_map or {}).items():
        payload = note.get("payload") if isinstance(note, dict) else {}
        for raw in _as_list((payload or {}).get("questions")):
            text = str(raw.get("question") if isinstance(raw, dict) else raw).strip()
            if text:
                out.append({"question": text, "source_path": path})
    return out


def build_note(source_path: str, *, force: bool = False, run: dict | None = None) -> dict:
    row = kb_store.get_row(source_path)
    if row is None:
        return {"ok": False, "path": source_path, "error": "报告不存在"}
    keys = row.keys()
    content_hash = str((row["content_hash"] if "content_hash" in keys else "") or "")
    existing = wiki_ext.wiki_note(source_path)
    if existing and existing.get("content_hash") == content_hash and not force:
        return {"ok": True, "path": source_path, "skipped": True}
    if not kb_ai.is_configured():
        return {"ok": False, "path": source_path, "error": "AI 未配置"}
    own_run = run is None
    if own_run:
        run = runs.start("notes", total=1)
    ok = False
    try:
        title = str(row["title"] if "title" in keys else "") or source_path
        date = str(row["date"] if "date" in keys else "")
        category = str(row["category"] if "category" in keys else "")
        summary = str((row["summary_ai"] if "summary_ai" in keys else "") or (row["summary"] if "summary" in keys else "") or "")
        text = source_text(source_path, query=f"{title} {summary}", budget=config.WIKI_NOTE_CHARS)
        if not text.strip():
            return {"ok": False, "path": source_path, "error": "没有可读原文"}
        user = (
            f"## 来源\n标题：{title}\n日期：{date or '未知'}\n分类：{category or '未分类'}\n"
            f"路径：{source_path}\n\n## 报告原文节选\n{text}\n"
        )
        try:
            payload = runs.chat_json(run, "notes", _NOTE_SYSTEM, user, max_tokens=config.WIKI_MAX_TOKENS)
        except runs.BudgetExceeded:
            return {"ok": False, "path": source_path, "budget_exceeded": True, "error": "token 预算耗尽"}
        normalized = _normalize_note(payload if isinstance(payload, dict) else {})
        wiki_ext.save_wiki_note(
            source_path, content_hash, kb_ai.model_label(), normalized["summary"], normalized
        )
        ok = True
        return {
            "ok": True,
            "path": source_path,
            "skipped": False,
            "facts": len(normalized["facts"]),
            "questions": len(normalized["questions"]),
            "relations": len(normalized["relations"]),
        }
    except kb_ai.KBAIError as exc:
        return {"ok": False, "path": source_path, "error": str(exc)}
    finally:
        if own_run:
            runs.finish(
                run,
                "done" if ok else "failed",
                error="" if ok else "note failed",
            )


def build_notes(
    limit: int = 5,
    *,
    force: bool = False,
    budget_tokens: int | None = None,
) -> dict:
    if not kb_ai.is_configured():
        return {"ok": False, "error": "AI 未配置：缺少 DSH AI 桥密钥（server/.ai-secret）"}
    if force:
        conn = kb_store.connect()
        try:
            targets = [
                dict(row)
                for row in conn.execute(
                    "SELECT path, title, date, COALESCE(content_hash, '') AS content_hash"
                    " FROM reports ORDER BY date DESC, path LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
            ]
        finally:
            conn.close()
    else:
        targets = wiki_ext.wiki_note_outdated(limit=max(1, int(limit)))
    if not targets:
        return {"ok": True, "notes": [], "failed": [], "run_id": None, "skipped": 0}
    run = runs.start("notes", total=len(targets), budget_tokens=budget_tokens)
    notes = []
    failed = []
    skipped = 0
    for index, target in enumerate(targets, 1):
        result = build_note(str(target["path"]), force=force, run=run)
        if result.get("ok") and result.get("skipped"):
            skipped += 1
        elif result.get("ok"):
            notes.append(result)
        else:
            failed.append(result)
            if result.get("budget_exceeded"):
                break
        runs.update(run, done=index)
    budget_exceeded = any(item.get("budget_exceeded") for item in failed)
    state = "budget_exceeded" if budget_exceeded else ("done" if not failed else "partial")
    runs.finish(
        run,
        state,
        error="token 预算耗尽" if budget_exceeded else "",
        detail={"notes": len(notes), "failed": len(failed), "skipped": skipped},
    )
    return {
        "ok": not budget_exceeded,
        "notes": notes,
        "failed": failed,
        "skipped": skipped,
        "run_id": run["id"],
        "tokens": run["spent_input"] + run["spent_output"],
    }


def merge_notes(article_slug: str) -> dict:
    detail = kb_store.wiki_article_detail(article_slug)
    if not detail:
        return {"ok": False, "error": f"wiki 文章不存在：{article_slug}"}
    sources = detail.get("sources") or []
    note_map = notes_for([str(src.get("path") or "") for src in sources])
    if not note_map:
        return {"ok": True, "slug": article_slug, "facts": 0, "questions": 0}
    note_fact_rows = note_facts(note_map, sources)
    fact_result = facts.save_facts(article_slug, note_fact_rows, sources) if note_fact_rows else {
        "facts": 0, "superseded": 0, "conflicts": 0
    }
    added_questions = 0
    for item in note_questions(note_map):
        wiki_ext.add_wiki_question(article_slug, item["question"], item["source_path"])
        added_questions += 1
    return {
        "ok": True,
        "slug": article_slug,
        "facts": fact_result.get("facts", 0),
        "superseded": fact_result.get("superseded", 0),
        "conflicts": fact_result.get("conflicts", 0),
        "questions": added_questions,
    }


def organize(limit: int = 5, *, force: bool = False, budget_tokens: int | None = None) -> dict:
    """来源笔记 → 合并进引用它们的文章（单写者笔记 + 合并层）。"""
    built = build_notes(limit=limit, force=force, budget_tokens=budget_tokens)
    if not built.get("ok") and not built.get("notes"):
        return built
    processed = [str(item["path"]) for item in built.get("notes") or []]
    conn = kb_store.connect()
    try:
        articles: dict[str, set[str]] = {}
        for path in processed:
            rows = conn.execute(
                "SELECT DISTINCT a.slug FROM wiki_article_source s"
                " JOIN wiki_article a ON a.id = s.article_id"
                " WHERE s.path = ? AND a.state != 'archived'",
                (path,),
            ).fetchall()
            for row in rows:
                articles.setdefault(str(row["slug"]), set()).add(path)
    finally:
        conn.close()
    merged = []
    for slug in sorted(articles):
        merged.append(merge_notes(slug))
    return {
        "ok": built.get("ok", True),
        "notes": built,
        "merged": merged,
        "articles": len(merged),
        "run_id": built.get("run_id"),
    }
