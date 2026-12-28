"""报告：列表、树、单篇详情、已读/收藏/公开状态、回顾。"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta

from app.services import kb_index

from . import db
from .tags import normalize_tag, tags_overview
from .core import _SNIPPET_LIMIT
from .db import _connect, _like, _load_json, _norm_date, _now, _record_event, _write_lock

__all__ = [
    "list_reports",
    "recent_reports",
    "review",
    "tree",
    "get_row",
    "all_paths",
    "get_report",
    "set_state",
    "bulk_update",
    "set_source_meta",
    "normalize_credibility",
    "CREDIBILITY_LEVELS",
    "public_paths",
    "set_public",
    "overview",
    "existing_paths",
    "doc_stats",
    "backfill_published",
]

CREDIBILITY_LEVELS = ("high", "medium", "low", "unknown")
_SCOPE_LIMIT = 160


def normalize_credibility(value: object) -> str:
    """规范化可信度筛选值；空值或未知值都不作为过滤条件。"""
    text = str(value or "").strip().lower()
    return text if text in CREDIBILITY_LEVELS else ""


def clean_source_scope(value: object) -> str:
    """适用范围是一句话：折叠空白并限制长度。"""
    return " ".join(str(value or "").split())[:_SCOPE_LIMIT]


def _row_to_item(row: sqlite3.Row) -> dict:
    keys = row.keys()
    is_doc = ("doc_kind" in keys) and (row["doc_kind"] == "doc")
    return {
        "title": row["title"],
        "category": row["category"],
        "series": row["series"],
        "date": row["date"],
        "path": row["path"],
        "url": (f"doc/{row['uid']}" if is_doc else f"reports/{row['path']}"),
        "size": row["size"],
        "mtime": row["mtime"],
        "summary": row["summary"],
        "read": bool(row["read"]),
        "starred": bool(row["starred"]),
        "later": bool(row["later"]) if "later" in keys else False,
        # P1 AI sidecar（未生成时为空；前端据此决定是否展示）。
        "summary_ai": row["summary_ai"] or "",
        "key_points": _load_json(row["key_points"], []),
        "entities": _load_json(row["entities"], []),
        "tags": _load_json(row["tags"], []),
        "ai_version": row["ai_version"] or 0,
        "ai_at": row["ai_at"] or "",
        "ai_error": row["ai_error"] or "",
        "ai_model": row["ai_model"] or "",
        # R1：规则值 / AI 值 / 当前生效值（category、series 是生效值）。
        "category_rule": row["category_rule"] or "",
        "series_rule": row["series_rule"] or "",
        "category_ai": row["category_ai"] or "",
        "series_ai": row["series_ai"] or "",
        "classify_version": row["classify_version"] or 0,
        "classify_at": row["classify_at"] or "",
        "classify_model": row["classify_model"] or "",
        "classify_error": row["classify_error"] or "",
        # P2：是否已有语义向量（前端可据此显示「语义可检索」状态）。
        "has_embedding": bool(row["embedding"]),
        # P6：是否已公开（可被匿名只读访问）。
        "public": bool(row["public"]),
        # v1.0：剪藏来源链接（文件型报告为空）。
        "source_url": (row["source_url"] if "source_url" in keys else "") or "",
        # v0.3：时间线（入库/索引/操作），用于「最近上传/最近读过」与审计。
        "created_at": row["created_at"] or "",
        "updated_at": row["updated_at"] or "",
        "read_at": row["read_at"] or "",
        "starred_at": row["starred_at"] or "",
        "public_at": row["public_at"] or "",
        # v0.9：DB-first 文档 + 私有 blob。
        "uid": row["uid"] if "uid" in keys else "",
        "doc_kind": (row["doc_kind"] if "doc_kind" in keys else "") or "file",
        "mime": row["mime"] if "mime" in keys else "",
        "blob_sha": row["blob_sha"] if "blob_sha" in keys else "",
        "thumb_sha": row["thumb_sha"] if "thumb_sha" in keys else "",
        "published_at": row["published_at"] if "published_at" in keys else "",
        "source": row["source"] if "source" in keys else "",
        # v0.19：渠道轴（博客 / 剪藏 / 周报 / 情报流），与主题分类互不干扰。
        "channel": (row["channel"] if "channel" in keys else "") or "",
        # 来源可信度与适用范围：人工维护，未标时保持 unknown。
        "source_credibility": (row["source_credibility"] if "source_credibility" in keys else "") or "unknown",
        "source_scope": (row["source_scope"] if "source_scope" in keys else "") or "",
        "storage_tier": row["storage_tier"] if "storage_tier" in keys else "",
    }


def _keyword_tokens(keyword: str) -> list[str]:
    """把查询拆成词：空格/中英文逗号、分号、竖线都算分隔符。"""
    return [token for token in re.split(r"[\s,，、;；|]+", (keyword or "").strip()) if token]


def _keyword_sql(keyword: str) -> tuple[str, list[str]]:
    """多词查询按 AND 组合（每个词都要在标题或正文里出现），单词时等价 LIKE。"""
    tokens = _keyword_tokens(keyword)
    parts: list[str] = []
    params: list[str] = []
    for token in tokens:
        parts.append("(title LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\')")
        params.extend([_like(token), _like(token)])
    return " AND ".join(parts), params


def list_reports(
    q: str = "",
    category: str = "",
    series: str = "",
    tag: str = "",
    date_from: str = "",
    date_to: str = "",
    view: str = "all",
    sort: str = "date_desc",
    offset: int = 0,
    limit: int = 0,
    channel: str = "",
    credibility: str = "",
) -> tuple[list[dict], int]:
    keyword = (q or "").strip()
    where: list[str] = []
    params: list[object] = []
    if keyword:
        clause, clause_params = _keyword_sql(keyword)
        if clause:
            where.append("(" + clause + ")")
            params.extend(clause_params)
    if category:
        where.append("category = ?")
        params.append(category)
    if series:
        where.append("series = ?")
        params.append(series)
    tag = normalize_tag(tag)
    if tag:
        where.append(
            "id IN (SELECT report_tags.report_id FROM report_tags"
            " JOIN tags ON tags.id = report_tags.tag_id WHERE tags.name = ?)"
        )
        params.append(tag)
    date_from = _norm_date(date_from)
    date_to = _norm_date(date_to)
    if date_from:
        where.append("date >= ?")
        params.append(date_from)
    if date_to:
        where.append("date <= ?")
        params.append(date_to)
    if view == "unread":
        where.append("read = 0")
    elif view == "starred":
        where.append("starred = 1")
    elif view == "public":
        where.append("public = 1")
    elif view == "later":
        where.append("later = 1")
    if channel:
        where.append("channel = ?")
        params.append(channel)
    credibility = normalize_credibility(credibility)
    if credibility:
        where.append("source_credibility = ?")
        params.append(credibility)
    clause = f" WHERE {' AND '.join(where)}" if where else ""
    order = {
        "date_asc": "CASE WHEN date = '' THEN 1 ELSE 0 END, date ASC, title ASC",
        "title": "title ASC",
        "updated": "mtime DESC, title ASC",
    }.get(sort, "CASE WHEN date = '' THEN 1 ELSE 0 END, date DESC, title ASC")
    conn = _connect()
    try:
        total = conn.execute(f"SELECT COUNT(*) FROM reports{clause}", params).fetchone()[0]
        sql = f"SELECT * FROM reports{clause} ORDER BY {order}"
        if limit and limit > 0:
            sql += " LIMIT ? OFFSET ?"
            rows = conn.execute(sql, [*params, int(limit), int(offset)]).fetchall()
        else:
            rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()
    items = []
    for row in rows:
        item = _row_to_item(row)
        if keyword:
            item.update(_snippet_for(row, keyword))
        items.append(item)
    return items, int(total)


def recent_reports(since_date: str = "", limit: int = 0) -> list[dict]:
    """按日期倒序取报告（供 P5 周报聚合用）；since_date 形如 2026-11-01，空表示不限。"""
    conn = _connect()
    try:
        if since_date:
            rows = conn.execute(
                "SELECT * FROM reports WHERE date >= ? ORDER BY date DESC, title ASC",
                (since_date,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM reports ORDER BY date DESC, title ASC").fetchall()
    finally:
        conn.close()
    items = [_row_to_item(row) for row in rows]
    return items[:limit] if limit and limit > 0 else items


def review(today: str = "", limit: int = 3, seed: int = 0) -> dict:
    """回顾：把「存了不读」变回可执行的动作。

    三组各取 limit 篇：
      - on_this_day：往年同月同日（没有就退化成「往年的这个月」）
      - unread：还没读的，按日期倒序
      - wander：全库按「日期种子」洗一遍，同一天顺序稳定，换一天换一批

    种子取 yyyymmdd，所以同一天反复打开看到的是同一批——不会每次刷新都抖。
    """
    today = _norm_date(today) or datetime.now().strftime("%Y-%m-%d")
    limit = max(1, min(int(limit or 3), 6))
    month_day = today[5:]
    month = today[:7]
    picked: set[str] = set()
    groups: list[dict] = []

    def take(rows, reason: str, label_of=None) -> list[dict]:
        out = []
        for row in rows:
            if row["path"] in picked:
                continue
            picked.add(row["path"])
            item = _row_to_item(row)
            item["reason"] = reason
            item["reason_note"] = label_of(row) if callable(label_of) else (label_of or "")
            out.append(item)
            if len(out) >= limit:
                break
        return out

    year_start = f"{today[:4]}-01-01"
    day_label = "往年今天"
    conn = _connect()
    try:
        # 一级：往年同月同日；二级：往年同月（只往前看，不拿这个月的「昨天」充当往年）
        day_rows = conn.execute(
            "SELECT * FROM reports WHERE date != '' AND substr(date, 6, 5) = ? AND date < ?"
            " ORDER BY date DESC LIMIT ?",
            (month_day, year_start, limit * 3),
        ).fetchall()
        if not day_rows:
            day_rows = conn.execute(
                "SELECT * FROM reports WHERE date != '' AND substr(date, 6, 2) = ? AND date < ?"
                " ORDER BY date DESC LIMIT ?",
                (today[5:7], year_start, limit * 3),
            ).fetchall()
            day_label = "往年的这个月"
        unread_rows = conn.execute(
            "SELECT * FROM reports WHERE read = 0 ORDER BY date DESC, title ASC LIMIT ?",
            (limit * 3,),
        ).fetchall()
        order_seed = int(seed) or int(today.replace("-", "") or 0)
        wander_rows = conn.execute(
            "SELECT * FROM reports ORDER BY ((id * 2654435761 + ?) % 100003), id LIMIT ?",
            (order_seed, limit * 6),
        ).fetchall()
    finally:
        conn.close()

    def years_note(row) -> str:
        try:
            year = int(str(row["date"])[:4])
            gap = int(today[:4]) - year
        except (TypeError, ValueError):
            return ""
        if gap <= 0:
            return ""
        if day_label == "往年今天":
            return "1 年前的今天" if gap == 1 else f"{gap} 年前的今天"
        try:
            return f"{gap} 年前的 {int(str(row['date'])[5:7])} 月"
        except (TypeError, ValueError):
            return f"{gap} 年前"

    day_items = take(day_rows, "on_this_day", years_note)
    if day_items:
        groups.append({"key": "on_this_day", "label": day_label, "items": day_items})
    unread_items = take(unread_rows, "unread", "")
    if unread_items:
        groups.append({"key": "unread", "label": "还没读", "items": unread_items})
    wander_items = take(wander_rows, "wander", "")
    if wander_items:
        groups.append({"key": "wander", "label": "随便翻翻", "items": wander_items})
    return {"today": today, "groups": groups, "courses": len(picked)}


def _filter_clause(
    q: str = "",
    date_from: str = "",
    date_to: str = "",
    view: str = "all",
    *,
    include_dates: bool = True,
    tag: str = "",
    channel: str = "",
    credibility: str = "",
) -> tuple[str, list[object]]:
    """把列表筛选条件拼成 WHERE，供 tree() 统计「当前筛选下的」计数。"""
    keyword = (q or "").strip()
    where: list[str] = []
    params: list[object] = []
    if keyword:
        clause, clause_params = _keyword_sql(keyword)
        if clause:
            where.append("(" + clause + ")")
            params.extend(clause_params)
    tag = normalize_tag(tag)
    if tag:
        where.append(
            "id IN (SELECT report_tags.report_id FROM report_tags"
            " JOIN tags ON tags.id = report_tags.tag_id WHERE tags.name = ?)"
        )
        params.append(tag)
    if include_dates:
        df, dt = _norm_date(date_from), _norm_date(date_to)
        if df:
            where.append("date >= ?")
            params.append(df)
        if dt:
            where.append("date <= ?")
            params.append(dt)
    if view == "unread":
        where.append("read = 0")
    elif view == "starred":
        where.append("starred = 1")
    elif view == "public":
        where.append("public = 1")
    elif view == "later":
        where.append("later = 1")
    if channel:
        where.append("channel = ?")
        params.append(channel)
    credibility = normalize_credibility(credibility)
    if credibility:
        where.append("source_credibility = ?")
        params.append(credibility)
    return (" AND ".join(where) or "1 = 1"), params


def tree(
    q: str = "",
    category: str = "",
    date_from: str = "",
    date_to: str = "",
    view: str = "all",
    tag: str = "",
    channel: str = "",
    credibility: str = "",
) -> dict:
    """层次导航树。

    category/date/q/view 传入时，分类计数反映当前筛选（老站行为：搜索或选日期后
    分类数字跟着收敛）；series 只统计当前选中分类；时间列表按 q/view 过滤但不按
    日期过滤，否则选完某天就看不到其它日期了。
    """
    clause, params = _filter_clause(
        q, date_from, date_to, view, tag=tag, channel=channel, credibility=credibility
    )
    date_clause, date_params = _filter_clause(
        q, date_from, date_to, view, include_dates=False, tag=tag, channel=channel,
        credibility=credibility,
    )
    conn = _connect()
    try:
        total = conn.execute(f"SELECT COUNT(*) AS n FROM reports WHERE {clause}", params).fetchone()["n"]
        since_24h = (datetime.now() - timedelta(hours=24)).isoformat(timespec="seconds")
        new_recent = conn.execute(
            "SELECT COUNT(*) AS n FROM reports WHERE created_at >= ?", (since_24h,)
        ).fetchone()["n"]
        read_count = conn.execute(
            f"SELECT COUNT(*) AS n FROM reports WHERE {clause} AND read = 1", params
        ).fetchone()["n"]
        counts = {
            key: conn.execute(f"SELECT COUNT(*) AS n FROM reports WHERE {clause} AND {key} = 1", params).fetchone()["n"]
            for key in ("read", "starred", "public", "later")
        }
        categories = [
            {"name": row["name"], "count": row["count"]}
            for row in conn.execute(
                f"SELECT category AS name, COUNT(*) AS count FROM reports WHERE {clause} "
                "GROUP BY category ORDER BY count DESC",
                params,
            )
        ]
        series_clause = clause + (" AND category = ?" if category else "")
        series_params = params + ([category] if category else [])
        series = [
            {"category": row["category"], "name": row["series"], "count": row["count"]}
            for row in conn.execute(
                f"SELECT category, series, COUNT(*) AS count FROM reports WHERE {series_clause} AND series != '' "
                "GROUP BY category, series ORDER BY category, count DESC",
                series_params,
            )
        ]
        dates = [
            {"date": row["date"], "count": row["count"]}
            for row in conn.execute(
                f"SELECT date, COUNT(*) AS count FROM reports WHERE {date_clause} AND date != '' "
                "GROUP BY date ORDER BY date DESC LIMIT 200",
                date_params,
            )
        ]

        # v1.0 P2：时间线桶（不是目录，是 published_at 字段上的查询）。
        def _count_between(lo: str, hi: str) -> int:
            sql = f"SELECT COUNT(*) AS n FROM reports WHERE {date_clause}"
            args = list(date_params)
            if lo:
                sql += " AND date >= ?"
                args.append(lo)
            if hi:
                sql += " AND date <= ?"
                args.append(hi)
            return int(conn.execute(sql, args).fetchone()["n"])

        today = datetime.now().date()
        today_iso = today.isoformat()
        week_start = (today - timedelta(days=today.weekday())).isoformat()
        month_start = today.replace(day=1).isoformat()
        year_start = today.replace(month=1, day=1).isoformat()
        before_year = (today.replace(month=1, day=1) - timedelta(days=1)).isoformat()
        timeline = [
            {"key": "today", "label": "今天", "count": _count_between(today_iso, today_iso)},
            {"key": "week", "label": "本周", "count": _count_between(week_start, today_iso)},
            {"key": "month", "label": "本月", "count": _count_between(month_start, today_iso)},
            {"key": "year", "label": "今年", "count": _count_between(year_start, today_iso)},
            {"key": "older", "label": "更早", "count": _count_between("", before_year)},
            {"key": "all", "label": "全部时间", "count": _count_between("", "")},
        ]
        months = [
            {
                "key": row["m"],
                "label": f"{row['m'][:4]}年{int(row['m'][5:7])}月",
                "count": row["n"],
            }
            for row in conn.execute(
                f"SELECT substr(date, 1, 7) AS m, COUNT(*) AS n FROM reports"
                f" WHERE {date_clause} AND date != '' GROUP BY m ORDER BY m DESC LIMIT 18",
                date_params,
            )
        ]
        # 渠道轴用全局计数：主题筛选之后还能一键切到「全部博客」。
        channels = [
            {"name": row["name"], "count": row["count"]}
            for row in conn.execute(
                "SELECT channel AS name, COUNT(*) AS count FROM reports"
                " WHERE channel != '' GROUP BY channel ORDER BY count DESC"
            )
        ]
        cred_counts = {
            row["source_credibility"]: int(row["n"])
            for row in conn.execute(
                "SELECT source_credibility, COUNT(*) AS n FROM reports GROUP BY source_credibility"
            )
        }
        unknown_count = cred_counts.pop("", 0)
        cred_counts["unknown"] = cred_counts.get("unknown", 0) + unknown_count
        credibilities = [
            {"name": level, "count": cred_counts.get(level, 0)} for level in CREDIBILITY_LEVELS
        ]
    finally:
        conn.close()
    return {
        "total": int(total),
        "unread": int(total) - int(read_count),
        "synced_at": db._LAST_SYNC_AT,
        "new_recent": new_recent,
        "starred": int(counts["starred"]),
        "public": int(counts["public"]),
        "later": int(counts["later"]),
        "categories": categories,
        "series": series,
        "dates": dates,
        # v1.0 P2：时间线 / 系列 / 保存视图的左侧导航数据。
        "timeline": timeline,
        "months": months,
        # 渠道轴（来源）：全局计数，不随主题筛选收敛，方便从「全部博客」切换。
        "channels": channels,
        # 来源可信度：与渠道一样用全局计数，未标也算一档。
        "credibilities": credibilities,
        # 标签导航（全局 top N，不受当前筛选影响，方便随时换标签）。
        "tags": tags_overview(limit=15),
    }


def get_row(path: str) -> sqlite3.Row | None:
    """取一行原始记录（块索引要读 blob_sha / content_hash / body）。"""
    conn = _connect()
    try:
        return conn.execute("SELECT * FROM reports WHERE path = ?", (path,)).fetchone()
    finally:
        conn.close()


def all_paths() -> list[str]:
    """全部报告路径（块索引回填用）。"""
    conn = _connect()
    try:
        return [str(row[0]) for row in conn.execute("SELECT path FROM reports ORDER BY path")]
    finally:
        conn.close()


def get_report(path: str) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM reports WHERE path = ?", (path,)).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    item = _row_to_item(row)
    item["preview"] = (row["body"] or "")[:1200]
    return item


def set_state(
    path: str, read: bool | None = None, starred: bool | None = None, later: bool | None = None
) -> dict | None:
    assignments = []
    params: list[object] = []
    now = _now()
    event: dict[str, object] = {}
    if read is not None:
        assignments.append("read = ?, read_at = ?")
        params.extend([1 if read else 0, now if read else ""])
        event["read"] = bool(read)
    if starred is not None:
        assignments.append("starred = ?, starred_at = ?")
        params.extend([1 if starred else 0, now if starred else ""])
        event["starred"] = bool(starred)
    if later is not None:
        assignments.append("later = ?, later_at = ?")
        params.extend([1 if later else 0, now if later else ""])
        event["later"] = bool(later)
    if not assignments:
        return get_report(path)
    conn = _connect()
    try:
        conn.execute(
            f"UPDATE reports SET {', '.join(assignments)}, updated_at = ? WHERE path = ?",
            [*params, now, path],
        )
        if event:
            _record_event(conn, path, "state", event)
        conn.commit()
        row = conn.execute(
            "SELECT path, read, starred, later, read_at, starred_at, later_at FROM reports WHERE path = ?", (path,)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return {
        "path": row["path"],
        "read": bool(row["read"]),
        "starred": bool(row["starred"]),
        "later": bool(row["later"]) if "later" in row.keys() else False,
        "read_at": row["read_at"] or "",
        "later_at": row["later_at"] if "later_at" in row.keys() else "",
        "starred_at": row["starred_at"] or "",
    }


def set_source_meta(
    path: str, *, source_credibility: str | None = None, source_scope: str | None = None
) -> dict | None:
    """人工设置来源可信度 / 适用范围；返回生效值，不存在的报告返回 None。"""
    if source_credibility is None and source_scope is None:
        raise ValueError("没有要更新的来源信息")
    updates: list[str] = []
    params: list[object] = []
    if source_credibility is not None:
        value = str(source_credibility).strip().lower()
        if value not in CREDIBILITY_LEVELS:
            raise ValueError("source_credibility 必须是 high / medium / low / unknown")
        updates.append("source_credibility = ?")
        params.append(value)
    if source_scope is not None:
        updates.append("source_scope = ?")
        params.append(clean_source_scope(source_scope))
    now = _now()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT source_credibility, source_scope FROM reports WHERE path = ?", (path,)
        ).fetchone()
        if row is None:
            return None
        before = {
            "source_credibility": row["source_credibility"] or "unknown",
            "source_scope": row["source_scope"] or "",
        }
        with _write_lock:
            conn.execute(
                f"UPDATE reports SET {', '.join(updates)}, updated_at = ? WHERE path = ?",
                [*params, now, path],
            )
            after = conn.execute(
                "SELECT source_credibility, source_scope FROM reports WHERE path = ?", (path,)
            ).fetchone()
            result = {
                "source_credibility": after["source_credibility"] or "unknown",
                "source_scope": after["source_scope"] or "",
            }
            if result != before:
                _record_event(conn, path, "source_meta", {"from": before, "to": result})
            conn.commit()
    finally:
        conn.close()
    return {"path": path, **result}


def bulk_update(
    paths: list[str],
    read: bool | None = None,
    starred: bool | None = None,
    public: bool | None = None,
    later: bool | None = None,
) -> dict:
    """批量更新多篇报告的已读/收藏/公开状态。

    返回 {updated, missing, paths}；不存在的路径计入 missing。
    """
    assignments: list[str] = []
    params: list[object] = []
    now = _now()
    event: dict[str, object] = {}
    if read is not None:
        assignments.append("read = ?, read_at = ?")
        params.extend([1 if read else 0, now if read else ""])
        event["read"] = bool(read)
    if starred is not None:
        assignments.append("starred = ?, starred_at = ?")
        params.extend([1 if starred else 0, now if starred else ""])
        event["starred"] = bool(starred)
    if later is not None:
        assignments.append("later = ?, later_at = ?")
        params.extend([1 if later else 0, now if later else ""])
        event["later"] = bool(later)
    if public is not None:
        assignments.append("public = ?, public_at = ?")
        params.extend([1 if public else 0, now if public else ""])
        event["public"] = bool(public)
    unique = list(dict.fromkeys(paths))
    if not assignments or not unique:
        return {"updated": 0, "missing": unique[:20], "paths": []}
    placeholders = ",".join("?" for _ in unique)
    conn = _connect()
    try:
        cursor = conn.execute(
            f"UPDATE reports SET {', '.join(assignments)}, updated_at = ? WHERE path IN ({placeholders})",
            [*params, now, *unique],
        )
        updated = cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
        rows = conn.execute(
            f"SELECT path FROM reports WHERE path IN ({placeholders})", unique
        ).fetchall()
        for row in rows:
            _record_event(conn, row["path"], "state", {"bulk": True, **event})
        conn.commit()
    finally:
        conn.close()
    found = {row["path"] for row in rows}
    missing = [path for path in unique if path not in found]
    return {"updated": updated, "missing": missing[:20], "paths": [p for p in unique if p in found]}


def public_paths() -> list[str]:
    """所有已标记公开的报告相对路径（按路径排序，结果稳定便于缓存）。"""
    conn = _connect()
    try:
        rows = conn.execute("SELECT path FROM reports WHERE public = 1 ORDER BY path").fetchall()
    finally:
        conn.close()
    return [row["path"] for row in rows]


def set_public(path: str, public: bool) -> dict | None:
    """切换单篇报告的公开状态；报告不在索引里时返回 None。"""
    conn = _connect()
    try:
        now = _now()
        conn.execute(
            "UPDATE reports SET public = ?, public_at = ?, updated_at = ? WHERE path = ?",
            (1 if public else 0, now if public else "", now, path),
        )
        _record_event(conn, path, "public", {"public": bool(public)})
        conn.commit()
        row = conn.execute(
            "SELECT path, public, public_at FROM reports WHERE path = ?", (path,)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return {"path": row["path"], "public": bool(row["public"]), "public_at": row["public_at"] or ""}


def overview() -> dict:
    """健康检查用的轻量统计：一条聚合查询，不读正文、不触发模型。"""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(read = 0), 0) AS unread, "
            "COALESCE(SUM(starred = 1), 0) AS starred, "
            "COALESCE(SUM(public = 1), 0) AS public FROM reports"
        ).fetchone()
    finally:
        conn.close()
    data = {key: int(row[key] or 0) for key in ("total", "unread", "starred", "public")}
    return data


def existing_paths() -> set[str]:
    """索引里所有报告的 path（DB 型文档保留其历史 path 作为兼容键）。"""
    conn = _connect()
    try:
        return {row["path"] for row in conn.execute("SELECT path FROM reports")}
    finally:
        conn.close()


def doc_stats() -> dict:
    """DB 型文档统计（投喂入口的健康度）。"""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT COUNT(*) n,"
            " SUM(CASE WHEN storage_tier='cos' THEN 1 ELSE 0 END) on_cos,"
            " COALESCE(SUM(size),0) bytes"
            " FROM reports WHERE doc_kind='doc'"
        ).fetchone()
    finally:
        conn.close()
    return {"documents": row["n"], "on_cos": row["on_cos"] or 0, "bytes": row["bytes"] or 0}


def backfill_published(force: bool = True) -> dict:
    """重算存量文件型报告的 published_at 与 date（幂等，v1.0 P0）。

    规则：文件名 8 位日期 > 标题里的日期 > 目录名（入库批次）。
    只处理 `doc_kind='file'`；DB 型文档的日期在投喂时就是显式值。
    """
    items = kb_index.cached_scan(force=force)
    updated = 0
    with _write_lock:
        conn = _connect()
        try:
            for item in items:
                published = item.get("published_at") or item["date"]
                cur = conn.execute(
                    "UPDATE reports SET published_at = ?, date = ?"
                    " WHERE path = ? AND COALESCE(doc_kind, 'file') = 'file'"
                    " AND (published_at != ? OR date != ?)",
                    (published, published, item["path"], published, published),
                )
                updated += max(cur.rowcount or 0, 0)
            conn.commit()
        finally:
            conn.close()
    return {"scanned": len(items), "updated": updated}


def _snippet_for(row: sqlite3.Row, keyword: str) -> dict:
    """命中正文时给一段上下文；只命中标题时回退到摘要。"""
    body = row["body"] or ""
    index = body.lower().find(keyword.lower())
    if index < 0:
        return {"snippet": row["summary"], "match": "title"}
    start = max(0, index - _SNIPPET_LIMIT // 2)
    end = min(len(body), index + len(keyword) + _SNIPPET_LIMIT // 2)
    snippet = ("…" if start > 0 else "") + body[start:end] + ("…" if end < len(body) else "")
    return {"snippet": snippet, "match": "body"}
