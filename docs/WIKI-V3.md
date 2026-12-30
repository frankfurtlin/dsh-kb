# LLM Wiki v3：从 dsh-knowledge-wiki 吸收的编译纪律

2026-12-28 落地。目标不是换掉原有 Wiki，而是在原文输入、回验、事实有效期、缺口/冲突、来源笔记、
运行账本和查询评估七处补上「可核对」的纪律。原有 `[n]` 引用、版本历史、质量分、关系、lint 继续有效。

## 流程

```
报告 → 原文块节选（sources.source_text） ─┐
       来源笔记（notes.build_notes）      ├→ generate → 词条 + facts/questions/conflicts
                                          │      ↓
                                   verify（拿原文回验：patch / facts / questions / conflicts）
                                          ↓
                              facts（有效区间/取代）· questions（消解）· conflicts（保留双方）
                                          ↓
                    escalations（未解决冲突/未决问题/过期/缺来源）· index/log/export
                                          ↓
                    ask_wiki（Wiki-only 引用校验） ↔ evaluate_wiki（vs 报告 RAG 基线）
```

每一步写 `wiki_run`（token 为字符估算，AI 桥暂未回传 usage）。

## 配置（`server/app/config.py`）

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `KB_WIKI_SOURCE_CHARS` | `2400` | 生成/回验时每篇来源的原文节选上限（不再用 900 字摘要） |
| `KB_WIKI_NOTE_CHARS` | `5000` | 抽取单篇来源笔记时的原文预算 |
| `KB_WIKI_RUN_BUDGET_TOKENS` | `0` | 单次运行 token 预算；0 不限 |
| `KB_WIKI_VERIFY_ON_GENERATE` | 关 | 生成成功后自动回验（默认关，避免每次生成多花一次模型调用） |
| `KB_WIKI_MODEL_GENERATE/VERIFY/NOTES/RESOLVE/ORGANIZE/ASK` | 空 | 分阶段模型，格式 `provider/model`；留空跟随 DSH 当前模型 |

`KB_WIKI_VERIFY_ON_GENERATE=1` 时才自动回验；平时在词条页点「回验当前词条」，或跑 CLI/API。

## HTTP API

- `GET  /api/wiki/article/{slug}`：原有字段 + `facts` / `fact_history` / `questions` / `conflicts` / `verification`
- `GET  /api/wiki/facts/{slug}`：只看一篇的事实/历史/缺口/冲突/回验
- `POST /api/wiki/verify` `{slug?, limit?, force?, budget_tokens?}`：单篇或批量回验
- `GET  /api/wiki/questions`、`POST /api/wiki/questions/resolve`：缺口列表 / 消解
- `GET  /api/wiki/conflicts`、`GET /api/wiki/escalations`：结构化冲突 / 待处理汇总
- `POST /api/wiki/notes`、`POST /api/wiki/organize`：来源笔记 / 笔记合并
- `POST /api/wiki/ask` `{question, limit?, budget_tokens?}`：Wiki-only 问答（返回 citations/dangling）
- `POST /api/wiki/eval` `{questions: [...]}`：A/B 评估
- `GET  /api/wiki/runs`：运行账本
- HTML：`/wiki/`、`/wiki/{slug}`、`/wiki/escalations`、`/wiki/escalations.md`、`/wiki/SKILL.md`、`/wiki/_schema.md`

## CLI

```bash
python -m app.cli_wiki --stats
python -m app.cli_wiki --slug topic-两融 --verify --force
python -m app.cli_wiki --verify --limit 3 --budget 20000
python -m app.cli_wiki --build-notes --limit 5
python -m app.cli_wiki --organize --limit 3
python -m app.cli_wiki --resolve-questions --limit 5
python -m app.cli_wiki --escalations
python -m app.cli_wiki --ask "两融余额最近怎么变？"
python -m app.cli_wiki --eval verification/eval/queries.json
```

## 数据表（`kb_store/schema.py`，通过 `kb_store/wiki_ext.py` 读写）

- `wiki_fact`：事实/数值、口径、期间、来源、as-of、valid_from/valid_to、状态 `active|superseded|conflict`
- `wiki_question`：缺口、状态 `open|resolved|unresolvable`、答案与引用 slug（按 `(article_slug, question)` 去重）
- `wiki_conflict`：话题、双方说法/来源、证据、状态 `open|resolved|ignored`
- `wiki_source_note`：按 `source_path` 单写者；存内容指纹、模型、摘要与结构化 payload
- `wiki_run`：运行类型/状态/阶段/total/done/预算/token 估算/详情
- `wiki_verification`：每篇文章最近一次回验的来源指纹、模型、问题数与摘要

## 已知边界

- 生成/回验里的 `facts` 依赖模型输出；没有 `facts` 的旧文章在重新生成或回验前事实表为空。
- 来源笔记目前通过 CLI/API 批量生成（`--build-notes`/`--organize`），不会在每篇生成时自动为 12 篇来源各调一次模型。
- token 账本用字符估算（中文 1 字≈1 token、西文 4 字符≈1 token），AI 桥未返回真实 usage；预算为估算口径。
- `resolve_questions` 只在现有 Wiki 词条内消解，不联网、不重新读全部报告；证据不足会标 `unresolvable`。
- A/B 评估对比 Wiki-only 与原报告 `kb_ask(scope=reports)`，基线 token 未单独记账（只记答案/引用/耗时）。
- 现有 `contradiction_pairs()` 仍保留为「共享来源页面配对」候选；确认后的冲突进 `wiki_conflict`。

## 测试

```bash
cd server && ../.venv/bin/python -m pytest -q tests/test_wiki_v3.py

# 全量回归与浏览器验收（隔离数据目录，不碰生产索引）
cd server && ../.venv/bin/python -m pytest -q
DSH_KB_PYTHON=$PWD/.venv/bin/python node verification/verify-wiki-v3.mjs
```

`test_wiki_v3.py` 覆盖：原文块输入、事实取代/有效区间、同日期冲突、缺口消解、回验 patch+版本、
来源笔记合并、运行账本/预算/分阶段模型、Wiki-only 引用校验、A/B 评估、出现位置锚点与页面/API。

当前全量基线（v0.40.3，2026-12-31）：`pytest` **385 passed**（1 skipped，含 `test_wiki_v3.py` 11 项）；`verify-wiki-v3.mjs`
在 tencentOS 的 Chromium 容器里 **20/20**（隔离临时库 + 种子脚本，验证词条页 / 待处理页 / API / 移动端）。
脚本认 `DSH_KB_PYTHON` 与 `CHROME_PATH`（或 `KB_CHROMIUM`），产物截图在 `verification/shots/wiki-v3/`，
入库的主题截图是 `docs/review-shots/84-wiki-v3-article.png`、`85-wiki-v3-escalations.png`、
`86-wiki-v3-mobile.png`。
