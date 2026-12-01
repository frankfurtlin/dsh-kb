"""命令行块索引：把报告原文切成可定位的块，并补块向量。

用法：
    python -m app.cli_trace --build            # 给还没建块索引的报告补建
    python -m app.cli_trace --build --force    # 全量重建
    python -m app.cli_trace --embed --limit 800
    python -m app.cli_trace --stats
"""

from __future__ import annotations

import argparse
import json

from app.services import kb_block, kb_store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="知识库块级索引（检索结果连回原文）")
    parser.add_argument("--build", action="store_true", help="补建块索引")
    parser.add_argument("--embed", action="store_true", help="补块向量")
    parser.add_argument("--limit", type=int, default=0, help="本批最多处理多少篇/多少块")
    parser.add_argument("--force", action="store_true", help="已建的也重建")
    parser.add_argument("--path", type=str, default="", help="只处理这一篇（reports/ 相对路径）")
    parser.add_argument("--loop", action="store_true", help="反复补向量直到补齐（长期进程）")
    parser.add_argument("--stats", action="store_true", help="只打印进度")
    args = parser.parse_args(argv)

    if args.stats:
        print(json.dumps({"blocks": kb_block.stats(), "embed": kb_block.block_embed_stats()}, ensure_ascii=False))
        return 0

    if args.path:
        print(json.dumps(kb_block.rebuild(args.path), ensure_ascii=False))
        return 0

    kb_store.sync()
    if args.build:
        result = kb_block.backfill(limit=args.limit or None, force=args.force)
        print(json.dumps({"build": result, "stats": kb_block.stats()}, ensure_ascii=False))
        return 0 if not result.get("failed") else 1

    if args.embed:
        if not args.loop:
            result = kb_block.embed_pending(limit=args.limit or None)
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result.get("ok") else 1
        # 长驻补向量：CLI 每批都重新加载 ONNX 模型（20 秒起步），必须一个进程跑到底。
        import time

        started = time.time()
        while True:
            result = kb_block.embed_pending(limit=args.limit or 2000)
            print(f"{time.time() - started:.0f}s {json.dumps(result, ensure_ascii=False)}", flush=True)
            if not result.get("ok") or result.get("pending", 0) <= 0 or not result.get("embedded"):
                return 0 if result.get("ok") else 1

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
