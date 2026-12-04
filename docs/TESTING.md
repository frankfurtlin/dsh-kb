# 测试怎么写：三层护栏

这个插件出过的问题集中在三类，每一类都有对应的护栏。改代码前先看这张表。

| 问题类型 | 例子 | 护栏在哪 |
|---|---|---|
| 后端行为改错 | 公开接口 404、分类迁移跑两次 | `server/tests/*.py`（pytest） |
| 接口被悄悄删/改名 | 拆 `kb_store` 时丢了导出 | `server/tests/test_store_contract.py` |
| 界面改坏 | 按钮高度不一致、移动端主栏被挤成 248px、「公开」徽标竖排 | `verification/verify-app.mjs` 的布局一致性段 |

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
DSH_KB_PYTHON=$PWD/.venv/bin/python npm run test:ui      # 主应用 161 条
DSH_KB_PYTHON=$PWD/.venv/bin/python npm run test:graph   # 图谱画布 10 条
DSH_KB_PYTHON=$PWD/.venv/bin/python node verification/verify-trace.mjs   # 追溯页 26 条
```

脚本默认用仓库自己的 `server/data` 索引快照当底座（开箱即可跑）；`KB_VERIFY_SEED_DATA=<目录>`
换一份快照，`KB_VERIFY_SEED_DATA=0` 表示不播种（空库，用来测空态）。

`DSH_KB_PLAYWRIGHT_MODULES` 仍保留为**显式覆盖**（指向另一份 playwright），默认不用设。

脚本找不到 playwright 时会直接告诉你装什么、怎么装，而不是抛一句 `MODULE_NOT_FOUND`。

### 为什么只装 headless shell

我们永远以 `headless: true` 启动，完整 chromium（~390MB）用不到。装 headless shell
（~280MB）就够了，两者加起来能省一半。playwright 版本在 `package.json` 里**钉死到精确版本**
（不用 `^`）——`^` 会漂到大版本，触发重新下载整套浏览器。

### 三套界面验收的分工

| 脚本 | 覆盖 | 需要什么 |
|---|---|---|
| `verify-app.mjs` | 主应用：列表/抽屉/模态/问答/布局不变式/wiki 页 | 无外部依赖 |
| `verify-graph.mjs` | 图谱画布：过滤不重排、滚轮不炸、空闲不重绘 | 无外部依赖 |
| `verify-trace.mjs` | 追溯页：命中 → 光线 → 原文块定位 | 无外部依赖 |
| `verify-dsh.mjs` | DSH 宿主内嵌面板 | 需要跑着的 DSH Web（3080） |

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

`verification/verify-graph.mjs` 测的是画布行为（过滤不重排、滚轮不甩飞、空闲不跑 rAF），
那边不能用普通 DOM 断言，它自己开一个无头浏览器。

## 四、提交前的最小清单

```bash
cd server && ../.venv/bin/python -m pytest -q     # 后端（或 npm test）
npm run check                                     # 语法自检
DSH_KB_PYTHON=$PWD/.venv/bin/python npm run test:ui
systemctl restart dsh-kb && curl -s 127.0.0.1:8816/healthz
```

**动了哪个页面，就跑对应的那个 verification 脚本**，不要只跑 verify-app。

## 五、不能提交的东西

`.gitignore` 已经挡住，这里写清原因：

| 文件 | 为什么 |
|---|---|
| `server/.env.local` / `server/.env.local*` | 本地模型开关与密钥路径 |
| `*.bak` / `*.bak-*` / `*.orig` / `*~` | 改配置留下的备份，永远不进仓库（2026-12-04 用户定） |
| `server/data/` | 索引库与 blob，可重建 |
| `verification/shots/` | 截图产物 |
