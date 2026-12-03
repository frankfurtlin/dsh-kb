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

CSS 的问题单元测试看不见，必须真起服务、真开页面。工具是 `verification/verify-app.mjs`（Playwright）：

```bash
KB_VERIFY_SEED_DATA=$PWD/server/data \
DSH_KB_PYTHON=$PWD/.venv/bin/python \
node verification/verify-app.mjs
```

它会在临时目录起一个用例数据库（种子来自 `server/data` 的索引快照），跑 150+ 条检查，失败时退出码非 0。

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
cd server && ../.venv/bin/python -m pytest -q            # 后端
npm run check                                            # 仓库自检
KB_VERIFY_SEED_DATA=$PWD/server/data \
DSH_KB_PYTHON=$PWD/.venv/bin/python \
node verification/verify-app.mjs                         # 界面
systemctl restart dsh-kb && curl -s 127.0.0.1:8816/healthz
```
