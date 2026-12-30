# 设计系统

dsh-kb 当前界面规范（v0.35 起为 veKnow / Vercel 风格）。版本演变与历史设计记录见
[CHANGELOG.md](CHANGELOG.md)；测试与验收见 [TESTING.md](TESTING.md)，文档索引见 [README.md](README.md)。

> 代码：`tokens.css`（DSH alias、数据色、focus 与全局文字兜底）+ `veknow.css`（主面板与侧栏）+
> `veknow-page.css` / `veknow-shell.css`（独立子页、图谱、Wiki）+ `source-preview.css` / `.js`
> （主面板与独立子页共用的来源片段抽屉）+ `style.css` / `trace.css`（基础层）
> 参照：`veknow-experience/assets/demo.css`（Vercel 锚点）

## 文字与链接（强制，v0.36.2 起）

- **全站文字禁止下划线**：dsh-kb 自己渲染的任意页面、任意组件、任意状态（默认 / visited / hover /
  focus-visible / active）都不给文字画下划线。链接只靠颜色、底色或轻微位移表示可点 / 悬停。
- **禁止的写法**：`text-decoration: underline`、`text-decoration-line: underline`、`text-underline-offset`；
  用 `border-bottom`（实线、点线、虚线、`transparent` 基线下 hover 变色）或 `box-shadow` /
  `background-image` 模拟文字下划线；给标题 / 标签 / 按钮加 hover 下划线；`<u>` 标签。
- **边界**：卡片 / 胶囊按钮的外框、列表分隔线、组件底线、键盘焦点环、Tab / 指标条底边属于组件结构，
  不是文字下划线；`text-decoration: line-through` 只用于 diff 删除态，不受此限。
- **兜底**：`tokens.css` 对所有 `a` 的状态统一 `text-decoration: none !important`；不加载 tokens 的
  公开页（`public_site.py`）、剪藏页（`kb_clip.py`）各自内联同一重置；文档查看器的 shadow root
  给原文 `<a>` 逐个写内联 `text-decoration: none !important`。
- **hover 反馈**：不能只删下划线了事。链接 / 文字按钮 hover 必须有颜色或底色变化；标题类链接改色，
  并可保留整卡 hover 背景。
- **自动化闸门**：`npm run check` 会跑 `verification/check-style.mjs`，静态拦截 underline 声明、交互态
  `border-bottom`、`text-underline-offset`、`<u>` 以及对 `a` 选择器的下划线底边；`verify-app.mjs` 的 P15
  在真实浏览器里 hover 主面板标题 / 标签、Wiki 词条标题 / 目录 / 来源 / 引用、图谱 toolrow 链接。
  新增页面要补进 P15 或给出同等 hover 断言。

## 视觉语言与 token

- **字体**：本地 `static/fonts/geist-{400,500,600}.ttf` 自托管 Geist；中文回退 Noto Sans CJK SC /
  PingFang SC / Microsoft YaHei；等宽用 Geist Mono / ui-monospace。字重只用 400 / 500 / 600。
- **颜色**（`veknow.css`、`veknow-page.css` 的 `--v-*`）：白底 `#ffffff`、侧栏 / 软底 `#fafafa`、
  墨色文字 `#171717`（次级 `#404040` / `#666666`）、蓝色 `#0070f7` 只做链接与 focus、主按钮黑底白字。
  发丝线 `rgba(0,0,0,.08)`，次级线 `rgba(0,0,0,.14)`；深色是配套 ink 主题（`data-theme="dark"`）。
- **形状与节奏**：控件圆角 `6px`、卡片 `8px`、主侧栏 `228px`、子页顶栏 `58px`；紧凑报告行桌面约
  `87px`、移动端约 `99px`，发丝线用 14% 混色分隔。动效 `cubic-bezier(.23,1,.32,1)`，常规 150–200ms。
- **token 分层**：
  - `tokens.css`：DSH alias 兜底、六类分类数据色、focus 环、全站锚点 no-underline 重置；
  - `veknow.css`：主应用与左侧筛选栏，作用域 `.kb-vk`；
  - `veknow-page.css` + `veknow-shell.css`：图谱 / Wiki / 节点页，以及追溯、文档页共用的基础 token；
  - `source-preview.css` + `source-preview.js`：跨主面板与独立子页的来源片段抽屉，自包含 light/dark
    变量（不依赖 `veknow.css` 作用域），用 `data-kb-source` 委托点击；
  - `style.css` / `trace.css`：旧版功能层，保留交互与结构规则，视觉 token 由上面的主题层覆盖。
- **主题**：`<html data-theme="dark">`，跟随 localStorage `bl_theme`；每个页面在首次绘制前内联设定。
- **数据色**：六类分类色属于数据编码，不是品牌色（`--cat-*`，主面板 / 追溯 / 图谱共用）。

## 页面与骨架

### 主面板

- 桌面 ≥861px：`228px` 筛选侧栏 + `minmax(0,1fr)` 主区 + `372px` 问答右栏；右栏可收起（`.rail-off`）。
- ≤860px：筛选侧栏改为右侧抽屉（`body.is-filter-open`），主区独占宽度；工具栏「筛选」按钮
  `aria-expanded` 同步，点外部 / Esc 收起。
- 主区：固定顶栏工具条（面包屑、搜索、添加 / 更多）→ 页头 → 紧凑报告列表 → 分页。
  报告行是标题 + 单行摘要 + 元信息/标签，动作（收藏、原文）常驻；摘要 / 匹配标签等细节进抽屉。
- 主面板桌面是 100vh 应用外壳（≥861px）：`html/body` 不再滚动，`.kb-main` 用 `contain: layout paint`
  把自己的布局 / 绘制溢出收回滚动容器，根文档不会被主栏内容撑高；主栏滚到底不会露出下方空白。
  ≤860px 移动端改为整页滚动，不套用桌面约束。
- 弹层统一在 `.kb-modal` 体系里，焦点陷阱、Esc 关闭、焦点归还触发控件；批量模式、搜索历史、
  保存筛选、周报、回顾、整理、模型设置等沿用原有交互与数据结构。

### 图谱 / LLM Wiki（主界面内嵌）

- 主侧栏点击「知识图谱 / LLM Wiki」不整页跳转；在 `#kb-explore-view` 的 iframe 中打开
  `graph/?embed=1` / `wiki/?embed=1`。左侧筛选栏 DOM 与样式不变。
- 内嵌时主工具栏只留「返回报告」+ 面包屑，报告搜索 / 添加 / 更多暂时隐藏，问答右栏在视图内收起；
  点侧栏任意筛选、视图或「返回报告」即退出并恢复列表与滚动位置。
- 子页带 `embed=1`（或 iframe name `kb-explore`）时给自己加 `vk-embedded`：只隐藏子页的
  `.vk-sidebar` / `.vk-topbar`，正文、页头、图谱画布和 Wiki 列表 / 阅读器不变；子页内部链接自动补
  `embed=1`，节点索引、节点页、Wiki 文章跳转都留在内嵌视图。主题切换会重载内嵌页同步主题。
- 主侧栏入口、主搜索里的 Wiki / 图谱条目、命令面板入口共用 `kbOpenExplore()`。
- **直接访问** `/graph/`、`/wiki/` 或节点页 URL 时仍是完整独立页：228px 导航侧栏 + 顶栏 + 页头，
  由 `page_shell.render_page()` 输出（图谱写画布 + 300px 节点详情栏；Wiki 用左词条列表 + 右阅读器）。
- 内部链接用相对路径，页面在 `/` 与 `/kb/` 两种挂载前缀下都能工作；`embed=1` 也会保留其他查询参数。

### 来源片段与证据链（v0.37）

- **来源片段抽屉**：唯一入口 `window.kbSourcePreview.open({path, ord, q})`。问答正文 `[n]`、来源/相关/候选、
  只看证据、召回结果、Wiki 来源与正文上标、图谱节点侧栏来源，全部带 `data-kb-source data-path` 打开
  同一个 `.kb-src-layer` 弹层。报告优先 `ord` 精确块，其次按 `q` 定位最佳块，最后首个非空块；Wiki 文章与
  图谱节点展示总览摘录。弹层可「打开报告 / 打开 Wiki 页」与「定位原文」（报告块）或关闭；
  小屏从底部升起占满宽度。Esc 只关来源抽屉，不再连带关闭底下的模态；焦点在关闭后还给触发元素。
- **问答范围**：右栏输入框上方一行 `检索范围`（全部知识 / 当前筛选 / 仅报告 / 仅 Wiki / 仅图谱）。
  当前筛选按左侧分类 / 来源 / 可信度 / 系列 / 标签 / 日期 / 视图筛选报告，不含搜索框文本；筛选变化时说明同步更新。
  范围随 `/api/kb/ask`、`/api/kb/ask/stream` 的 `scope`（+ `filters`）发送；只看证据与候选预取走同一套范围。
- **证据装配**：回答下方一行 `证据装配`，显示范围、检索模式、候选数、引用数、未引用数、来源构成
  （报告 / Wiki / 图谱）、过期文章数与生效筛选；`未引用` 含「超过引用上限或分数较低」提示。
  数据由后端 `assembly` 返回，流式首个 `citations` 事件与 `empty` 事件携带；引用条目带 `kind`、`stale`。
- **回答动作**：`复制答案` / `重新生成` / `存为 Wiki 页` 并排等高于回答底部；重新生成复用当前问题与已选范围。
- **召回测试**：更多菜单 / 命令面板打开宽 760px 模态：查询、模式（自动/智能排序/语义/纯关键词）、Top 4/6/8/12；
  显示每条来源的类型、日期、命中方式、综合 / 语义 / 词法分数与首选块 / 摘要，条目标题继续打开来源片段抽屉。
  空态与错误态在面板内说明，不弹原生对话框。
- **编译状态**：只读模态，2×2 卡片（块索引 / 向量 / 知识图谱 / LLM Wiki）加顶部编译链；数据取自
  `/api/kb/trace/stats`、`/api/kb/embed/stats`、`/api/graph/stats`、`/api/wiki/stats`，不触发重建。
- **操作记录**：只读时间线，读取 `report_events` 最近 100 条，按日期分组，按 kind 上色并翻成可读文案
  （入库 / AI 摘要 / 分类 / 状态 / 公开 / 错误 / 移除等）；报告路径仍打开详情抽屉。
- 新增交互模态统一走 `#kb-modals` 的 `.kb-modal-panel`，与旧模态共享焦点、Esc 与遮罩关闭行为；
  检索范围选择、证据装配、召回卡片和运维卡片都沿用 6/8px 圆角与发丝线，不新增品牌色。

### 来源可信度（v0.38）

- **侧栏「可信度」**：四档 chips（高 / 中 / 低 / 未标），每档带全局计数；选中后以 `credibility` 过滤列表，
  再次点击取消；筛选条显示「可信度：高/中/低/未标」，保存筛选沿用同一字段（`kbState.credibility`）。
- **报告行**：非「未标」时在分类/系列/渠道之后显示 `高可信 / 中可信 / 低可信` 徽标；颜色走
  `--dsw-alias-state-success/warning/error` 三态，未标不出徽标（抽屉里仍显示）。
- **详情抽屉顶部「来源可信度」卡**：显示当前值、来源渠道 / 原始链接（仅 http/https），内联表单为
  等级 select + 适用范围 input（≤160 字）+ 保存；保存后提示并刷新列表计数。人工字段，**不用 AI 推断**。
- **来源片段抽屉**：meta 行追加「可信度：高/中/低」与「适用范围：…」；未标不显示可信度标签。
- **语义**（唯一出处，UI 文案与 docs 保持一致）：高=一手/官方或已核对；中=有出处的转述/分析；
  低=观点/社区/未核；未标=尚未判断。适用范围是一句话边界（数据/时间/对象）。
- **数据**：`reports.source_credibility`（默认 `unknown`）、`reports.source_scope`；写 `source_meta`
  事件，操作记录里翻成「来源可信度」并显示前后值。

### LLM Wiki v3 事实与待处理（v0.39）

- **词条页**：正文与来源之外新增「当前活跃事实」（值 / 口径 / 期间 / 来源 / as-of）、「事实历史」
  （被取代或冲突的旧值保留）、「冲突」（双方说法与来源）和「缺口与未决问题」；页面提供
  「回验当前词条」动作，回验结果按小节 patch 并留版本。
- **待处理页** `/wiki/escalations`：汇总未解决冲突、未决问题与过期 / 缺来源 / 孤儿词条，提供批量回验、
  消解缺口、整理来源笔记入口；`/wiki/escalations.md` 是同一份数据的 markdown。
- **移动端**：词条页在 390px 下无横向溢出（`verify-wiki-v3.mjs` 断言）。

### 问答线程、检索轨迹与编译工作台（v0.40）

- **会话与线程**：右栏保留单一「问知识库」面板，头部增加「新对话 / 历史」与轮次提示；每个浏览器会话
  使用一个 localStorage 持久化的 `session_id`，同一会话最多注入最近 3 轮作为指代消解上下文。
  线程中的每一轮显示问题、答案、操作（复制 / 存 Wiki / 存问答卡 / 最新轮可重新生成）、反馈、检索轨迹、
  证据装配、来源与相关；刷新先渲染本地缓存，再以 `/api/kb/qa/turns` 校准。
- **检索轨迹与引用校验**：回答里的 `<details class="kb-ask-trace">` 展示后端给出的四步
  （问题解析 / 证据检索 / 证据装配 / 引用校验）；引用编号不在来源范围内或答案没有 `[n]` 时显示
  `.kb-ask-warn`。无证据轮显示三个出口：扩大范围、清除当前筛选、去召回测试。
- **缓存与问答卡**：命中问答卡 / 自动缓存时答案顶部出现来源徽章与「未调用模型」，来源顺序为
  FAQ → 缓存；`refresh=true` 跳过缓存。右栏操作新增「存为问答卡」；「更多 → 问答卡」模态列出 FAQ 的
  问题、答案摘要、命中次数、范围、时间、过期标记与删除操作，并显示 FAQ / 缓存 / 新鲜缓存统计。
- **召回测试**：在原有查询 / 模式 / Top-N 下新增折叠「高级参数」（范围、语义权重、最低分、预期命中）；
  工具栏有保存为评测题、最近测试、评测题、运行评测、清空历史。结果 hint 显示范围、权重、最低分、
  候选数与返回数；历史恢复会用原参数重跑。
- **编译工作台**：编译状态卡片下方新增五个动作与运行结果；「最近编译操作」读取
  `/api/kb/events?kind=compile_action&limit=5`。AI 未配置时 Wiki 动作禁用并在说明中提示，
  长动作需要等待（host 半对并入长超时）。
- **互跳**：图谱节点侧栏新增「用图谱提问」；图谱深链 `?node=` 自动打开节点；Wiki 词条头显示
  「查看关联图谱」。主面板接收同源 `kb-ask` 消息和启动 URL 的 `?ask=&scope=`，只填问题并聚焦，
  不自动发送。
- **审计与移动端**：操作记录兼收 `qa_ask` / `qa_feedback` / `qa_card_*` / `recall_*` /
  `compile_action`；390px 下右栏是固定定位浮层（修复此前被网格挤没的问题），线程与召回高级区不得横向溢出。

### 问答交互收敛（v0.40.1）

- **同轮替换**：重新生成 / 扩大范围 / 清除筛选发送 `replace_turn_id`，后端原位更新该轮后
  刷新不会出现新旧两条答案；替换旧轮只把该轮之前的轮次作为指代消解上下文。
- **旧空态出口**：较早空证据轮上的「扩大范围 / 清除当前筛选 / 去召回测试」按被点击轮的
  下标与问题工作，不作用于最新轮。空证据 / 错误 / 空白答案轮隐藏保存 Wiki / 问答卡和
  复制答案，仅保留重新生成、复制入输入与三个出口；保存函数自身也拒绝空答案。
- **空态度标注**：无证据轮轨迹标签显示「证据不足，未生成结论」，不再显示「模型作答」。
- **引用安全**：来源列表的「定位原文」不再把路径拼进内联 JS；路径只走 `data-*` 属性，
  按钮点击由固定函数读取属性。问题输入限制 2000 字（后端同样校验）。
- **嵌入路径验收**：`verify-app.mjs` 从主面板进入嵌入 Wiki、真实点击词条、点击
  「查看关联图谱」、再在嵌入图谱里点「用图谱提问」，由 iframe 的 postMessage 带入主面板；
  覆盖 `embed=1` 在前缀路由/iframe 内自动补齐的真实行为，不再手动派发消息。

### 验收收敛（v0.40.2）

- **旧轮流式刷新**：`kbAskUpdateLiveAnswer` 按“当前 pending 轮”查找答案容器，而不是固定
  最后一轮；替换较早轮次时 delta 写回它自己的 `.kb-ask-answer`，且只有最新轮才自动滚到底。
  空证据 / 错误轮只显示对应状态，不覆盖容器内容。
- **种子隔离**：`verify-app.mjs` 在临时副本中清空问答 / 召回运行态再跑断言，生产里已经
  积累的问答卡、会话或召回历史不会让测试假失败；种子索引本身只读。
- **真实宿主只读验收**：`verify-dsh-smoke.mjs` 走真实登录 → 侧栏「知识库」→ `/kb/` iframe
  → 嵌入 Wiki，只检查可达性、版本与插件 console 错误；不点报告、不保存、不提问。

### 状态缓存与兼容（v0.40.3）

- **视图状态缓存**：`state_version` 由 `read / starred / later / public` 触发器维护；
  带 `view` 筛选的问答缓存 / 问答卡指纹是“知识版本 + 状态版本”，状态变化后自然失效，
  普通缓存仍不因阅读状态变化而失效。列表统计与过期清理按每张卡片的筛选计算同一指纹。
- **触发器定义升级**：版本触发器的安装检查改为比较规范化 SQL，同名旧定义会自动删旧建新；
  缺触发器、缺版本行仍会自愈，稳态只读。
- **旧轮分块流式**：`verify-app` 在旧轮“扩大范围”时用分块 SSE 先发 `delta`，断言 `done`
  之前旧轮自己的答案容器已更新、最新轮未被污染；随后继续验证原问题与 `replace_turn_id`。
- **兼容与保护**：host 登录闸门按 `connection:authentication`（0.4+）→
  `connection.authentication`（0.3 / 0.2.3）回退；`verify-dsh.mjs` 在启动浏览器前要求
  `--allow-writes`，只读检查继续用 `verify-dsh-smoke.mjs`。

### 其它页面

- **追溯** `/trace`：独立页，链接 `tokens.css` + `style.css` + `trace.css` + `veknow-page.css`；
  左侧命中块、右侧原文块流、光束把命中连回原文位置；移动端折叠为单列。
- **文档查看器** `/doc/<uid>`：markdown / 文本直接渲染；HTML 原文进 shadow root，样式隔离但保留
  可搜索文本；原文链接在注入时统一无下划线。
- **公开页** `/kb-public/`：匿名只读目录 + 公开报告；独立内联 CSS，包含同一份链接 reset 与主题脚本。
- **剪藏页**：保存后的文章页自带内联 CSS，同样包含链接 reset。

## 交互与可访问性

- 全局 `:focus-visible`：2px 品牌色环 + 2px offset；组件自画焦点环用 `.ds-focus-ring`（内嵌 box-shadow，
  避免被 `overflow` 裁掉）。
- 同一行控件等高、内容居中；触控目标在移动端放大；不依赖 hover 才能发现关键动作。
- 文字链接 / 文字按钮的 hover 只用颜色或底色反馈，禁止下划线（见上）。
- 图标按钮必须有 `aria-label`，展开态同步 `aria-expanded`；模态 / 抽屉 Esc 可关并把焦点还给触发元素。
- 深色与浅色都按同一套 layout；390px 及四档视口不允许横向溢出。

## 验收

```bash
npm run check                                                              # 语法 + 文字规范闸门
cd server && ../.venv/bin/python -m pytest -q                              # 当前 385 passed（1 skipped）
DSH_KB_PYTHON=$PWD/.venv/bin/python node verification/verify-app.mjs       # 242/242
DSH_KB_PYTHON=$PWD/.venv/bin/python node verification/verify-wiki-v3.mjs   # 20/20
DSH_KB_PYTHON=$PWD/.venv/bin/python node verification/verify-graph.mjs     # 12/12
DSH_KB_PYTHON=$PWD/.venv/bin/python node verification/verify-trace.mjs     # 26/26
```

`verify-dsh.mjs`（需隔离实例和 `--allow-writes`）/ `verify-proxy.mjs` 按需运行（真实 DSH 宿主 / host 半反代）；详细测试约定见
[TESTING.md](TESTING.md)。界面截图在 `docs/review-shots/`，最近一次无下划线的真实 hover：
`72-no-underline-main.png`、`73-no-underline-wiki.png`、`74-no-underline-graph.png`；
v0.37 证据链：`75-evidence-source.png`、`76-recall-test.png`、`77-compile-status.png`、
`78-audit-timeline.png`、`79-recall-mobile.png`、`80-source-mobile.png`、`81-graph-source.png`。
v0.38 来源可信度：`82-source-credibility-drawer.png`、`83-source-credibility-filter.png`。
v0.39 Wiki v3：`84-wiki-v3-article.png`、`85-wiki-v3-escalations.png`、`86-wiki-v3-mobile.png`。
v0.40 问答运营：`97-qa-thread-trace.png`、`98-qa-cards-v040.png`、`99-qa-history-v040.png`、
`100-qa-multiturn-v040.png`、`101-recall-advanced-v040.png`、`102-compile-actions-v040.png`、
`103-graph-node-v040.png`、`104-audit-v040.png`、`105-qa-mobile-v040.png`、`106-recall-mobile-v040.png`。

## 历史

v0.16 设计系统落地、v0.35 veKnow 改版、v0.36 紧凑列表与图谱 / Wiki 内嵌等完整记录见
[CHANGELOG.md](CHANGELOG.md)。旧版 Neural Studio 视觉（v0.15）已在 v0.35 退役，仅作为历史存档。

## 架构与模块边界（代码改动入口）

本文以界面规范为主；改代码前还必须知道的结构边界：

- 两半：`lib/`（DSH host：`/kb/*` 反代 + 登录闸门 + AI 桥 + 工具）、`client.js`（侧栏 / iframe）、`server/`（FastAPI + SQLite + 投喂 / 抽取 / 检索 / 图谱 / Wiki）。
- 唯一事实源是 `KB_DATA_DIR/kb.sqlite` + 私有 blob；`reports/` 只作扫描根与路径边界，`graph/`、`wiki/` 是可重建派生物（见 [STORAGE-MODEL.md](STORAGE-MODEL.md)）。
- 路由同时注册在 `/` 与 `/kb/`；`/kb-public/*` 独立匿名只读；`/kb/_internal/ai*` 由 host 在登录闸门前按回环 + 共享密钥处理。
- 不变量：后端只监听 `127.0.0.1`、自身不做登录；报告路径经 `safe_path()`；AI 只经 AI 桥使用 DSH 默认模型，后端不持密钥。
- 更深架构：[README.zh-CN.md](../README.zh-CN.md)「架构速览 / 实现要点」、[ARCHITECTURE.html](ARCHITECTURE.html)（快照，以代码为准）、[WIKI-V3.md](WIKI-V3.md)、[TRACE.md](TRACE.md)、[GRAPH-VIZ.md](GRAPH-VIZ.md)、[WIKI-SCHEMA.md](WIKI-SCHEMA.md)。
