#!/usr/bin/env python3
"""为 Wiki v3 浏览器验收准备隔离数据（临时目录，不碰生产库）。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERVER_DIR = HERE.parent / "server"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    args = parser.parse_args()
    root = Path(args.root).resolve()
    reports = root / "reports"
    data = root / "data"
    wiki = root / "wiki"
    graph = root / "graph"
    blobs = root / "blobs"
    for folder in (reports, data, wiki, graph, blobs):
        folder.mkdir(parents=True, exist_ok=True)
    os.environ.update(
        {
            "KB_REPORTS_DIR": str(reports),
            "KB_DATA_DIR": str(data),
            "KB_WIKI_DIR": str(wiki),
            "KB_WIKI_ARTICLES_DIR": str(wiki),
            "KB_GRAPH_DIR": str(graph),
            "KB_BLOB_DIR": str(blobs),
            "KB_BLOB_KEY_FILE": str(root / "kb-blob.key"),
            "KB_COS_ENV": str(root / "no-cos.env"),
            "KB_AI_SECRET_FILE": str(root / "no-ai-secret"),
            "KB_PUBLIC_BASE_URL": "https://example.test/kb-public",
            "KB_AI_AUTO": "0",
            "KB_AI_ON_INGEST": "0",
            "KB_WIKI_AUTO": "0",
            "KB_WIKI_ON_INGEST": "0",
            "KB_GRAPH_AUTO": "0",
            "KB_EMBED_ENABLED": "0",
            "KB_SYNC_ENABLED": "0",
            "KB_GRAPH_TOPIC_MIN_REPORTS": "2",
        }
    )
    if str(SERVER_DIR) not in sys.path:
        sys.path.insert(0, str(SERVER_DIR))

    (reports / "20261201").mkdir(parents=True, exist_ok=True)
    (reports / "20261130").mkdir(parents=True, exist_ok=True)
    (reports / "20261201" / "market.html").write_text(
        "<!DOCTYPE html><html><head><meta charset='UTF-8'><title>两融观察 2026-12-01</title></head>"
        "<body><h1>两融观察</h1><p>12月1日两融余额升至2.18万亿元，半导体净流入27亿元。</p>"
        "<p>市场成交额1.42万亿元，融资余额继续回升。</p></body></html>",
        encoding="utf-8",
    )
    (reports / "20261130" / "market.html").write_text(
        "<!DOCTYPE html><html><head><meta charset='UTF-8'><title>两融观察 2026-11-30</title></head>"
        "<body><h1>两融观察</h1><p>11月30日两融余额为2.10万亿元，杠杆资金偏谨慎。</p></body></html>",
        encoding="utf-8",
    )
    (reports / "20261201" / "semi.html").write_text(
        "<!DOCTYPE html><html><head><meta charset='UTF-8'><title>半导体资金流 2026-12-01</title></head>"
        "<body><h1>半导体资金流</h1><p>半导体板块净流入27亿元，成交额放大。</p></body></html>",
        encoding="utf-8",
    )

    from app.services import kb_block, kb_store, kb_wiki
    from app.services.kb_store import wiki_ext

    kb_store.sync(force=True)
    paths = ["20261201/market.html", "20261130/market.html", "20261201/semi.html"]
    for path in paths:
        kb_block.rebuild(path)
    sources = [
        {"path": "20261201/market.html", "title": "两融观察 2026-12-01", "date": "2026-12-01"},
        {"path": "20261130/market.html", "title": "两融观察 2026-11-30", "date": "2026-11-30"},
        {"path": "20261201/semi.html", "title": "半导体资金流 2026-12-01", "date": "2026-12-01"},
    ]
    slug = "topic-两融余额"
    body = (
        "# 两融余额观察\n\n"
        "## 最新数据\n\n"
        "12月1日两融余额升至 2.18 万亿元[1]。\n\n"
        "## 行业资金\n\n"
        "半导体净流入 27 亿元[3]。\n"
    )
    anchors = kb_wiki.compute_anchors(body, sources)
    kb_store.save_wiki_article(
        slug,
        title="两融余额观察",
        kind="topic",
        subject="两融余额",
        overview="两融余额从 2.10 万亿元升至 2.18 万亿元，半导体资金回流。",
        body_md=body,
        source_hash="h-wiki-v3-seed",
        sources=sources,
        model="seed",
        takeaways=2,
        quality=0.86,
        changes=["seed：建立两融余额词条"],
        links=[],
        relations=[],
        citation_anchors=anchors,
        source_hashes={},
    )
    kb_wiki.save_facts(
        slug,
        [
            {"claim": "两融余额", "value": "2.10", "unit": "万亿元", "basis": "期末",
             "period": "日", "source": 2, "as_of": "2026-11-30"},
            {"claim": "两融余额", "value": "2.18", "unit": "万亿元", "basis": "期末",
             "period": "日", "source": 1, "as_of": "2026-12-01"},
        ],
        sources,
    )
    kb_wiki.save_questions(
        slug,
        ["两融余额的口径是融资余额还是融资融券合计？", "半导体净流入的统计口径是什么？"],
        sources,
    )
    kb_wiki.save_conflicts(
        slug,
        [{
            "topic": "两融余额",
            "claim_a": "11月30日为 2.10 万亿元",
            "claim_b": "12月1日为 2.18 万亿元",
            "source_a": 2,
            "source_b": 1,
            "evidence": "两篇口径相同但日期不同（应作为时间序列，不是冲突）",
        }],
        sources,
    )
    wiki_ext.save_wiki_verification(slug, "h-wiki-v3-seed", "seed-model", 1, "seed 回验：已核对两处关键数字")
    run = kb_wiki.runs.start("verify", article_slug=slug, total=1, budget_tokens=1200)
    kb_wiki.runs.finish(run, "done", detail={"seed": True})
    kb_store.wiki_log_change(slug, "verify", "seed 回验完成")
    kb_wiki._sync_wiki_dir()
    print(json.dumps({"ok": True, "root": str(root), "slug": slug}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
