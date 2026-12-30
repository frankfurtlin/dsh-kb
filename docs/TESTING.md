# 测试怎么写：护栏与验收脚本

这个插件出过的问题集中在三类，每一类都有对应的护栏。改代码前先看这张表。

| 问题类型 | 例子 | 护栏在哪 |
|---|---|---|
| 后端行为改错 | 公开接口 404、分类迁移跑两次 | `server/tests/*.py`（pytest） |
| 接口被悄悄删/改名 | 拆 `kb_store` 时丢了导出 | `server/tests/test_store_contract.py` |
| 界面改坏 | 按钮高度不一致、移动端主栏被挤成 248px、「公开」徽标竖排；进入图谱 / Wiki 换掉主侧栏 | `verification/verify-app.mjs` 的布局一致性段、P14 |
| 证据链回退 | `[n]` 不是按钮、来源抽屉取不到块、Esc 把底下模态一起关掉、范围没传到后端、召回/状态面板为空 | `test_kb_evidence.py` + `verify-app.mjs` v0.37 段 + `verify-graph.mjs` 来源抽屉 |
| 来源可信度回退 | 可信度保存不了 / 筛不到 / 列表徽标或来源片段不显示、问答过滤没带上 | `test_source_credibility.py` + `verify-app.mjs` v0.38 段 |
| LLM Wiki v3 回退 | 原文块没进生成/回验、事实取代或有效期丢失、冲突/缺口不落表、来源笔记合并失败、回验不修小节、跨 wiki 引用未校验、A/B 账本失效 | `test_wiki_v3.py` + `verify-wiki-v3.mjs` |
| 问答运营回退 | 多轮历史/反馈丢失、问答卡或缓存不命中、缓存不失效（含 view 状态变化）、触发器定义漂移、召回参数/评测题失效、编译动作不落地、图谱深链或 Wiki 关联图谱断了 | `test_v040_backend.py` + `verify-app.mjs` v0.40 段 + `verify-graph.mjs` |
| 宿主接入回退 | `/kb` 路由没声明 `anonymous` 被 webserver 默认登录闸门挡住（内部 AI 桥 401）；未登录请求绕过插件闸门；带密钥 AI 桥被浏览器鉴权拦住 | `verify-proxy.mjs` 路由 auth 断言 + `verify-auth.mjs`；真实环境用 `npm run test:live` |
| 视觉规范回退 | hover 出现文字下划线、用 `border-bottom` 画链接下划线 | `verification/check-style.mjs` 静态闸门 + `verify-app.mjs` P15 |

## 一、后端：pytest

```bash
cd server && ../.venv/bin/python -m pytest -q
```

写什么样的用例：

- **测用户可见结果**，不测内部实现。`test_api.py` 直接打 HTTP，断言返回的字段与状态码；
- **一个缺陷一条用例**，名字写清它防的是什么（例如 `test_classify.py` 里那条「同步不会把 AI 分类清空」）；
- 涉及外部模型的用例要 stub 掉（`kb_ai.status`、`kb_wiki.write`），否则会随机挂；
- **契约用例**：`test_store_contract.py` 里列了 80+ 个公开名字，任何一次重构丢了名字立刻红。

## 二、界面：只在浏览器里断言

CSS 的问题单元测试看不见，必须真起服务、真开页面。工具是 `verification/verify-app.mjs`（Playwright）。

### 依赖全部来自本仓库

playwright 是 **devDependency**，装在 `./node_modules`，不依赖任何兄弟仓库/外部路径：

```bash
# 首次准备：只装 npm 包 + headless shell（不装完整 chromium，省一半磁盘）
PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm i --registry=https://registry.npmjs.org
npx playwright install chromium-headless-shell     # ~280MB，装到 ~/.cache/ms-playwright

# 跑（npm script 已封装）
DSH_KB_PYTHON=$PWD/.venv/bin/python npm run test:ui      # 主应用 241 条
DSH_KB_PYTHON=$PWD/.venv/bin/python npm run test:graph   # 图谱画布 12 条
DSH_KB_PYTHON=$PWD/.venv/bin/python npm run test:wiki-v3 # Wiki v3 20 条
DSH_KB_PYTHON=$PWD/.venv/bin/python node verification/verify-trace.mjs   # 追溯页 26 条
DSH_KB_PYTHON=$PWD/.venv/bin/python node verification/verify-proxy.mjs   # host 半 12 条
npm run test:live                                        # 真实模型 6 条（需运行中的 DSH 与 AI 桥）
npm run test:dsh-smoke -- --url-file verification/.dsh-url  # 真实 DSH 只读 6 条（需登录 token）
npm run check                                           # 语法 + 文字规范静态闸门
```

脚本默认用仓库自己的 `server/data` 索引快照当底座（开箱即可跑）；`KB_VERIFY_SEED_DATA=<目录>`
换一份快照，`KB_VERIFY_SEED_DATA=0` 表示不播种（空库，用来测空态）。
`verify-app` 会清空临时副本的 `qa_turn / qa_card / recall_run / recall_case`，让问答卡 / 会话 /
召回相关断言不随生产使用漂移；生产索引本身不会被修改。

`DSH_KB_PLAYWRIGHT_MODULES` 仍保留为**显式覆盖**（指向另一份 playwright），默认不用设。

后端验收脚本都通过 `DSH_KB_PYTHON` 选解释器；不设时退回 `/usr/bin/python3.11`。本机系统 Python
没装 `cryptography` 等依赖时，按上面显式传 `$PWD/.venv/bin/python`（`npm run test:ui` 同理）。

脚本找不到 playwright 时会直接告诉你装什么、怎么装，而不是抛一句 `MODULE_NOT_FOUND`。

### 为什么只装 headless shell

我们永远以 `headless: true` 启动，完整 chromium（~390MB）用不到。装 headless shell
（~280MB）就够了，两者加起来能省一半。playwright 版本在 `package.json` 里**钉死到精确版本**
（不用 `^`）——`^` 会漂到大版本，触发重新下载整套浏览器。

### 验收脚本分工

| 脚本 | 覆盖 | 需要什么 |
|---|---|---|
| `verify-app.mjs` | 主应用：列表 / 抽屉 / 模态 / 问答（范围、证据装配、复制、重生成、来源抽屉）/ 来源可信度 / 问答线程、轨迹、引用校验、反馈、问答卡、对话历史 / 召回高级参数、历史与评测 / 编译动作与最近操作 / 图谱与 Wiki 互跳 / 操作记录 / 布局不变式 / Wiki 来源与内嵌 / 无下划线 hover（P15）+ 移动端 | 无外部依赖 |
| `verify-wiki-v3.mjs` | LLM Wiki v3：隔离数据下词条页（事实历史/冲突/缺口/回验按钮）、待处理页、facts/escalations API、移动端无横向溢出、控制台无错 | 无外部依赖（需 Chromium/Playwright） |
| `verify-graph.mjs` | 图谱画布：过滤不重排、滚轮不炸、空闲不重绘、节点侧栏来源片段抽屉 | 无外部依赖 |
| `verify-trace.mjs` | 追溯页：命中 → 光线 → 原文块定位 | 无外部依赖 |
| `verify-proxy.mjs` | host 半：反代、鉴权、重定向、AI 桥隔离 | 无外部依赖 |
| `verify-live.mjs` | 真实模型：临时后端经 DSH AI 桥完成一次流式问答，校验引用/轨迹、轮次落库与同问缓存命中 | 需运行中的 DSH Web + AI 桥 + `.ai-secret`；不在 CI |
| `verify-dsh-smoke.mjs` | 真实 DSH 只读面板：登录 → 侧栏「知识库」→ `/kb` iframe → 嵌入 Wiki；不改数据 | 需运行中的 DSH Web + 登录 token（`--url` / `--url-file`）；不在 CI |
| `verify-dsh.mjs` | DSH 宿主内嵌面板（有状态） | 需要隔离的 DSH Web + `--allow-writes`；不要对生产运行 |
| `check-style.mjs` | 静态扫描 underline / `border-bottom` 链接下划线 / `<u>` | `npm run check` 自动调用 |

当前基线（2026-12-31，v0.40.3）：`pytest` 385 passed（1 skipped）；`verify-app` 242/242；`verify-graph` 12/12；
`verify-trace` 26/26；`verify-wiki-v3` 20/20；`verify-proxy` 12/12；`npm run check` 通过（verify-auth 36/36）；真实模型冒烟 6/6；
真实 DSH 只读面板冒烟 6/6。

LLM Wiki v3 验收：`test_wiki_v3.py` 11 项单测；`verify-wiki-v3.mjs` 在 tencentOS 浏览器容器 20/20 通过（隔离数据，不碰生产库）。

### 远程 / 容器验收

本机不起浏览器时，验收脚本可在 tencentOS 的远程容器里跑：仓库按原路径挂载，给脚本设
`KB_CHROMIUM=/usr/bin/chromium` 直接复用系统 Chromium（`verify-app` / `verify-graph` / `verify-trace` 都认这个
环境变量）。容器若没有 Python，需要在同一次运行里先补 `python3` 与 `libgomp1`，再用 `DSH_KB_PYTHON` 指向
仓库自己的 `.venv`；测试仍只写临时数据库，不碰生产索引。

### 界面测试也会过期

`verify-trace.mjs` 从 v0.26 起一直是坏的——那一版把「追溯」收进了工具栏 ⋯ 菜单，
测试还在点侧栏的旧按钮，`#kb-trace-btn` 永远不可见，超时 30 秒。**改界面时必须连带跑对应的
verification 脚本**，只跑 `verify-app.mjs` 抓不到这种「别的页面入口变了」的回归。

### 断言什么：不变式，不是像素

样式会一直调，锁像素等于给自己上枷锁。可长期存活的是这些：

| 不变式 | 为什么 |
|---|---|
| 同一行的控件必须同高（`heights.length === 1`） | 用户一眼能看出的「不整齐」，而且极容易在改 padding 时破坏 |
| 任何视口都不许横向溢出（`scrollWidth > clientWidth`） | 溢出就是 bug，没有例外 |
| ≤860px 主栏独占视口（≥90% 宽） | 三栏栅格优先级写错时，主栏会被挤进导航那一列 |
| 关键元素可见（`waitForSelector('#x:not(.bl-hidden)')`） | 结构重排后最容易丢的是「打开后不可见」 |
| 按钮内容居中（内容包围盒中心与按钮中心偏差 ≤1px） | 图标按钮少写一句 `display: grid; place-items: center` 就偏 1.5px，肉眼能看出 |
| 文字链接 hover 的 computed `text-decoration-line` 不含 underline，链接无 `border-bottom` | 全站视觉规范；浏览器 hover 断言在 P15，静态兜底在 `check-style.mjs` |
| 进入图谱 / Wiki 前后主侧栏宽度、导航项数、分类数一致 | P14：只切中间主区，不替换原筛选栏 |

对应代码：

```js
const LAYOUT_VIEWPORTS = [[390, 844], [768, 900], [1100, 900], [1440, 900]]
for (const [width, height] of LAYOUT_VIEWPORTS) {
  await page.setViewportSize({ width, height })
  await page.goto(ORIGIN + '/', { waitUntil: 'networkidle' })
  const probe = await page.evaluate(() => ({
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    main: Math.round(document.querySelector('.kb-main').getBoundingClientRect().width),
    toolbar: [...new Set([...document.querySelectorAll('.kb-toolbar button')]
      .filter((el) => el.offsetParent !== null)
      .map((el) => Math.round(el.getBoundingClientRect().height)))],
  }))
  if (probe.overflow > 0) layoutIssues.push(`${width}px 横向溢出`)
  if (probe.toolbar.length > 1) layoutIssues.push(`${width}px 工具条高度不一致`)
}
check('四档视口一致', layoutIssues.length === 0, layoutIssues.join(' | '))
```

### 改样式时的检查顺序

1. 改完先自己量一遍：`document.querySelectorAll('.某行 button')` 的高度集合应该是 1 个值；
2. 四个宽度都看一眼：390 / 768 / 1100 / 1440（栅格在 861 和 1180 两个断点会变）；
3. 状态都要覆盖：默认、抽屉、模态、批量模式、空态；
4. 最后跑 `verify-app.mjs`，它不是可选项。

## 三、图谱画布另有一套

`verification/verify-graph.mjs` 测的是画布行为（过滤不重排、滚轮不甩飞、空闲不跑 rAF，以及点击节点后
来源侧栏打开统一来源片段抽屉），那边不能用普通 DOM 断言，它自己开一个无头浏览器。

`verification/verify-app.mjs` 的 v0.38 段在真实浏览器里验证来源可信度的侧栏四档筛选、抽屉保存、卡片徽标、
来源片段显示和问答过滤；v0.37 段用 mock 的 `/api/kb/ask/stream` 验证问答范围、证据装配、复制与
重新生成（不等真实模型），并断言 Wiki 来源/上标抽屉、召回测试（含空态/错误态/来源抽屉）、编译状态、
操作记录与移动端视口；召回、来源、状态、记录接口本身不依赖模型。

## 四、性能与结构护栏（2026-12-05 定）

这几条不是建议，是有测试钉住的规则。违反了测试会红。

### 4.1 遍历类操作禁止 N+1

wiring 一个 `for` 循环里调 store 的单条接口，就是 N+1。90 篇的规模就能把
`lint` 拖到 **901 条 SELECT / 3.3 秒**。

| 操作 | 曾经的 SELECT 数 | 现在 |
|---|---:|---:|
| `kb_wiki.lint()` | 901 | **7** |
| `export_markdown_zip()` | 389 | **7** |
| `contradiction_pairs()` | 272 | **3** |
| `index_markdown()` | 2 | 2 |

做法：批量取数，一次取齐。

- 文章 + 来源 + 被引用数 → `kb_store.wiki_articles_bulk(states)`
- 全部出边关系 → `kb_store.wiki_relations_bulk()`
- 候选与来源指纹 → `kb_wiki._candidate_map()` / `kb_wiki._source_index()`

护栏：`tests/test_wiki_perf.py` 数 SQL 条数（不数耗时——耗时随机器波动，条数是确定的），
超过预算直接失败。新增遍历逻辑前先看它。

### 4.2 写进磁盘的派生文件必须能回收

`wiki/articles/` 曾经只写不删：**613 个文件 / 实际该有 96 篇**，517 个孤儿与归档页
永久堆着（4.3 MB → 896 KB）。

规则：任何"把数据写到文件"的功能，必须同时有对应的清理路径，并在启动自维护里跑一次。
现在是 `_sync_wiki_dir()`（清孤儿 + 重写 + 重建索引），由 `kb_wiki.maintenance()` 在
lifespan 里调用。

### 4.3 同一份内容只有一个生成器

`wiki/index.md` 曾经有两套实现：磁盘版（旧格式，带 `state` 列）和 HTTP 版
（新格式，带质量分与衰减排序），同一个文件名、两种内容。

规则：用参数区分落点，不要复制一份改改。现在是
`index_markdown(prefix=..., page="articles/{slug}.md")`。

### 4.4 名字必须与行为一致

`wiki_articles_live()` 曾经返回**全部**行（含 archived），而调用方都按 live 用，
`archive_below_threshold` 的 checked 因此报 260（实际 live 90）。

规则：`*_live()` 只返回 live，要全量就叫 `*_all()`。改名比"在调用点再过滤一次"好——
后者会让下一个调用者继续踩。

### 4.5 体量上限

| 对象 | 上限 | 现状（2026-12-05 清理后） |
|---|---:|---|
| 单个 Python 文件 | ~700 行 | 最大 `kb_store/reports.py` 710 |
| 单个函数 | ~150 行（`sync()` 例外 195） | 最大 `kb_store/sync.py:sync` 195，其余 ≤136 |
| 单个 service 包 | 不限模块数 | `kb_wiki/` 10、`kb_extract/` 5、`kb_graph/` 3 |

**已知例外**：`kb_store/sync.py:sync()` 195 行不拆。它是一个事务里的单条算法
（扫描 → 比对 → 写入 → 失效 AI sidecar），拆成几个 helper 会把同一个事务的
边界搞散，反而更难读也更难改。判断标准是「拆完是否更容易理解」，不是行数本身。

拆分方式统一沿用 `kb_store` 的路子：**包 + `__init__.py` 门面 + 契约测试**。

| 包 | 拆前 | 拆后 | 契约测试 |
|---|---:|---|---|
| `kb_wiki/` | 1338 行单文件 | 10 个模块，最大 306 | `tests/test_wiki_contract.py` |
| `kb_extract/` | 1067 行单文件 | 5 个模块，最大 358 | `tests/test_module_split_contract.py` |
| `kb_graph/` | 913 行单文件 | 3 个模块，最大 631 | 同上 |
| `kb_store/wiki.py` | 711 行 | `wiki.py` 390 + `wiki_meta.py` 332 | `tests/test_store_contract.py` |
| `kb_store/core.py` | 532 行（建表 + 迁移混在一起） | `core.py` 43（常量+门面）+ `schema.py` 325 + `migrate.py` 203 | 同上 |
| `routes/wiki.py` | 600 行（`wiki_article_html` 224） | 459 + `wiki_sections.py` 230 | e2e 的 wiki 段 |

拆包时的两条经验：

1. **AST 取函数区间会漏装饰器**——`node.lineno` 指向 `def/class` 行，
   `@dataclass` 会被丢掉，拆出来的类变成「有注解但没装饰器」，运行到 `_Part()` 才炸。
   取 `min([d.lineno for d in node.decorator_list] + [node.lineno])`。
2. **测试里的 `monkeypatch.setattr(包, "名字")` 会失效**——函数被拆到子模块后，
   它读的是**自己模块**的全局，打补丁要打在使用处（`kb_extract.media._ASR`），
   包名同函数名冲突时用 `sys.modules["app.services.kb_wiki.generate"]`。

### 4.6 测试不要依赖种子数据的偶然状态

`R1 分类进度随写入推进` 曾经假定"列表第一条是未分类的"，种子数据一变就假红。
规则：**先把前提断言出来**（挑一篇未分类的，挑不到就明确 skip），再断言增量。

## 五、提交前的最小清单

```bash
cd server && ../.venv/bin/python -m pytest -q     # 后端（385 passed + 1 skipped；或 npm test）
npm run check                                     # 语法 + 文字规范静态闸门
DSH_KB_PYTHON=$PWD/.venv/bin/python npm run test:ui
systemctl restart dsh-kb && curl -s 127.0.0.1:8816/healthz
```

**动了哪个页面，就跑对应的那个 verification 脚本**，不要只跑 verify-app。

## 六、不能提交的东西

`.gitignore` 已经挡住，这里写清原因：

| 文件 | 为什么 |
|---|---|
| `server/.env.local` / `server/.env.local*` | 本地模型开关与密钥路径 |
| `*.bak` / `*.bak-*` / `*.orig` / `*~` | 改配置留下的备份，永远不进仓库（2026-12-04 用户定） |
| `server/data/` | 索引库与 blob，可重建 |
| `verification/shots/` | 截图产物 |
