"""把 LLM Wiki 暴露成 MCP 工具（stdio，JSON-RPC 2.0，按行分隔）。

给 Hermes / DSH 这类 agent 直接调用：查页、读页、看关系。不需要 HTTP 端口，
stdio 起来就是一个 MCP server：

    {"jsonrpc":"2.0","id":1,"method":"tools/list"}

工具的返回统一是 MCP 的 content[].text（JSON 字符串），方便调用方直接解析。
"""

from __future__ import annotations

import json
import sys

from app.services import kb_store, kb_wiki

PROTOCOL_VERSION = "2024-11-05"

TOOLS = [
    {
        "name": "wiki_search",
        "description": "在 LLM Wiki 里按关键词找页面，返回 slug、标题、质量分与来源数。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "关键词，支持中文"},
                "limit": {"type": "integer", "default": 5},
            },
            "required": ["q"],
        },
    },
    {
        "name": "wiki_read",
        "description": "按 slug 读取一篇 wiki 页的 Markdown 正文。",
        "inputSchema": {
            "type": "object",
            "properties": {"slug": {"type": "string"}},
            "required": ["slug"],
        },
    },
    {
        "name": "wiki_relations",
        "description": "读取一篇 wiki 页的关系（出边/入边）与来源列表。",
        "inputSchema": {
            "type": "object",
            "properties": {"slug": {"type": "string"}},
            "required": ["slug"],
        },
    },
]


def _text(payload) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}


def call_tool(name: str, arguments: dict) -> dict:
    if name == "wiki_search":
        query = str(arguments.get("q") or "").strip()
        limit = int(arguments.get("limit") or 5)
        result = kb_store.wiki_article_list(q=query, limit=max(1, min(limit, 20)))
        items = [
            {
                "slug": item["slug"],
                "title": item["title"],
                "kind": item["kind"],
                "quality": round(float(item.get("quality") or 0), 2),
                "sources": item["source_count"],
                "overview": (item.get("overview") or "")[:160],
            }
            for item in result["items"]
        ]
        return _text({"query": query, "total": result.get("total", len(items)), "items": items})

    if name == "wiki_read":
        slug = str(arguments.get("slug") or "").strip()
        detail = kb_store.wiki_article_detail(slug)
        if not detail:
            return _text({"ok": False, "error": f"没有这篇：{slug}"})
        return _text({
            "ok": True,
            "slug": slug,
            "title": detail["title"],
            "kind": detail["kind"],
            "quality": round(float(detail.get("quality") or 0), 2),
            "sources": [src["path"] for src in detail.get("sources") or []],
            "markdown": detail.get("body_md") or "",
        })

    if name == "wiki_relations":
        slug = str(arguments.get("slug") or "").strip()
        detail = kb_store.wiki_article_detail(slug)
        if not detail:
            return _text({"ok": False, "error": f"没有这篇：{slug}"})
        return _text({
            "ok": True,
            "slug": slug,
            "out": kb_store.wiki_relations(slug),
            "in": kb_store.wiki_relations(slug, incoming=True),
            "labels": kb_wiki.RELATION_LABELS,
        })

    return _text({"ok": False, "error": f"未知工具：{name}"})


def handle(request: dict) -> dict | None:
    method = request.get("method")
    request_id = request.get("id")
    if method == "initialize":
        return {
            "jsonrpc": "2.0", "id": request_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "dsh-kb-wiki", "version": "1.0.0"},
            },
        }
    if method in ("notifications/initialized", "initialized"):
        return None
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = request.get("params") or {}
        name = params.get("name") or ""
        arguments = params.get("arguments") or {}
        try:
            result = call_tool(name, arguments if isinstance(arguments, dict) else {})
        except Exception as exc:  # noqa: BLE001 - 工具内部错误要回给调用方
            result = _text({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]})
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    return {
        "jsonrpc": "2.0", "id": request_id,
        "error": {"code": -32601, "message": f"method not found: {method}"},
    }


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError:
            sys.stdout.write(json.dumps({
                "jsonrpc": "2.0", "id": None,
                "error": {"code": -32700, "message": "parse error"},
            }) + "\n")
            sys.stdout.flush()
            continue
        response = handle(request if isinstance(request, dict) else {})
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
