"""命令行生成 LLM Wiki 文章：给 Hermes / 运维直接调用（不依赖 DSH 登录）。

用法：
    python -m app.cli_wiki --stats            # 文章进度与候选
    python -m app.cli_wiki --limit 2          # 补写最多 2 篇（hash 命中跳过）
    python -m app.cli_wiki --slug topic-a股市场全景 --force   # 重写指定文章
    python -m app.cli_wiki --list             # 列出候选（按覆盖篇数倒序）
    python -m app.cli_wiki --backfill-quality # 给旧文章补算质量分
    python -m app.cli_wiki --backfill-structural # 重算结构关系（narrows / supersedes）
    python -m app.cli_wiki --sync-dir        # 重建磁盘 wiki 目录（清孤儿文件）
    python -m app.cli_wiki --backfill-links   # 给旧文章补「相关页面」互链
    python -m app.cli_wiki --lint --fix       # 体检并自愈（归档无来源页、标 stale）
"""

from __future__ import annotations

import argparse
import json
import sys

from app.services import kb_ai, kb_store, kb_wiki


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="知识库 LLM Wiki 文章生成（DSH 默认模型）")
    parser.add_argument("--limit", type=int, default=1, help="本批生成篇数")
    parser.add_argument("--slug", type=str, default="", help="只生成/重写这一篇")
    parser.add_argument("--force", action="store_true", help="hash 命中时也重写")
    parser.add_argument("--stats", action="store_true", help="只打印文章进度")
    parser.add_argument("--list", action="store_true", help="列出候选")
    parser.add_argument("--lint", action="store_true", help="体检")
    parser.add_argument("--fix", action="store_true", help="配合 --lint：自动修安全项")
    parser.add_argument("--backfill-quality", action="store_true", help="补算质量分")
    parser.add_argument("--backfill-links", action="store_true", help="补相关页面互链")
    parser.add_argument("--backfill-relations", action="store_true", help="补有类型的关系")
    parser.add_argument("--backfill-anchors", action="store_true", help="补引用块锚点")
    parser.add_argument("--backfill-structural", action="store_true", help="重算结构关系（narrows / supersedes）")
    parser.add_argument("--sync-dir", action="store_true", help="重建磁盘 wiki 目录（清孤儿文件 + 索引）")
    parser.add_argument("--dry-run", action="store_true", help="配合 --backfill-*/--sync-dir：只看不写")
    parser.add_argument("--export", type=str, default="", help="导出 markdown zip 到指定路径")
    parser.add_argument("--verify", action="store_true", help="回验词条（配合 --slug 或按 --limit 批量）")
    parser.add_argument("--resolve-questions", action="store_true", help="尝试消解 open questions")
    parser.add_argument("--build-notes", action="store_true", help="抽取来源笔记（单写者）")
    parser.add_argument("--organize", action="store_true", help="来源笔记抽取 + 合并进受影响词条")
    parser.add_argument("--escalations", action="store_true", help="列出未解决冲突 / 未决问题 / 过期词条")
    parser.add_argument("--conflicts", action="store_true", help="列出结构化冲突")
    parser.add_argument("--questions", action="store_true", help="列出缺口（open questions）")
    parser.add_argument("--facts", type=str, default="", help="查看一篇词条的事实/缺口/冲突")
    parser.add_argument("--ask", type=str, default="", help="Wiki-only 问答")
    parser.add_argument("--eval", type=str, default="", help="A/B 评估：问题 JSON 文件路径")
    parser.add_argument("--budget", type=int, default=0, help="本次运行 token 预算；0 用配置默认")
    args = parser.parse_args(argv)

    if args.stats:
        print(json.dumps({"stats": kb_wiki.stats(), "model": kb_ai.model_label()}, ensure_ascii=False))
        return 0
    if args.list:
        print(json.dumps({"candidates": kb_wiki.candidates(limit=30)}, ensure_ascii=False))
        return 0
    if args.lint:
        print(json.dumps(kb_wiki.lint(fix=args.fix), ensure_ascii=False))
        return 0
    if args.backfill_quality:
        print(json.dumps(kb_wiki.backfill_quality(), ensure_ascii=False))
        return 0
    if args.backfill_links:
        print(json.dumps(kb_wiki.backfill_links(), ensure_ascii=False))
        return 0
    if args.backfill_relations:
        print(json.dumps(kb_wiki.backfill_relations(), ensure_ascii=False))
        return 0
    if args.backfill_anchors:
        print(json.dumps(kb_wiki.backfill_anchors(), ensure_ascii=False))
        return 0
    if args.backfill_structural:
        print(json.dumps(kb_wiki.backfill_structural_relations(dry_run=args.dry_run), ensure_ascii=False))
        return 0
    if args.sync_dir:
        print(json.dumps(kb_wiki._sync_wiki_dir(dry_run=args.dry_run), ensure_ascii=False))
        return 0
    if args.export:
        data, info = kb_wiki.export_markdown_zip()
        with open(args.export, "wb") as handle:
            handle.write(data)
        print(json.dumps({"ok": True, "path": args.export, **info}, ensure_ascii=False))
        return 0
    if args.escalations:
        print(json.dumps(kb_wiki.escalations(limit=max(1, args.limit)), ensure_ascii=False))
        return 0
    if args.conflicts:
        print(json.dumps(
            {"ok": True, "items": kb_wiki.list_conflicts(statuses=("open",), limit=max(1, args.limit))},
            ensure_ascii=False,
        ))
        return 0
    if args.questions:
        print(json.dumps(
            {"ok": True, "items": kb_wiki.list_questions(limit=max(1, args.limit))},
            ensure_ascii=False,
        ))
        return 0
    if args.facts:
        detail = kb_wiki.article_detail(args.facts)
        if not detail:
            print(json.dumps({"ok": False, "error": f"wiki 文章不存在：{args.facts}"}, ensure_ascii=False))
            return 1
        print(json.dumps(
            {
                "ok": True,
                "slug": args.facts,
                "facts": detail.get("facts") or [],
                "fact_history": detail.get("fact_history") or [],
                "questions": detail.get("questions") or [],
                "conflicts": detail.get("conflicts") or [],
                "verification": detail.get("verification"),
            },
            ensure_ascii=False,
        ))
        return 0
    if not kb_ai.is_configured():
        print(json.dumps({"ok": False, "error": "AI 未配置：缺少 DSH AI 桥密钥（server/.ai-secret）"}, ensure_ascii=False))
        return 2

    kb_store.sync()
    budget = args.budget or None
    try:
        if args.verify:
            print(json.dumps(
                kb_wiki.verify_pages(
                    limit=max(1, args.limit), slug=args.slug.strip(), force=args.force,
                    budget_tokens=budget,
                ),
                ensure_ascii=False,
            ))
            return 0
        if args.resolve_questions:
            print(json.dumps(
                kb_wiki.resolve_questions(
                    limit=max(1, args.limit), slug=args.slug.strip(), budget_tokens=budget
                ),
                ensure_ascii=False,
            ))
            return 0
        if args.build_notes:
            print(json.dumps(
                kb_wiki.build_notes(limit=max(1, args.limit), force=args.force, budget_tokens=budget),
                ensure_ascii=False,
            ))
            return 0
        if args.organize:
            print(json.dumps(
                kb_wiki.organize(limit=max(1, args.limit), force=args.force, budget_tokens=budget),
                ensure_ascii=False,
            ))
            return 0
        if args.ask:
            print(json.dumps(
                kb_wiki.ask_wiki(args.ask, limit=max(1, min(args.limit, 10)), budget_tokens=budget),
                ensure_ascii=False,
            ))
            return 0
        if args.eval:
            with open(args.eval, "r", encoding="utf-8") as handle:
                raw = json.load(handle)
            if isinstance(raw, dict):
                raw = raw.get("questions") or raw.get("queries") or []
            questions_in = [
                str(item.get("question") if isinstance(item, dict) else item)
                for item in raw
                if str(item.get("question") if isinstance(item, dict) else item).strip()
            ]
            if not questions_in:
                print(json.dumps({"ok": False, "error": "评估文件里没有问题"}, ensure_ascii=False))
                return 2
            print(json.dumps(
                kb_wiki.evaluate_wiki(questions_in, limit=max(1, min(args.limit, 10)), budget_tokens=budget),
                ensure_ascii=False,
            ))
            return 0
        if args.slug:
            result = kb_wiki.generate(args.slug.strip(), force=args.force, budget_tokens=budget)
        else:
            result = kb_wiki.build_pending(limit=max(1, args.limit), force=args.force)
    except kb_wiki.WikiError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
