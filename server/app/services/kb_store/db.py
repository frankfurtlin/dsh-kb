"""连接与通用工具：连库、时间、JSON、事件、设置。

不依赖任何同包模块——其它模块都从这里取底座，避免循环导入。"""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time

from app.config import DATA_DIR, INDEX_FILE

__all__ = [
    "connect",
    "events_for",
    "get_setting",
    "set_setting",
]

_write_lock = threading.Lock()


_indexed_at = 0.0


_LAST_SYNC_AT = ""


def _connect() -> sqlite3.Connection:
    # core 依赖 tags、tags 依赖这里：模块级导入会成环，放到函数里惰性加载。
    from .core import (
        _SCHEMA,
        _backfill_meta,
        _ensure_columns,
        _ensure_knowledge_triggers,
        _ensure_state_triggers,
        _ensure_wiki_columns,
    )

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(INDEX_FILE, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    # 排序/临时 B-tree 放内存，避免在受限环境下写临时文件失败。
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.executescript(_SCHEMA)
    _ensure_columns(conn)
    _ensure_wiki_columns(conn)
    _ensure_knowledge_triggers(conn)
    _ensure_state_triggers(conn)
    _backfill_meta(conn)
    return conn


def connect() -> sqlite3.Connection:
    """公开的连接入口：其他模块（kb_wiki）复用同一套 schema/迁移。"""
    return _connect()


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _load_json(raw: str, fallback):
    """把库里存的 JSON 文本还原成 Python 值；坏数据不影响列表接口。"""
    try:
        value = json.loads(raw or "")
    except (TypeError, ValueError):
        return fallback
    return value if isinstance(value, type(fallback)) else fallback


def _norm_date(value: str) -> str:
    """把 `20260101` / `2026.01.01` / `2026-01-01` 统一成索引里存的 `2026-01-01`。

    索引日期列是 ISO 形态（目录名 20260101 → 2026-01-01），字符串比较才有序；
    调用方可能传 8 位（老链接、脚本）或 ISO（日期输入框），这里统一收口。
    """
    digits = "".join(ch for ch in (value or "") if ch.isdigit())
    if len(digits) < 8:
        return ""
    d = digits[:8]
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}"


def _new_uid() -> str:
    """时间有序的短 id：8 位十六进制秒级时间戳 + 8 位随机。"""
    return f"{int(time.time()):08x}{secrets.token_hex(4)}"


def _record_event(conn: sqlite3.Connection, path: str, kind: str, payload: dict, model: str = "") -> None:
    conn.execute(
        "INSERT INTO report_events (path, kind, payload, model, created_at) VALUES (?, ?, ?, ?, ?)",
        (path, kind, json.dumps(payload, ensure_ascii=False)[:4000], model[:120], _now()),
    )


def events_for(path: str = "", limit: int = 100, kind: str = "") -> list[dict]:
    """变更轨迹（append-only）：默认最近 100 条；path / kind 可选过滤。"""
    clauses, params = [], []
    if path:
        clauses.append("path = ?")
        params.append(path)
    if kind:
        clauses.append("kind = ?")
        params.append(str(kind))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, path, kind, payload, model, created_at FROM report_events"
            f"{where} ORDER BY id DESC LIMIT ?",
            [*params, int(limit)],
        ).fetchall()
    finally:
        conn.close()
    return [
        {
            "id": int(row["id"]),
            "path": row["path"],
            "kind": row["kind"],
            "payload": _load_json(row["payload"], {}),
            "model": row["model"] or "",
            "at": row["created_at"] or "",
        }
        for row in rows
    ]


def get_setting(key: str, default: str = "") -> str:
    conn = _connect()
    try:
        row = conn.execute("SELECT value FROM setting WHERE key = ?", (key,)).fetchone()
    finally:
        conn.close()
    return row["value"] if row is not None else default


def set_setting(key: str, value: str) -> None:
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO setting (key, value, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, value, _now()),
        )
        conn.commit()
    finally:
        conn.close()
