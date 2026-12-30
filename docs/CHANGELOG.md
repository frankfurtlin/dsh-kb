# 变更记录

当前设计规范见 [DESIGN.md](DESIGN.md)；测试与验收见 [TESTING.md](TESTING.md)。
本文件从旧 `DESIGN.md` 拆出，保留界面、主题与交互的设计变更记录（按版本倒序）。

## v0.40.3 · 视图状态缓存、DSH 0.3 兼容与触发器自升级（2026-12-31）

v0.40.2 验证后处理的残余项，不新增页面。

- **DSH 0.3 / 0.2.3 登录服务兼容**：`rejectUnprivileged` 在读取
  `connection:authentication`（0.4+）失败后回退到 `connection.authentication`
  （0.3 / 0.2.3），有 `connection.requestRejection` 的旧版仍优先使用旧路径。
  `verify-auth` 新增点号服务的放行 / 拒绝用例；0.3 形状的 fake ctx 现在放行有效 peer，
  缺服务仍按 401 fail-closed。README / threat model / 源码注释同步修正了此前
  “DSH ≤0.3 用 requestRejection”的不准确描述。
- **view 筛选缓存随状态失效**：新增 `state_version` 表与 reports
  `read / starred / later / public` 的 UPDATE 触发器；带 `view` 筛选的问答缓存 /
  问答卡指纹改为“知识版本 + 状态版本”，普通缓存仍不因阅读状态变化失效。缓存查找、
  保存、`/qa/cards`、卡片列表、统计与过期清理统一按每张卡片的筛选计算复合指纹；
  新增回归测试覆盖已读后 view 缓存失效、非 view 缓存仍命中、清理后重新命中。
- **触发器定义自动升级**：版本触发器安装改为比较规范化后的 SQL，并在同名旧定义
  变化时删旧建新；缺失触发器 / 版本行继续自愈，稳态仍只读。新增状态触发器与
  同名旧定义回归断言。临时复制生产库验证可创建 `state_version`、22 个触发器与种子行。
- **旧轮分块 SSE 验收**：`verify-app` 的旧空态轮“扩大范围”改用页内 fetch 包装返回
  分块 `ReadableStream` SSE，断言 `done` 之前旧轮自己的答案容器已显示片段、最新轮未被
  污染；随后仍验证请求体与最终状态。主应用验收增至 242 项。
- **有状态面板脚本保护**：`verify-dsh.mjs` 补齐缺失的 `resolve` 导入，启动浏览器前
  要求显式 `--allow-writes`，无参数时退出 2 并提示只读冒烟脚本；`npm run check`
  纳入其语法检查。文档明确它只能对隔离 DSH 实例运行。
- **测试基线**：`npm run check` 通过（`verify-auth` 36/36）；`pytest` **385 passed
  （1 skipped）**；`verify-app` **242/242**；`verify-graph` 12/12；
  `verify-wiki-v3` 20/20；`verify-trace` 26/26；`verify-proxy` 12/12；真实模型冒烟
  6/6；真实 DSH 只读面板冒烟 6/6。版本升至 0.40.3，文档同步 README / README.zh /
  DESIGN / TESTING / verify / threat-model / GLOSSARY / PRODUCT / WIKI-V3。

## v0.40.2 · 知识版本边界、输入校验与真实 DSH 只读验收（2026-12-30）

v0.40.1 的收尾补丁，不新增页面与接口。

- **知识版本覆盖标签关系**：`report_tags` 纳入触发器维护的 `knowledge_version`
  （insert / update / delete 三条，触发器共 21 条）。标签合并、标签写入或关系删除
  即使没有改动 `reports.tags`，也会让旧问答缓存失效；阅读状态、观看计数、向量与
  同值写仍不推进版本。
- **稳态连接不再抢写锁**：`_ensure_knowledge_triggers` 先读 `sqlite_master` 与
  `knowledge_version`，齐全即直接返回；只有缺失时才补建并写种子行。`_backfill_meta`
  在时间戳、规则列与标签关系都齐备时不再执行任何 UPDATE；规则列仅在源字段非空
  （`category != ''` / `series != ''`）时回填，空系列不再被误判为待迁移。
- **标签增量维护**：`_rebuild_report_tags` 只删除 / 插入 / 更新有差异的关系与来源，
  避免无变化重建反复触发版本。`kb_tags._move_relations` 不再依赖
  `conn.total_changes`（触发器会污染计数），改为显式 COUNT 待新增的关系，
  合并结果 `moved` 恢复准确。
- **输入边界**：`/qa/feedback` 与 `/qa/cards` 的 `turn_id`、`replace_turn_id` 限制在
  `1..2^63-1`，超范围或非法值返回结构化 400 / 视为未提供；显式字段卡片若 trace 标注
  `source=empty`、`empty` 或 `empty_reason`，按“无证据不能存卡”拒绝。
- **宿主鉴权 fail-closed**：`rejectUnprivileged` 只有 `admission.peer` 为真值才放行；
  `{ peer: null }` 等异常认证结果按 401 处理，`verify-auth` 断言同步。
- **验收可重复**：`verify-app.mjs` 复制生产索引快照后清空临时副本的
  `qa_turn / qa_card / recall_run / recall_case`，避免生产使用后的问答卡 / 会话让
  “无卡 / 首会话”断言漂移；新增旧轮替换时流式片段写回对应轮次的 helper 断言。
  新增 `verify-dsh-smoke.mjs`（`npm run test:dsh-smoke`）：用真实登录 token 只读打开
  真实 DSH 侧栏「知识库」→ `/kb` iframe → 嵌入 Wiki，失败保存截图，不改数据。
- **测试基线**：`pytest` **384 passed（1 skipped）**（新增稳态回填不写库用例）；`npm run check` 通过（`verify-auth`
  34/34）；`verify-app` **241/241**；`verify-graph` 12/12；`verify-wiki-v3` 20/20；
  `verify-trace` 26/26；`verify-proxy` 12/12；真实模型冒烟 6/6；真实 DSH 只读面板
  冒烟 6/6。版本升至 0.40.2，文档同步 README / README.zh / DESIGN / TESTING /
  verify / threat-model / WIKI-V3 / GLOSSARY / docs 索引。

## v0.40.1 · 问答运营的可靠性、宿主鉴权与验证收敛（2026-12-30）

v0.40.0 之后的补丁，不新增页面，重点是边界语义、数据正确性和可重复验收。

- **轮次原位更新与历史**：`/api/kb/ask` 与 `/api/kb/ask/stream` 增加可选
  `replace_turn_id`。重新生成、扩大范围、清除筛选在同一 session 的原轮上更新：
  保留 turn id / created_at、重置反馈、不追加重复轮次；替换旧轮只带它之前的
  最多 3 轮作为上下文。错误 session / 不存在的 turn 退回新增。审计 `qa_ask` 增加
  `replaced` 字段。
- **旧空态与空答案**：多轮线程里点击较早空态卡片的三个出口作用于被点击的那一轮；
  无证据 / 错误 / 空白答案轮不显示保存 Wiki / 问答卡入口，保存函数自身也拒绝空答案。
  空证据的 `trace.source` 改为 `empty`，前端显示「证据不足，未生成结论」，不再称「模型作答」。
- **知识指纹与缓存**：`qa_knowledge_stamp` 从全表散列改为 SQLite 触发器维护的
  `knowledge_version`（18 个触发器，覆盖 reports 含 channel、wiki_article /
  wiki_page / wiki_fact / wiki_question / wiki_conflict；已读 / 收藏 / 观看计数 /
  同值写不推进版本）。缓存查找前 `sync(force=True)`；生成前后各读一次指纹，
  生成期间知识变化则跳过写缓存；保存后清理过期缓存并保留最近 200 条，FAQ 不清理；
  缓存 / FAQ 命中时 `model` 为空（未调用模型），旧 64 位十六进制 stamp 自然失效。
- **问答卡校验与错误形态**：新增 `server/app/services/kb_qa.py`，对显式字段与
  turn 派生字段走同一套校验：问题 ≤ 2000 字、答案 ≤ 50000 字、引用 ≤ 20 条、
  引用与装配结构安全归一化，`citation_check` 由服务端按最终答案 / 引用重算，读侧
  再对旧库坏结构做兜底。空证据 turn 不能存卡；问题超过 2000 字返回结构化错误；
  `/qa/cards/{id}` 与 `/recall/cases/{id}` 的非法路径 ID 返回 400 结构化错误。
- **召回与编译同口径**：召回评测与普通召回共用同一套块分数、fallback 分数与
  `min_score` 过滤；编译验收改为断言补块真实落块、重建图谱真实出现新实体页。
- **宿主鉴权修复（重要）**：当前 DSH 的 webserver 对注册路由默认 required auth，
  `dsh-kb` 的 `/kb` 路由此前未声明 `auth`，导致不带浏览器 cookie 的内部 AI 桥在进入
  插件前被 401 拒绝，真实模型不可用。`lib/index.js` 的 `/kb` 路由改为
  `auth: 'anonymous'`，由插件自身的 `rejectUnprivileged` 继续对浏览器请求做
  Host/Origin + 登录校验；AI 桥仍只接受回环 + `x-kb-ai-secret`。真实登录访问 `/kb/`
  验证 200，未登录仍是插件自己的 401。`verify-proxy` 增加路由 auth 断言。
- **验证与操作**：`verify-app.mjs` 增加真实嵌入 iframe 的 Wiki → 关联图谱 →
  「用图谱提问」链路（不再手动 `postMessage`），并覆盖旧空态索引、`replace_turn_id`、
  空态隐藏保存、引用路径不进入内联 JS、问题 maxlength、逐题评测 badge；召回评测断言
  改为检查具体通过徽标。新增 `verification/verify-live.mjs`（`npm run test:live`）：
  临时索引 + 临时报告，经真实 DSH AI 桥完成流式回答、引用 / 四步轨迹、轮次落库、
  同问缓存命中（6 项），不触碰生产索引；`npm run check` 纳入其语法检查。
- **测试基线**：`test_v040_backend.py` 40 项；`pytest` **383 passed（1 skipped）**；
  `verify-app` **240/240**；`verify-proxy` **12/12**；`verify-graph` 12/12；
  `verify-wiki-v3` 20/20；`verify-trace` 26/26；`npm run check` 通过（含 verify-auth
  34/34）；真实模型冒烟 6/6。文档同步 README / README.zh / DESIGN / TESTING /
  verify / threat-model / WIKI-V3；截图 `97`–`106` 已按最终版更新。

## v0.40.0 · 可解释问答、召回评测与编译工作台（2026-12-30）

继续参考 veKnow 体验页 / 体验报告，把问答最后一公里、召回调参与知识操作补齐。新增四张表和若干只读接口，
不改旧表语义、不迁移旧数据；所有动作都可在无模型环境下降级（Wiki 动作除外）。

- **问答可解释**：回答新增可折叠的四步「检索轨迹」（问题解析 / 证据检索 / 证据装配 / 引用校验），
  并展示引用编号校验（越界 / 未标注引用）；无证据时给出扩大范围、清除当前筛选、打开召回测试三个出口。
  流式与非流式接口都返回 `trace`、`citation_check`、`turn_id` 等字段。
- **多轮会话、历史与反馈**：新增 `qa_turn`，同一 `session_id` 的最近 3 轮作为指代消解上下文注入提示词
  （事实仍以本轮片段为准）；右栏变成会话线程，刷新可恢复，「新对话」换新会话号，历史弹层可恢复旧会话；
  每轮提供有用 / 没用反馈（再次点击取消），`POST /api/kb/qa/feedback` 更新轮次并写审计。
- **问答卡与查询缓存**：新增 `qa_card`；答案下方可「存为问答卡」，「更多 → 问答卡」管理 FAQ。
  同一问题（归一文本 + 范围 + 筛选）在无历史的会话里优先命中 FAQ、其次命中自动缓存；缓存保存问答答案与
  证据，重生成 `refresh=true` 绕过；`qa_knowledge_stamp` 按内容指纹失效（覆盖报告、Wiki 文章 / 图谱页与
  事实 / 缺口 / 冲突；已读 / 收藏等状态不算知识变化），自动缓存只在首轮写入，生成期间知识变化时写入旧指纹。
  问答卡过期后不再命中，列表标「已过期」；未命中即重新调用模型并刷新自动缓存。
- **召回测试升级**：支持范围（全部 / 报告 / Wiki / 图谱）、语义权重、最低分与 Top-N；
  最近 50 次自动记入 `recall_run`（可清空），可在「最近测试」恢复参数；
  `recall_case` 保存带预期命中的评测题，`POST /api/kb/recall/eval` 批量跑检索并给出通过 / 未通过 / 未标注。
  `kb_search.search` 增加可选 `semantic_weight`，只影响混合检索，默认权重不变。
- **编译工作台**：编译状态模态新增「补块索引 / 补向量 / 重建图谱 / 生成 Wiki / 回验 Wiki」五个真实动作
  （`POST /api/kb/compile/run`），动作写入 `compile_action` 审计并在模态里列出最近 5 条；AI 未配置时 Wiki
  动作禁用。host 半把该路径加入 180s 长超时。
- **跨视图互跳**：图谱路由支持 `node=<slug>` 深链，节点侧栏新增「用图谱提问」（内嵌走同源 postMessage，
  独立页跳主面板 `?ask=&scope=graph`）；Wiki 词条头按 subject/title 匹配图谱节点后显示「查看关联图谱」。
  主面板处理 `?ask=/?scope=` 与同源 `kb-ask` 消息。
- **审计扩展**：`report_events` 仍为 append-only 的统一审计流，新增问答、反馈、问答卡、召回测试、评测题、
  运行评测、编译动作等 kind；`/api/kb/events` 支持 `kind` 精确过滤，操作记录里翻成中文时间线。
- **移动端修复**：原来 390px 下右侧问答栏作为网格行被主区挤没；补上固定定位的右侧浮层规则，
  问答线程、轨迹、召回高级区在手机宽度下可打开且无横向溢出。
- **测试、版本与文档**：新增 `server/tests/test_v040_backend.py`（24 项）与 `verify-app.mjs` v0.40 段
  （30 项）；`pytest` **367 passed（1 skipped）**、`verify-app` **231/231**、
  `verify-graph` 12/12、`verify-wiki-v3` 20/20、`verify-trace` 26/26、`verify-proxy` 11/11。
  更新 README / README.zh / DESIGN / TESTING / verify / GLOSSARY，新增截图 `97`–`106`。

**验证**：`npm run check` 通过（含 verify-auth 34/34）；`pytest` 367 passed（1 skipped）；
`verify-app` 231/231（tencentOS 远端 Chromium）；`verify-graph` 12/12；`verify-wiki-v3` 20/20；
`verify-trace` 26/26；`verify-proxy` 11/11。

## v0.39.0 · LLM Wiki v3：原文回验、事实有效期与缺口冲突（2026-12-28）

在 v0.38 来源可信度之后，Wiki 吸收 dsh-knowledge-wiki 的编译纪律，把「可核对」补进生成 → 回验 →
事实 / 缺口 / 冲突 → 待处理 → 查询评估整条链。本次同时整理版本号、文档基线并修复一个测试竞态。

**原文输入与独立回验**
- 生成 / 回验改用报告原文块（`kb_block` 节选，默认每篇 2400 字），不再只用 900 字 AI 摘要；
  `KB_WIKI_SOURCE_CHARS`、`KB_WIKI_NOTE_CHARS` 可调。
- 新增独立回验阶段 `kb_wiki/verify.py`：拿原文核对词条正文，返回按小节 patch 加新事实 / 缺口 / 冲突；
  结果写入 `wiki_verification`，来源未变时重复调用跳过。`KB_WIKI_VERIFY_ON_GENERATE` 默认关，
  可在词条页点「回验当前词条」或走 API / CLI。

**事实、缺口、冲突与来源笔记**
- 新表：`wiki_fact`（口径 / 期间 / 来源 / as-of / `valid_from` / `valid_to`，状态
  `active|superseded|conflict`）、`wiki_question`（`open|resolved|unresolvable`）、`wiki_conflict`
  （双方说法与来源、证据、状态）、`wiki_source_note`（按 `source_path` 单写者）、`wiki_run`（运行账本）、
  `wiki_verification`。
- 同 key 的新日期值取代旧值（旧值保留为 superseded），同日期不同值记 conflict 并登记冲突记录；
  词条页显示「当前活跃事实 / 事实历史 / 冲突 / 缺口与未决问题」。
- 新增 `/wiki/escalations` 待处理页：未解决冲突、未决问题、过期 / 缺来源 / 孤儿词条，带批量回验、
  消解缺口、整理来源笔记入口。
- `build_notes` + `organize` 合并层：来源笔记内容指纹不变即跳过，合并进受影响词条（事实走 supersede，
  问题去重）。
- 运行账本 / 预算 / 分阶段模型：`wiki_run` 记录每次生成、回验、笔记、消解、查询与评估；
  `KB_WIKI_RUN_BUDGET_TOKENS` 支持预算耗尽时带产物停止；`KB_WIKI_MODEL_<STAGE>` 可按阶段指定模型。
- Wiki-only 问答 `ask_wiki`（只依据检索到的词条 / 事实 / 冲突 / 未决问题，校验 `[[slug]]` 引用并返回
  dangling）与 A/B 评估 `evaluate_wiki`（对比报告 RAG 基线）。

**接口 / CLI / 页面**
- API 新增：`GET /api/wiki/facts/{slug}`、`POST /api/wiki/verify`、`GET /api/wiki/questions`、
  `POST /api/wiki/questions/resolve`、`GET /api/wiki/conflicts`、`GET /api/wiki/escalations`、
  `POST /api/wiki/notes`、`POST /api/wiki/organize`、`POST /api/wiki/ask`、`POST /api/wiki/eval`、
  `GET /api/wiki/runs`；`GET /api/wiki/article/{slug}` 增补 `facts` / `fact_history` / `questions` /
  `conflicts` / `verification`。
- CLI 增加 `--verify`、`--build-notes`、`--organize`、`--resolve-questions`、`--escalations`、`--ask`、
  `--eval` 等入口；文档新增 [WIKI-V3.md](WIKI-V3.md)，同步 `WIKI-SCHEMA.md` 与 README 文档索引。
- 新截图：`84-wiki-v3-article.png`、`85-wiki-v3-escalations.png`、`86-wiki-v3-mobile.png`。

**测试、版本与整理**
- 新增 `server/tests/test_wiki_v3.py`（11 项）；新增 `verification/verify-wiki-v3.mjs`（隔离数据 20 项）
  与 `verification/seed_wiki_v3.py`。
- 修复 `test_on_ingest` 的竞态：`kb_on_ingest` 把 `task_done()` 移到补写 Wiki 之后并新增 `idle()`，
  测试等待真正空闲；全量 pytest 稳定 **298 passed**（1 skipped）。
- 版本 `0.39.0`；`npm run check` 纳入 `verify-wiki-v3.mjs`，新增 `npm run test:wiki-v3`；
  README / README.zh-CN / DESIGN / TESTING 的版本与测试计数同步。

**验证**：`npm run check` 通过；`pytest` **298 passed**（1 skipped）；`verify-app` **201/201**；
`verify-graph` **12/12**；`verify-trace` **26/26**；`verify-proxy` **11/11**；
`verify-wiki-v3` **20/20**（tencentOS Chromium 容器真实运行）。

## v0.38.0 · 来源可信度与适用范围（2026-12-28）

用户要求把上轮 Handbook 结论里的第 3 条「来源可信度 / 适用范围」落到 dsh-kb，
并把代码与文档整理后提交。实现故意**不用 AI 猜可信度**：信任判断交给人，AI 只负责摘要/分类/标签。

**数据与接口**
- `reports` 新增 `source_credibility`（`high|medium|low|unknown`，默认 `unknown`）与
  `source_scope`（折叠空白后 ≤160 字）；`_ensure_columns` 幂等补列，旧库启动后自动得到 unknown。
- 新增 `POST /api/kb/source-meta`（body `{path, source_credibility?, source_scope?}`）：校验路径与枚举，
  写 `source_meta` 事件（含 before/after）；`/api/kb`、`/api/kb/tree`、`/api/kb/search`、
  `/api/kb/evidence` 与问答 `filters` 支持 `credibility`；`/api/kb/tree` 增加四档全局计数
  `credibilities`；`/api/kb/source` 返回 `credibility` / `scope`。报告 item 全链路带这两个字段。
- 含义（唯一出处）：高=一手/官方或已核对；中=有出处的转述/分析；低=观点/社区/未核；未标=尚未判断。

**界面**
- 侧栏新增「可信度（人工）」四档 chips + 全局计数；选中以 `credibility` 过滤，进入筛选条与保存筛选；
  列表/检索/只看证据/问答「当前筛选」统一携带。
- 报告行非未标时显示 `高可信/中可信/低可信` 徽标；详情抽屉顶部新增「来源可信度」卡（当前值、渠道、
  原始链接、等级 select、适用范围 input、保存）；统一来源片段抽屉显示可信度与适用范围；
  操作记录把 `source_meta` 翻成「来源可信度」并展示前后值。
- 文档：README / README.zh-CN / DESIGN / TESTING 更新；新截图
  `82-source-credibility-drawer.png`、`83-source-credibility-filter.png`。

**测试与验收**
- 新增 `server/tests/test_source_credibility.py`（7 条）：默认 unknown、保存往返与事件、枚举/路径校验、
  scope 截断、列表/树/搜索过滤、问答 filters 归一、来源片段字段。pytest **287 passed**（1 skipped）。
- `verify-app.mjs` 新增 v0.38 段（8 条）：侧栏四档、树计数、默认未标、抽屉保存、计数 +1、列表徽标、
  来源片段显示、筛选带入问答过滤；同时把报告回归为 unknown 清理临时状态。`verify-app` **201/201**；
  `verify-graph` **12/12**、`verify-trace` **26/26**、`verify-proxy` **11/11**。
- `verify-graph.mjs` 支持 `KB_CHROMIUM`（与 verify-app / verify-trace 一致），远程容器可复用系统 Chromium；
  本次四套验收在 tencentOS 的 `webpilot-remote:bookworm` 容器里真实跑过（Chromium + 临时数据目录）。

**验证**：`npm run check`；`pytest` **287 passed**（1 skipped）；`verify-app` **201/201**；
`verify-graph` **12/12**；`verify-trace` **26/26**；`verify-proxy` **11/11**。

## v0.37.1 · 修复知识库滚动后露出空白（2026-12-24）

用户反馈在主面板里往下滚，列表结束后下面还有一大片空白，并伴随知识库顶部内容被卷走。

- **复现与根因**：在真实 DSH 面板中量到 iframe 视口高 858px，`.kb-app` 也正好 858px，但根文档
  `scrollHeight` 是 1914px。主栏 `.kb-main` 虽然是独立滚动容器，其内部列表的布局溢出仍被算进
  根文档的高度；主栏滚到底后滚轮会继续滚外层文档，把整个知识库页面上移，露出 `.kb-app` 下方空白。
  独立打开 `/kb/` 时同样存在（1440×900 视口下根文档 1914px，可滚 1014px），不是 DSH iframe 特有。
- **修复**：桌面（≥861px）给 `.kb-main` 加 `contain: layout paint`，把主栏的布局 / 绘制溢出收回自己的
  滚动容器，根文档高度回到视口高度、滚不动；≤860px 移动端仍保留整页滚动。只改一条 CSS，无 JS / 数据变更。
- **回归**：`verify-app` 四档视口检查新增「外层文档不可滚动」断言（`window.scrollTo` 后 `scrollY` 必须为 0，
  移动端除外），192 → **193** 项；真实 DSH 面板复测根文档 858px、滚轮与 `scrollTo` 均不再移动外层。
  另同步版本号、README / DESIGN / TESTING 与文档基线。

**验证**：`npm run check`；`pytest` **281 passed**；`verify-app` **193/193**；`verify-graph` **12/12**；
`verify-trace` **26/26**；`verify-proxy` **11/11**。

## v0.37.0 · 证据链与可解释检索（2026-12-24）

参考 veKnow 的「来源片段 / 检索范围 / 编译状态 / 审计时间线」交互，把 dsh-kb 的证据链从「回答末尾列标题」
升级为可点开、可限定范围、可解释装配的一整套交互；不改表结构、不迁移数据、不新增模型调用。

- **统一来源片段抽屉**：新增 `server/app/web/static/source-preview.{js,css}`，由主面板与 `page_shell`
  共用（独立 light/dark 变量，不依赖主面板 token 作用域）。问答正文 `[n]`、候选/相关/来源列表、只看证据、
  召回条目、Wiki 来源与正文上标、图谱节点侧栏来源统一用 `data-kb-source data-path` 打开同一抽屉。
  后端新增 `GET /api/kb/source?path=&q=&ord=`：报告按精确 `ord` → 按问题找最佳块 → 首个非空块；Wiki 文章与
  图谱节点返回总览摘录；可打开报告 / Wiki 页或跳到 `/trace` 定位；Esc 只关抽屉（不再连带关掉底下的模态）。
- **问答范围 + 证据装配**：右栏新增「检索范围」选择（全部知识 / 当前筛选 / 仅报告 / 仅 Wiki / 仅图谱）及
  筛选摘要。`/api/kb/ask`、`/api/kb/ask/stream` 与 `/api/kb/evidence` 支持 `scope` / `filters`；
  `/api/kb/search` 补齐 `scope`、`tag`、`channel`；`scope=current` 按左侧分类 / 来源 / 系列 / 标签 / 日期 /
  视图限定报告；没有向量时，Wiki / 图谱范围退回新增的 `lexical_article_search` / `lexical_node_search`。
  回答下方新增「证据装配」：范围、检索模式、候选 / 引用 / 未引用数、来源构成（报告 / Wiki / 图谱）、
  过期文章数、生效筛选；流式首个 `citations` 事件与 `empty` 事件同步携带 `assembly`，引用条目增加
  `kind` 与 `stale`。
- **回答动作**：回答下方补齐「复制答案」「重新生成」「存为 Wiki 页」，均可从键盘 / 触屏触发；空态与
  错误态给出明确中文提示。
- **召回测试**：更多菜单与命令面板新增模态，调用 `GET /api/kb/recall?q=&limit=&mode=`，显示 Top-K 的
  来源类型、日期、命中方式、综合 / 语义 / 词法分数与首选块或摘要；支持模式与条数切换、空态与错误态；
  词法兜底按标题 / 正文命中折算排序分（`1.0 / 0.55`），召回条目也能打开来源片段抽屉。
- **编译状态**：更多菜单 / 命令面板新增只读模态，展示块索引、向量、知识图谱、LLM Wiki 四张卡片与
  「报告 → 切片 → 图谱 → Wiki」编译链；数据来自现有 stats 接口，不触发重编译。
- **操作记录**：更多菜单 / 命令面板新增只读时间线，读取 `/api/kb/events?limit=100`，按日期分组、按
  `report_events.kind` 着色并把入库 / AI 摘要 / 分类 / 状态 / 公开 / 错误 / 移除等 payload 转成人话；
  报告路径可打开详情抽屉。
- **测试与文档**：pytest 新增 `test_kb_evidence.py`（含范围、装配、来源、召回、筛选、过期文章、词法分等）
  共 **281** 项；`verify-app.mjs` 增加 v0.37 段（mock SSE 验证范围 / 装配 / 复制 / 重生成，真实接口验证
  Wiki 来源与上标、召回及空/错态、编译状态、操作记录、移动端）至 **192/192**；`verify-graph.mjs` 新增
  节点侧栏来源抽屉至 **12/12**；同步更新 README / DESIGN / TESTING 与 `docs/review-shots/75`–`81`。

**验证**：`npm run check`；`pytest` **281 passed**；`verify-app` **192/192**；`verify-graph` **12/12**；
`verify-trace` **26/26**；`verify-proxy` **11/11**。

## v0.36.3 · 整理代码与文档（2026-12-23）

- **文档**：`docs/DESIGN.md` 收敛为当前设计规范；历次版本记录拆到本文件；新增 `docs/README.md`
  文档索引（当前规范 / 研究记录 / 历史归档）。README、TESTING 的测试命令与数量对齐当前
  263 pytest / 165 verify-app / 10 verify-graph / 26 verify-trace，并补上 `check-style` 闸门。
- **清理**：删除已退役的 Neural Studio 视觉说明与唯一的 `scripts/fetch-neural-media.sh`
  （v0.35 起界面已不引用对应素材）；`page_shell.py` 的两段首屏引导脚本从内联大长行抽成多行常量；
  删除未使用的 `import re` 等多个模块的死 import、已无引用的 `.graph-cta` / `.vk-side-link` CSS
  和失效的 `border-bottom: 0` 残留；同步 `package-lock.json` 的包版本；验收命令统一显式指定
  `.venv/bin/python`。
- **行为不变**：仅重构、删死代码与整理文档。验证：`npm run check`、`pytest` 全绿、
  `verify-app` 165/165、`verify-graph` 10/10、`verify-trace` 26/26。

## v0.36.2 · 全站取消文字下划线（2026-12-23）

用户反馈首页报告标题、LLM Wiki、知识图谱等多处 hover 出现下划线，要求整个 dsh-kb 都不要文字下划线。
排查发现不是一处样式：Vercel 主题复刻在多个文件里分别写了 hover underline，旧层还残留一批；Wiki / 图谱
的来源链接、toolrow 链接用常驻 `border-bottom` 冒充下划线；文档查看器的原文在 shadow root 里，主样式
够不到。只删当前截图里的几处还会继续漏，因此按「一处规范 + 全站清掉 + 自动化闸门」处理。

**清理的写法（分散在多个样式 / 路由 / 服务文件）**
- 主面板：报告标题 `.kb-item-open:hover`、标签 `button.kb-tag:hover`、搜索结果条目标题、每日回顾「查看」、
  重复整理按钮、问答 / 引用里的 `.kb-linkbtn:hover` 下划线全部去掉；改为 hover 变 ink / 品牌色。
- Wiki：词条标题、目录、来源链接、`.card-link`、`.linkbtn`（history 弹层）的下划线与 dotted / solid 底边
  全部去掉；`.wiki-reader .toc a`、`.sources a` 只保留颜色变化。
- 图谱与节点页：toolrow「节点索引」的常驻底边、图谱 banner 链接、右侧节点卡 `.vk-side-link`、旧
  `.graph-cta`、节点 Markdown 正文链接的 underline / border-bottom 全部去掉。
- 追溯页：`.tr-doc-meta a:hover` 的 underline 改为颜色变化。
- 文档查看器：`.doc-md a:hover` 去掉 underline；shadow root 渲染的原生 HTML 报告给每个 `<a>` 写内联
  `text-decoration: none !important`，覆盖原文 CSS 的 hover 下划线。
- 公开页（`public_site.py`）与剪藏页（`kb_clip.py`）：各自的独立内联 CSS 都加全状态 `a` 重置，不依赖
  tokens.css。
- 全局兜底：`tokens.css` 末尾加 `a, a:link, a:visited, a:hover, a:focus, a:active { text-decoration: none !important; }`。
- **保留**：diff 的 `line-through` 删除线（语义不是下划线）；卡片 / 胶囊按钮外框、列表分隔线、键盘焦点环。

**规范与闸门**
- `docs/DESIGN.md` 新增「文字与链接（强制）」；以后新页面 / 新组件不得使用 underline、`border-bottom`
  模拟下划线或 `<u>`，hover 必须改用颜色 / 底色反馈。
- 新增 `verification/check-style.mjs` 并接入 `npm run check`：静态扫描样式、路由内联 CSS、模板与脚本，
  拦截 underline 声明、`text-underline-offset`、交互态 `border-bottom`、锚点选择器下划线底边与 `<u>`。
- `verify-app.mjs` 新增 P15：在真实浏览器里逐个 hover 主面板标题 / 标签、Wiki 词条标题 / 目录 / 来源 /
  正文引用、图谱 toolrow 链接，断言 computed `text-decoration-line` 不含 underline 且无链接底边。
  临时库里 Wiki 链路会正常导航到文章再验证。

**验证**：`npm run check`（含 style 闸门）、`pytest` 全绿、`verify-app` **165/165**、`verify-graph 10/10`、
`verify-trace 26/26`；并用 Playwright 对生产页的首页标题 / 标签、Wiki 文章来源与引用、图谱 toolrow、
追溯页、公开页逐个真实 hover 抽查，均为 `text-decoration-line: none`、链接无底边（公开页卡片 / 胶囊
自身外框保留）。文档查看器、剪藏页与原文 shadow root 的重置由 `check-style.mjs` 静态闸门兜底。

截图：`docs/review-shots/72-no-underline-main.png`（首页标题 hover）、`73-no-underline-wiki.png`（Wiki 词条标题
hover）、`74-no-underline-graph.png`（图谱 toolrow 链接 hover）——均为真实 hover 态：文字变蓝、无下划线。

## v0.36.1 · 图谱 / Wiki 在主界面内切换，保留原侧栏（2026-12-23）

用户反馈：点击侧栏「知识图谱」「LLM Wiki」时，整个页面被带独立导航的外壳替换，筛选侧栏「被动换掉」。
v0.36 的整页外壳单独看是对的，但它把「主界面导航」误当成了「子页自己的导航」。修复方向是保留主侧栏，
只切换中间主区。

**实现**
- 主面板工具栏增加隐藏的「← 返回报告」按钮（`.kb-explore-back`），主区末尾增加内嵌容器
  `#kb-explore-view` + `#kb-explore-frame`。
- `kbBindExplore()` 在 document 捕获阶段拦截指向 `graph/`、`wiki/` 的内部链接：侧栏「探索」入口、
  搜索结果里的 Wiki / 图谱条目、命令面板的「知识图谱 / LLM Wiki」都走同一条路。带修饰键或
  `target=_blank` 的链接继续按浏览器默认行为打开整页。
- `kbOpenExplore(kind, url)` 给子页加 `embed=1`，只在主区 iframe 里加载；同时给 `.kb-app` / `.kb-main`
  加 `is-exploring`：
  - 主侧栏不隐藏、不重绘，宽度和 DOM 原样；
  - 报告搜索栏和「添加 / 更多」暂时隐藏，工具栏只留「返回报告」与面包屑；
  - 右侧问答栏在本视图内临时隐藏，释放中间宽度（关闭后恢复原状态）；
  - 主区报告列表等兄弟节点隐藏，iframe 占满剩余高度；关闭时恢复原滚动位置。
- 子页通过 `embed=1`（或 iframe 的 `name="kb-explore"`）在 `<html>` 上加 `vk-embedded`：
  只隐藏子页自己的 `.vk-sidebar` / `.vk-topbar`，正文、页头、图谱画布、Wiki 列表/阅读器不变。
  子页内所有内部链接由共享脚本补 `embed=1`，所以点「节点索引」「打开节点页」、Wiki 词条、图谱侧栏
  链接时仍留在内嵌视图里。
- 主侧栏任意筛选 / 视图按钮点击（`.kb-explore` 链接除外）会先关闭内嵌视图再执行原筛选逻辑；主题切换
  由 MutationObserver 同步重载内嵌页。移动端给 `is-exploring` 补了 100vh / 单行 grid，iframe 不再只有
  150px 高；iframe 最大高度在四档视口下通过。
- 真实主界面截图替换为「侧栏仍在」的版本；直接打开 `/graph/`、`/wiki/` 仍可看到完整外壳。
- 自动化回归：`verify-app` 增加两条 P14 断言（主侧栏宽度 / 导航项数 / 分类数在进入图谱和 Wiki 前后
  一致，内嵌页处于 `vk-embedded`，返回后列表与搜索恢复）；现为 **164/164**。

**验证**：`npm run check`、`pytest` 全绿、`verify-app 164/164`、`verify-graph 10/10`、`verify-trace 26/26`；
截图 `58-veknow-graph-canvas.png`、`59-veknow-wiki.png`、`63`–`71` 系列都改为侧栏保留的内嵌视图。

## v0.36.0 · 紧凑报告行 + 图谱 / Wiki 全页复刻（2026-12-23）

**报告列表（主面板）**
- `.kb-item` 从「顶部徽标 + 标题 + 3 条要点 + 标签 + 分隔 footer」约 170px 的卡片，收成三行约 **87px**
  （1440px；390px 约 99px）：
  1. 标题（14px/600）+ 右侧 28px 图标操作（收藏、打开原文）；文案仍保留在 DOM（`.kb-star-text` /
     `.kb-sr`），按钮带 `aria-label`/`title`，`kbToggleStar` 同步更新。
  2. 单行摘要（`-webkit-line-clamp:1`）：搜索态是命中片段，平时取第一条 AI 要点，没有要点退回摘要；
     完整要点、摘要、实体仍在原详情抽屉里。
  3. 元信息一行：分类 / 系列 / 渠道 / AI / 语义 / 公开徽标 + 标签（最多 4 个）+ 日期 + 大小 + 已读态。
     窄屏隐藏标签行，其余不动。
- 行间用 `1px solid var(--v-line-2)`（14% 发丝线，原 8%），hover 软底，未读/选中保留左侧 2px 蓝线。
  搜索结果里的 Wiki / 图谱条目 `.kb-item-doc` 同样收成「标题 + 单行摘要 + 元信息一行」。
- 所有 `.kb-item-*` 选择器、`kbOpenDrawer` / `kbToggleStar` / 勾选/快捷键/批量逻辑不变；只有渲染结构与样式变化。

**图谱 / Wiki 共用外壳**
- 新增 `server/app/api/routes/page_shell.py` 与 `static/veknow-shell.css`：228px 侧栏（28px 品牌方块、
  `KNOWLEDGE BASE` 副标、当前视图项目卡、浏览导航、底部绿点 `LOCAL INDEX`）、58px 顶栏面包屑 +
  状态胶囊、30px 内容边距；≤900px 侧栏变横排导航，≤1080px 图谱/Wiki 双栏折成单列。
- **知识图谱**：
  - `/graph/` 和 `/graph/canvas` 都是图谱主视图：页头 + 两栏 `graph-layout`（画布卡 + 300px 侧栏）。
    画布卡含搜索 / 重新布局工具栏、进度线、画布与分组图例；右侧 `#kb-panel` 初始「选一个节点」，
    点节点后并行读取节点 / 邻居 / 相关报告 API，渲染属性表、相邻节点、来源报告三张 `vk-side-card`；
    相邻节点可直接点击切换。
  - 「节点索引」details 卡保留全部节点链接并可展开；旧节点索引页移到 `/graph/index`（页头按钮与
    toolrow 均可达）；`/graph/{slug}` 节点页与索引页套同一外壳。`render_markdown` 现在先剥离
    YAML frontmatter，节点页不再在正文顶部显示 `title: / slug: / ---`。
- **LLM Wiki**：
  - `/wiki/` 与 `/wiki/{slug}` 改成 `wiki-layout`：300px 左列表 + 右阅读器。左列表有搜索框（即时过滤）、
    类型过滤（全部 / 主题 / 实体 / 问答，带计数）、条目（标题 / 类型 / 两行摘要 / 日期 / 来源 / 打开 →
    / 过期标记与重新生成）。标题仍是 `<a>`，整行可点；过滤和行点击由内联 `_WIKI_LIST_JS` 完成。
  - 右阅读器复用原文章渲染（header / 目录 / 正文 / 时间线 / 关系 / 历史版本 / 来源）。`/wiki/` 默认
    服务端渲染第一篇文章为预览：header + 目录 + 正文 + 来源，不出现重新生成按钮（保持索引页
    `onclick="gen("` 计数 = 顶部「生成一篇」 + 过期条目数）；`/wiki/{slug}` 是完整阅读页。
- **兼容性**：`/graph/` 以前是节点索引，现在主视图；索引改在 `/graph/index`，旧 `/graph/canvas` 仍 200 且
  同视图；所有 `/api/*`、数据表、字段、生成与检索逻辑未动。`/wiki/index.md`、`/wiki/log.md`、
  `/wiki/export.zip` 与导出入口都保留。

**验证**
- `npm run check`；`pytest` 全绿；`verify-app 162/162`、`verify-graph 10/10`、`verify-trace 26/26`
  （临时索引，不碰生产库）。
- 真机 1440 / 390、浅/深色：主列表高度 87px、搜索混排、抽屉、图谱主视图与点选节点、节点索引、
  节点详情页去 frontmatter、Wiki 索引 / 过滤 / 切换文章 / 阅读进度 / 移动端。
- 新截图：`54-veknow-main.png`（重拍）、`55-veknow-drawer.png`、`56-veknow-search.png`、`57-veknow-dark.png`、
  `58-veknow-graph-canvas.png`（图谱主视图）、`59-veknow-wiki.png`（列表 + 阅读器）、
  `61-veknow-mobile.png`、`62-veknow-mobile-filters.png`、`63-veknow-graph-node.png`、
  `64-veknow-graph-index.png`、`65-veknow-graph-node-page.png`、`66-veknow-graph-mobile.png`、
  `67-veknow-wiki-mobile.png`、`68-veknow-wiki-filter.png`、`69-veknow-graph-dark.png`、
  `70-veknow-wiki-dark.png`、`71-veknow-wiki-article.png`。

## v0.35 · veKnow / Vercel 风格（2026-12-22）

参考：<https://hermes.frankfurtlin.top/veknow/experience.html>。锚点是 Vercel：Geist 字体、纯黑白、
8% 黑发丝线、黑色主按钮、蓝色 `#0070f7` 只做链接与 focus，控件 6px / 卡片 8px 圆角，阴影几乎不可见。
视觉参数取自 `veknow-experience/assets/demo.css`。

**作用域**
- 主面板、左侧筛选栏、问答右栏、抽屉、模态、命令面板、快捷键帮助、撤销条、Toast、离线条全部用
  `.kb-vk` 根元素，样式在 `server/app/web/static/veknow.css`；旧 `style.css` 里的 `--kb-*` / `--dsw-*`
  在这个作用域内被重映射到新 token，所以原组件的标记与交互函数不用重写。
- 图谱 / Wiki / 追溯 / 文档查看页共用 `server/app/web/static/veknow-page.css`；公开页因为匿名访问拿不到
  插件静态资源，token 仍内联在 `public_site.py`。
- 插件挂在 DSH 主机的外壳工具条在 `client.js` 里同步换面：42px、Geist、10% 发丝线、28px 次按钮；
  `ensureHostStyle()` 只注入字体与 hover 规则，按钮逻辑不变。它属于宿主页面的客户端模块，DSH 页面刷新
  后生效。旧 `tokens.css` 不再承担侧栏样式，只保留六类数据色与基础焦点/滚动条底座。

**左侧筛选栏（v0.35.1 补齐）**
- 品牌块：28px 主色方块（浅色黑底白书 / 深色反白）+「知识库」18px 600 + mono 9px `KNOWLEDGE BASE`。
- 「当前视图」项目卡：1px 发丝线、6px 圆角、白面；正文 `全部 · 158 篇报告` / `搜索结果 · 83 条结果`
  由 `kbRenderCounts()` 从现有计数算出（只改 `#kb-subtotal` 文本，不动数据）。
- 视图导航：全部 / 未读 / 星标 / 稍后读 / 公开 加 15px 线性图标；选中态改为白面 + 1px 发丝线 +
  500 字重（不再用蓝底蓝字）。分组标题统一 mono 9px、`0.1em` 字距。
- 原侧栏底部的「回顾 / 知识图谱 / LLM Wiki / 周报」移成导航分组「探索」并配同尺寸图标，仍在侧栏内；
  其余筛选（时间、分类、系列、来源、标签、保存视图）保持原顺序与全部入口，只换成同一套发丝线、
  白面选中态与 6px 圆角控件。
- 侧栏宽 228px（原 248px），移动端仍是右侧筛选抽屉；抽屉里隐藏品牌块与项目卡，导航项/分类/探索
  保持 ≥40px 触控高度。
- 底部状态行：绿色状态点 + mono 版本号 + 索引提示（`#kb-side-hint` 原样）。

**深色**：自建一套配套 ink 阶梯（`#0b0b0c` 底、`#111113` 面、`#151517` 软面、10% 白线、主按钮反白），
由 `<html data-theme="dark">` 切换；不是把浅色反相。

**主区结构变化（不碰数据）**
- 顶栏 58px：面包屑 + 搜索 + 「添加」黑主按钮 + 更多。`#kb-result` 从按钮行移到页头右上方。
- 新增 page head：标题 / 面包屑 / 说明都由现有 `kbState` 算出（`kbPageTitle` / `kbRenderPageHead`），
  未新增接口或字段。
- 列表由独立卡片改成一条带 8px 边框的列表，卡片间 1px 发丝线；未读仍用左侧 2px 蓝线。
- 筛选、批量、保存视图、排序、检索模式、投喂、剪藏、问答、周报、回顾、整理、对比、模型设置、命令面板、
  快捷键的入口与行为全部保留；所有元素 ID、事件函数和 URL 未改。

**独立页**
- 图谱统计条改成 veKnow 的指标条；Wiki 卡片、按钮、提示块改成发丝线 + 6/8px 圆角。
- 图谱画布保留六类数据色，只把画布 chrome 的边、标签底、点阵从暖色改成中性黑白；脚本读取的
  `--ink` / `--bg-soft` / `--gold` 旧变量在 `veknow-page.css` 里映射到新 token。
- 追溯页保留仪表盘版式，只换字体、token 与圆角；文档查看器与公开页同步换色。

**顺带修掉的 bug**：`kbDocCard` 引用了未定义的 `summaryBlock`，搜索命中 LLM Wiki 文章或图谱节点时
列表渲染中断、页头停在旧状态。现在补上摘要块；这是这次搜索验收时暴露的存量问题。

**验证**：`npm run check`、`cd server && ../.venv/bin/python -m pytest -q`、
`verify-app` **162/162** / `verify-trace` **26/26** / `verify-graph` **10/10**（均带临时索引，不碰生产库）；
真机截图覆盖 1440px / 390px、浅色 / 深色、主面板 / 侧栏抽屉 / 抽屉详情 / 命令面板 / 帮助 / 批量 /
搜索空态 / 图谱 / Wiki / 追溯 / 文档 / 公开页。
新截图：`54-veknow-main.png`、`55-veknow-drawer.png`、`56-veknow-search.png`、`57-veknow-dark.png`、
`58-veknow-graph-canvas.png`、`59-veknow-wiki.png`、`60-veknow-public.png`、`61-veknow-mobile.png`、
`62-veknow-mobile-filters.png`。

## v0.16.6

排序下拉的箭头改用自绘 chevron（`appearance: none` + 绝对定位的 SVG）：
原生 `<select>` 的箭头各浏览器/系统内缩不一致（Chrome 约 4px、Firefox/Safari 更靠里），
看着像"离右边缘太远"。现在固定在距右边缘 6px，配色跟随 `--kb-text-3`，宽屏/窄屏一致。

## v0.16.5（图标比例 + 原文渲染）

1. **图标被压扁**：`.kb-brand-mark` 是 flex 行里的 flex item，被挤到 21×34（应该是 34×34），
   所以看着像被压扁。加 `flex: 0 0 auto`。同时把书本字形换成两页更宽、在中缝相接的版本
   （旧版两页各只有 4 单位宽，16px 下像一根竖条），并加 `preserveAspectRatio` 防拉伸。
2. **原文整页纯白、卡片没边界、图表空白**：报告把调色板写在 `:root` 上，而 shadow root 里
   没有 `:root`，所有 `var(--x)` 全部失效。渲染时把 `:root` / `html` 选择器搬到 `:host`，
   外链样式（`shell.css`）也取回来同样处理。
3. **涨跌停图表空白**：生成器把颜色写成 `var(up)`（少了两个减号），是无效声明。
   生成器侧修好（`scripts/sparkline.py` 统一走 `_css_var()`），查看器侧对存量报告
   逐条修正行内 `style` 里的 `var(...)`。

## v0.16.4

原文查看器改为**居中栏**：`body { max-width; margin: 0 auto }`。宽内容（HTML 报告）用 1040px 列，
窄内容（markdown / 纯文本）用 880px 列，标题、标签与正文左边缘对齐。
深色主题下报告仍保持自身白底（「深色桌面上的一张纸」），这是刻意保留的。

## v0.16.3 修复（原文阅读）

1. **中文文件名 500**：`Content-Disposition` 直接把中文塞进 `filename="…"`，Starlette 用 latin-1 编码时抛
   `UnicodeEncodeError` → 500。改成 RFC 6266：`filename="<ascii 兜底>"; filename*=UTF-8''<percent-encoded>`。
2. **下载文件名不是原始名**：blob 里存的是 `paste.html` 这类原始名。查看器现在按标题生成
   `name` 参数（扩展名按 mime 推），下载得到 `LLM Wiki V2：… .md` 这样的文件名。
3. **markdown 原文显示「没有可展示的正文」**：文档记录里的 `body` 不一定有内容，改成直接从 blob 读文本，
   复用 `render_markdown` 渲染。
4. **原文不再用 iframe**：改为原生渲染——服务端返回清洗过的 HTML（`?inline=1` 去脚本），
   前端用 **shadow root** 装载 `<style>` + `<body>`。内容在真实 DOM 里（可选中、可搜索、可读屏），
   样式被影子边界隔离，页面也不再被 iframe 框成固定高度。
   PDF 用 `<embed>`，图片/音视频用原生标签，markdown 走服务端渲染。

## v0.16.2 修复（审计清单 1–10）

| # | 问题 | 修法 |
|---|---|---|
| 1 | 文档查看器是旧配色（暖白 + `prefers-color-scheme`） | 改用 `tokens.css` + `data-theme`，与主面板同一套白底/品牌蓝 |
| 2 | Wiki 页标题重复「LLM Wiki · LLM Wiki」 | 首页标题不再拼后缀 |
| 3 | 独立页没有 favicon（`/favicon.ico` 404） | 图谱 / Wiki / 文档页都挂 `icon-book.svg` |
| 4 | 390px 下侧栏堆在列表上方，要滚很久才见报告 | 侧栏改成右侧抽屉，默认收起；工具栏加「筛选」；点外部 / Esc 收起；行高与触控目标加大 |
| 5 | 图谱首次布局只有「布局中…」 | 进度条 + 百分比（每 10 帧更新），完成淡出 |
| 6 | 六种分类色偏艳 | 全部向灰混合 18%（`tokens.css` 一处改，三个页面同时生效） |
| 7 | 公开页 / 文档页不跟插件主题 | 都改为读 `bl_theme`，`prefers-color-scheme` 仅作兜底 |
| 8 | 列表上没有原文直达 | 卡片底部加「原文 ↗」，桌面 hover 出现、触屏常显 |
| 9 | 中英混排（BLOCKS / SOURCES / LIVE） | 统计条、来源、日志标题全部中文；检索模式也译成「混合检索 / 语义 / 全库扫描」 |
| 10 | 文档 iframe 里报告的脚本被 CSP 拦，控制台报错 | `?inline=1` 时服务端先摘掉 `<script>` 与 `on*` 处理器（CSP 仍保留作第二道防线）；下载通道保持原样 |

新增单测：`test_blob_html_inline_disposition`、`test_blob_inline_strips_scripts`。

## v0.16.1 修复（本轮）

1. **「查看原文」白屏**：`/api/kb/blob/<sha>` 对 `text/html` 返回了 `Content-Disposition: attachment`，
   文档查看器的 iframe 直接收到下载响应。文本类（html/plain/markdown）改为 `inline`，
   `?download=1` 仍是附件；HTML 仍带 `CSP sandbox; script-src 'none'`。
2. **设置按钮只能开不能关**：齿轮改成 `kbAiToggle()`，再点一次关闭，`aria-expanded` 同步；
   同一套行为扩到剪藏 / 投喂 / 问答三个面板，Esc 按「帮助 → 模型设置 → 剪藏 → 投喂 → 问答 → 抽屉」的顺序逐层关闭。
3. **图标**：侧栏四宫格 + 面板 `▤` + favicon 统一换成一本打开的书（`icon-book.svg` / `icon-192.png`）。

## 早期背景（v0.16 设计系统落地）

### 为什么有这一层

v0.15 之前，插件有 **五套互不相干的视觉语言**：

| 页面 | 底色 | 主色 | 圆角 | 字体 |
|---|---|---|---|---|
| 主面板 / 抽屉 / 问答 | `#f5f6fa` 冷灰 | `#5b5ef7` 靛蓝 | 14 | 系统 |
| 图谱索引 / 画布 / 节点页 | `#f6f2e8` 暖纸 | `#a67c2e` 金 | 20 + 重阴影 | **宋体** |
| Wiki | `#ffffff` | `#4f46e5` | 12 | 系统 |
| 公开页 | `#f6f6f8` | `#9d8cff` 紫 | 12 | 系统 |
| 追溯页 | `#fcfcfa` 暖白 | `#389a8b` 青 | 4 | 系统 |

嵌在 DSH 面板里，视觉上和宿主对不上；改一处颜色要在五个文件里找。v0.16 把颜色、圆角、
动效、焦点环全部收进 `tokens.css`，五个页面只引用，不再自定义。

### 各页改了什么

- **主面板**（`style.css`）：`--kb-*` 全部改为引用 DSH token；底色从冷灰 `#f5f6fa` 改回白，
  靛蓝 `#5b5ef7` → 品牌蓝 `#4176e6`，圆角 14 → 12，阴影降到 `border-l2` 级别；
  品牌渐变（`#5b5ef7→#8b5cf6`）全部去掉。
- **图谱 / 节点页 / Wiki**（`graph.py`、`wiki.py` 的内联 CSS）：**暖纸 + 宋体 + 金色整套下线**，
  改成白底、系统字体、品牌蓝、DSH 圆角阶；水母 / 光球那层 ambient 装饰一并删除（本来就没人用）。
  两张独立页改为链接 `tokens.css`，不再各存一份颜色。
- **追溯页**（`trace.css`）：版式不动，配色换成 DSH——青 `#389a8b` → 品牌蓝，纸底 → 白，
  圆角 4 → 8、3 → 4；分类色保留。
- **公开页**（`public_site.py`）：紫 `#9d8cff` → 品牌蓝；值内联（匿名页不能依赖插件静态资源），
  但取自同一张表。

### 焦点与键盘（P1）

- 全局 `:focus-visible`：2px 品牌色 ring + 2px offset，与 DSH `focus.css` 同规范；
- 追溯页原文块和表格行原来不可聚焦，现在 `tabindex=0` + `role=button`，Tab 能走到、
  Enter/空格把它设为当前定位块；
- 卡片类组件用 `.ds-focus-ring`（内嵌 `box-shadow` 环），避免被 `overflow` 裁掉。

### 顺手修掉的真 bug（P1）

`_embed_worker` 补完向量后直接 `return`，线程永久退出——之后新投喂的文档，块永远没有向量
（实测卡了 295 块）。改成常驻：补完后转 `EMBED_IDLE_INTERVAL`（默认 120s）低频巡检，
有新内容自动续上。验证：修复前 22,576/22,871，修复后 **22,871/22,871**。

### 验收

```bash
# 两套端到端（自带临时数据目录与浏览器）
DSH_KB_PYTHON=$PWD/.venv/bin/python node verification/verify-trace.mjs   # 26/26
DSH_KB_PYTHON=$PWD/.venv/bin/python node verification/verify-graph.mjs   # 10/10
cd server && ../.venv/bin/python -m pytest -q                            # 全绿
npm run check                                                            # 语法门禁
```

截图：`docs/review-shots/38-design-main.png`（主面板）、`39-design-graph.png`（图谱画布）、
`40-design-wiki.png`（Wiki）、`41-design-trace.png`（追溯）、`42-design-dark.png`（深色）、
`43-design-focus.png`（键盘焦点环）。

### 已知未做

- 问答 / 剪藏 / 投喂三个面板仍是主面板内的抽屉，按钮层级已随 `style.css` 统一，但
  没有单独截图验收；
- 移动端筛选栏在 390px 下仍偏挤（P2）；
- 空态文案中英混排（“SOURCES / LIVE”）还未统一（P2）。

## 已退役方案：Neural Studio 视觉（v0.15）

节点页、索引页与可视化画布采用与 betterlife `app/domains/neural`（Neural Studio）同源的气质：
暖纸底（`#f6f2e8`）+ 深墨字 + 香槟金强调色，衬线体标题与字母间距放大的小标签（eyebrow），
玻璃质感卡片、圆形色点图例与数字指标条；暗色模式自动切换到炭黑底 + 金色/薰衣草/薄荷配色。
节点色沿用其 KINDS 语义：实体＝薰衣草紫、主题＝玫瑰粉，边用低对比暖灰，hover/选中时点亮为金色。

**水母与光球质感**：画布与索引页加了一层异质环境——页面固定层放水母视频（模糊 26px、`soft-light` 混合、低透明度）
与三颗漂移的柔光球（金 / 薰衣草 / 玫瑰），画布内再以 `multiply`（暗色 `screen`）铺一层光球线框纹理
（模糊 2px、透明度 0.11），节点本身画成带高光与辉光的玻璃球：外层同色径向辉光、球体左上高光、下缘半透明，
边线带轻微弧度，看起来像悬浮的伞盖与触须。**交互**：hover 节点时伞盖外扩散出三圈水波纹（1.6s 循环、随半径衰减）；
点击节点时向所有邻居发出一次金色脉冲——触须被点亮、一枚光点沿贝塞尔曲线滑向邻居（900ms），同时节点被金色环选中。素材来自 betterlife neural（见下「素材来源」），
`prefers-reduced-motion` 时关闭漂移动画。

### 素材来源与授权

`server/app/web/static/media/` 下的 `jellyfish.mp4/jellyfish.jpg/orb.jpg` 复制自同机
`betterlife/app/domains/neural/public/media/`（neural-creator-dashboard，作者 luoluo-121）。
该项目自 0.2.0 起使用 **PolyForm Noncommercial 1.0.0**，0.1.0 曾以 MIT 发布；
因此这些素材**不入库**（`.gitignore` 已排除），仅在本机个人非商业使用。
> 历史存档：v0.35 起界面已不再引用该视觉，`scripts/fetch-neural-media.sh` 已在 v0.36.3 清理。
