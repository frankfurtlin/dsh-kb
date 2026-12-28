"""Wiki 运行账本：估算 token、分阶段模型、预算守卫与断点信息。

AI 桥目前不回传 usage；这里用字符估算（中文按 1 字 ≈ 1 token，西文按 4 字符 ≈ 1 token）
记账。预算耗尽时抛 `BudgetExceeded`，调用方保留已完成产物并标记 partial。
"""

from __future__ import annotations

import json
import re
from contextlib import nullcontext

from app import config
from app.services import kb_ai
from app.services.kb_store import wiki_ext

_HAN = re.compile(r"[\u4e00-\u9fff]")


class BudgetExceeded(RuntimeError):
    """当前运行的 token 预算不够了。"""


def estimate_tokens(value: object) -> int:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    if not text:
        return 0
    han = len(_HAN.findall(text))
    other = len(_HAN.sub(" ", text))
    return max(1, han + max(0, other) // 4)


def resolve_stage_model(stage: str) -> tuple[str, str] | None:
    """按 KB_WIKI_MODEL_<STAGE> 解析出 (provider, model)；没有配置返回 None。"""
    models = getattr(config, "WIKI_MODELS", {}) or {}
    override = models.get(stage)
    if not isinstance(override, dict):
        return None
    model = str(override.get("model") or "").strip()
    provider = str(override.get("provider") or "").strip()
    if not model:
        return None
    if not provider:
        base = kb_ai.selected() or {}
        provider = str(base.get("provider") or "")
        if not provider:
            info = kb_ai.status()
            provider = str(info.get("provider") or "")
    return (provider, model) if provider else None


def start(
    kind: str,
    article_slug: str = "",
    *,
    total: int = 0,
    budget_tokens: int | None = None,
    stage: str = "",
) -> dict:
    budget = (
        max(0, int(config.WIKI_RUN_BUDGET_TOKENS))
        if budget_tokens is None
        else max(0, int(budget_tokens))
    )
    run_id = wiki_ext.create_wiki_run(
        kind, article_slug=article_slug, total=total, budget_tokens=budget, stage=stage
    )
    return {
        "id": run_id,
        "kind": kind,
        "article_slug": article_slug,
        "state": "running",
        "stage": stage,
        "total": int(total or 0),
        "done": 0,
        "budget": budget,
        "spent_input": 0,
        "spent_output": 0,
    }


def update(run: dict, **fields) -> None:
    for key in ("state", "stage", "done", "total", "error"):
        if key in fields:
            run[key] = fields[key]
    wiki_ext.update_wiki_run(run["id"], **fields)


def finish(run: dict, state: str = "done", error: str = "", detail: dict | None = None) -> None:
    wiki_ext.finish_wiki_run(run["id"], state, error=error, detail=detail)
    run["state"] = state
    if error:
        run["error"] = str(error)[:1000]


def chat_json(run: dict, stage: str, system: str, user: str, *, max_tokens: int | None = None) -> dict:
    est_in = estimate_tokens(system) + estimate_tokens(user)
    est_out = int(max_tokens or config.WIKI_MAX_TOKENS)
    spent = int(run.get("spent_input") or 0) + int(run.get("spent_output") or 0)
    budget = int(run.get("budget") or 0)
    if budget > 0 and spent + est_in + est_out > budget:
        raise BudgetExceeded(
            f"token 预算不足：已用 {spent} / {budget}，本次预计还需 {est_in + est_out}"
        )
    target = resolve_stage_model(stage)
    context = kb_ai.model_override(*target) if target else nullcontext()
    with context:
        data = kb_ai.chat_json(system, user, max_tokens=max_tokens)
    out_tokens = estimate_tokens(data)
    wiki_ext.add_wiki_run_usage(run["id"], est_in, out_tokens, stage)
    run["spent_input"] = int(run.get("spent_input") or 0) + est_in
    run["spent_output"] = int(run.get("spent_output") or 0) + out_tokens
    run["stage"] = stage
    return data


def list_runs(limit: int = 20, kind: str = "", article_slug: str = "") -> list[dict]:
    return wiki_ext.wiki_runs(limit=limit, kind=kind, article_slug=article_slug)
