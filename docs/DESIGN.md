# 设计系统（v0.16）

> 代码：`server/app/web/static/tokens.css` · 覆盖页：主面板 / 图谱 / Wiki / 追溯 / 公开页
> 参照：DSH Web 的 alias token（`@deepseek-ai/dsh-client-ui-theme/src/styles/design-platform.css`）

## 为什么有这一层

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

## token 表（值取自 DSH，浅色 / 深色）

| token | 浅色 | 深色 | 用途 |
|---|---|---|---|
| `--dsw-alias-bg-base` | `#ffffff` | `#151517` | 页面底 |
| `--dsw-alias-bg-layer-1/2/3` | `#ffffff` | `#232324` / `#2c2c2e` / `#353538` | 卡片 / 悬浮层 |
| `--dsw-alias-bg-subtle` | `#f9fafb` | `#1b1b1d` | 浅底块（chips、代码、TOC） |
| `--dsw-alias-label-primary/secondary/tertiary` | `#0f1115` / `#61666b` / `#81858c` | `#f9fafb` / `#cfd3d6` / `#adb2b8` | 正文三级 |
| `--dsw-alias-border-l1/l2/l3` | `rgba(0,0,0,.04/.10/.16)` | `rgba(255,255,255,.06/.12/.20)` | 发丝线 |
| `--dsw-alias-state-business-primary` | `#4176e6` | `#5686fe` | 品牌色 / 链接 / 焦点 |
| `--dsw-alias-interactive-bg-hover/active` | `rgba(38,49,72,.06/.10)` | `rgba(255,255,255,.08/.12)` | 悬停、按下 |
| `--dsw-radius-xs…panel` | 4 / 8 / 12 / 16 / 20 / 28 | 同 | 圆角阶 |
| `--dsw-ease` / `--dsw-duration` | `cubic-bezier(.4,0,.2,1)` / `.2s` | 同 | 动效 |

主题开关仍是 `<html data-theme="dark">`（插件沿用 localStorage 的 `bl_theme`）。五个页面都在
首次绘制前用同一段内联脚本定主题；图谱 / Wiki 这两个独立页也加了这段，不再跟
`prefers-color-scheme` 走。

**六类分类色是数据编码，不是品牌色**，统一成一套放在 `tokens.css`（`--cat-market` 等）：
主题青 `#389a8b`、产品蓝 `#4d88b3`、公司橙 `#ca8050`、指数玫 `#cc5e75`、人物紫 `#745ac3`、
地点黄 `#ac9042`。主面板、追溯页、图谱画布三处同一套。

## 各页改了什么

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

## 焦点与键盘（P1）

- 全局 `:focus-visible`：2px 品牌色 ring + 2px offset，与 DSH `focus.css` 同规范；
- 追溯页原文块和表格行原来不可聚焦，现在 `tabindex=0` + `role=button`，Tab 能走到、
  Enter/空格把它设为当前定位块；
- 卡片类组件用 `.ds-focus-ring`（内嵌 `box-shadow` 环），避免被 `overflow` 裁掉。

## 顺手修掉的真 bug（P1）

`_embed_worker` 补完向量后直接 `return`，线程永久退出——之后新投喂的文档，块永远没有向量
（实测卡了 295 块）。改成常驻：补完后转 `EMBED_IDLE_INTERVAL`（默认 120s）低频巡检，
有新内容自动续上。验证：修复前 22,576/22,871，修复后 **22,871/22,871**。

## 验收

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

## v0.16.1 修复（本轮）

1. **「查看原文」白屏**：`/api/kb/blob/<sha>` 对 `text/html` 返回了 `Content-Disposition: attachment`，
   文档查看器的 iframe 直接收到下载响应。文本类（html/plain/markdown）改为 `inline`，
   `?download=1` 仍是附件；HTML 仍带 `CSP sandbox; script-src 'none'`。
2. **设置按钮只能开不能关**：齿轮改成 `kbAiToggle()`，再点一次关闭，`aria-expanded` 同步；
   同一套行为扩到剪藏 / 投喂 / 问答三个面板，Esc 按「帮助 → 模型设置 → 剪藏 → 投喂 → 问答 → 抽屉」的顺序逐层关闭。
3. **图标**：侧栏四宫格 + 面板 `▤` + favicon 统一换成一本打开的书（`icon-book.svg` / `icon-192.png`）。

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

## v0.16.4

原文查看器改为**居中栏**：`body { max-width; margin: 0 auto }`。宽内容（HTML 报告）用 1040px 列，
窄内容（markdown / 纯文本）用 880px 列，标题、标签与正文左边缘对齐。
深色主题下报告仍保持自身白底（「深色桌面上的一张纸」），这是刻意保留的。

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

## v0.16.6

排序下拉的箭头改用自绘 chevron（`appearance: none` + 绝对定位的 SVG）：
原生 `<select>` 的箭头各浏览器/系统内缩不一致（Chrome 约 4px、Firefox/Safari 更靠里），
看着像"离右边缘太远"。现在固定在距右边缘 6px，配色跟随 `--kb-text-3`，宽屏/窄屏一致。

## 已知未做

- 问答 / 剪藏 / 投喂三个面板仍是主面板内的抽屉，按钮层级已随 `style.css` 统一，但
  没有单独截图验收；
- 移动端筛选栏在 390px 下仍偏挤（P2）；
- 空态文案中英混排（“SOURCES / LIVE”）还未统一（P2）。
