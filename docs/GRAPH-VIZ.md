# 图谱画布（v0.15）

> 状态：画布交互与性能约束仍有效；v0.35 起视觉 token 以 [DESIGN.md](DESIGN.md) 为准，旧 Neural 风格见
> [CHANGELOG.md](CHANGELOG.md)。
>
> 代码：`server/app/web/static/graph-canvas.js`（零依赖手绘 canvas）· 页面：`GET /graph/canvas`
> 验收：`verification/verify-graph.mjs`（10 条断言，含「灵敏度」回归）

## 为什么重写

旧版画布（`graph.py` 里 420 行内联 JS）有两个被点名的问题：

1. **不好看**：节点是「果冻球」式整球径向渐变 + 背景一张水母纹理，边是均匀的棕色曲线，
   标签只在 ≥30 篇时出现且互相压。
2. **太灵敏**：过滤框 `input` 事件直接触发 `layout()`，**每敲一个字重跑 320 次力迭代**；
   滚轮每次 `scale *= 1.12`（触控板一次滑动连发几十个事件 → 镜头直接飞出）；
   hover 命中半径 `radius+4`，鼠标划过就闪；只要 hover 就常驻 rAF 重绘。

## 调研（GitHub）

| 候选 | 星数 | 为什么没直接引 |
|---|---|---|
| [jacomyal/sigma.js](https://github.com/jacomyal/sigma.js) | 12.2k | WebGL，几千节点很稳；需要 graphology，两个包 ~300KB，且它自带的审美要全量改写才能贴这份纸色 |
| [vasturiano/3d-force-graph](https://github.com/vasturiano/3d-force-graph) | 6.6k | 3D 视觉强，但这份 118 节点 / 722 边的数据在 3D 里更难读（社区结论也一致） |
| [relation-graph/relation-graph](https://github.com/relation-graph/relation-graph) | 2.3k | 中文知识图谱组件，配置项多、输出偏「业务图」而非「编辑式图」 |
| [enduserlab/canvas-renderer](https://github.com/enduserlab/canvas-renderer) | — | Obsidian 风格的分层配色 + 空间布局，正好是这支抖音演示的审美来源 |
| [Mind Elixir](https://github.com/SSShooter/mind-elixir-core) | 3.1k | 零依赖 33KB，但它是思维导图内核，不是关系图 |

结论：**不引库，借手法**。项目本身是「零 CDN、零构建」的约定，而这些库的默认样式本来也要全部重写；
真正值钱的是它们处理这类图的具体做法，不是那堆代码。

## 借了什么

- **按组上色**（Obsidian / canvas-renderer）：六类实体一色 —— 主题 `#389a8b`、产品 `#4d88b3`、
  公司 `#ca8050`、指数 `#cc5e75`、人物 `#745ac3`、地点 `#ac9042`，和追溯页同一套色板。
- **布局一次成交**（sigma.js 的 ForceAtlas2 思路）：300 次力迭代 + 120 次碰撞松弛，跑完就停，
  结果写进 `sessionStorage`，下次直接复用；**空闲不跑 rAF**。
- **只点亮邻域**（Obsidian hover）：hover / 选中一个节点时，邻边换成节点色的实线，其余压到 28%。
- **焦点才发光**（cosmos.gl）：只有 hover / 选中 / 检索命中的节点有光晕，不再全图发光。
- **标签密度控制**（sigma.js `labelRenderedSizeThreshold`）：只给前 10 个枢纽 + 焦点 + 命中节点，
  胶囊底 + AABB 碰撞避让，缩得太小就不画。

## 灵敏度改了什么

| 位置 | 旧行为 | 新行为 |
|---|---|---|
| 过滤框 | 每敲一个字 `layout()`（320 次迭代） | 160ms 防抖 + **只压暗不重排**，节点坐标完全不动 |
| 滚轮 | `scale *= 1.12` 每次 | `exp(-clamp(deltaY,±60) * 0.0016)`，单次最多放大约 9%，总上限 3.2 |
| 拖拽 | 任何位移都算拖动（1px 就开始平移、点击失效） | 4px 阈值内仍算点击；超过才平移 |
| hover 命中 | `radius + 4` 宽松命中 | `max(radius*scale+3, 7)`，并在 `mouseleave` 清空 |
| 空闲重绘 | hover 时常驻 rAF | 只有流光（760ms）在跑，其余时候零帧 |
| 视角适配 | `fit()` 用物理坐标，节点飞出几千单位后算出 scale=0.3 | 布局后**归一化到画布比例**再 fit，镜头稳定在 0.4–1.5 |

## 验收（`verification/verify-graph.mjs`）

自带 Xvfb 外的无头浏览器、临时数据目录与种子图谱，断言 10 条，其中四条专门盯「灵敏度」：

```
PASS 输入过滤不重排（节点坐标与镜头都不变） — positions=same scale 0.89→0.89
PASS 一次巨大滚轮只放大约一成、不甩飞 — scale 0.887→0.977
PASS 连续狂滚也停在缩放上限内 — scale=3.20
PASS 2px 手抖不算拖动，节点照常打开 — 上证指数 实体 · 指数 · 2 篇报告提及
PASS 静置 1.2 秒不再持续重绘 — rAF=1
```

跑法：

```bash
DSH_KB_PYTHON=$PWD/.venv/bin/python node verification/verify-graph.mjs
```

## 截图

- `docs/review-shots/35-graph-canvas-light.png`（浅色全图）
- `docs/review-shots/36-graph-canvas-lit.png`（检索命中的 40 个节点点亮、其余压暗）
- `docs/review-shots/37-graph-canvas-dark.png`（深色）

## 已知取舍

- 分组**没有画虚线轮廓**：这份数据里公司/指数/主题本来就高度重叠，轮廓会互相盖住糊成一团，
  所以只用颜色区分。
- 宽屏下坐标做的是非等比归一化（x/y 分别缩放）以铺满画布；节点半径在屏幕空间计算，所以圆形不变形。
- 布局是每次会话算一次（首次约 1.5–2 秒，之后走缓存）；点「重新布局」才会重算。
