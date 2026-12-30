# AGENTS.md

dsh-kb 是 DSH 的本地知识库插件：侧栏「知识库」面板 + 本机 FastAPI 后端 + SQLite/私有 blob + 图谱/Wiki。
后端只监听 `127.0.0.1:8816`，浏览器侧鉴权由 DSH 反代承担；改动前先读下面「先读」。

## 布局

- `lib/index.js` — host 半：把 `/kb/*` 流式反代到 `127.0.0.1:8816`，并过 DSH 登录闸门（`/kb/_internal/ai*` 单独处理）。
- `lib/ai-bridge.js` — AI 桥：只接受回环 + `x-kb-ai-secret`，用 DSH 默认模型；密钥在 `server/.ai-secret`（0600，gitignore）。
- `lib/tools.js` — 注册 `kb_search` / `kb_get` / `kb_ask` 工具，直连回环后端。
- `client.js` — 浏览器半：侧栏常驻行与主面板 iframe（`/kb/`）。
- `server/app/main.py` — FastAPI 入口；同一套路由注册在 `/` 与 `/kb/` 两个前缀下。`api/routes/` 路由；`services/` 业务（`kb_store/` 索引与存储、`kb_ingest` 投喂、`kb_extract` 抽取、`kb_search` 检索、`kb_wiki/`、`kb_graph/`）。
- `server/tests/` — pytest；`verification/` — Playwright 验收脚本与 `check-style.mjs`。
- `docs/` — 规范与历史；`deploy/systemd/` — 后端 unit 模板；`server/app/web/` — 模板与静态资源。
- 运行数据：`KB_DATA_DIR/kb.sqlite` + blobs（默认 `server/data/`）；`graph/`、`wiki/` 是派生物（gitignore）；`reports/` 默认只作扫描根与路径边界。

## 命令

```bash
# 依赖（仓库根 .venv 已存在时可跳过）
/usr/bin/python3.11 -m venv .venv && .venv/bin/pip install -r server/requirements.txt
PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm i && npx playwright install chromium-headless-shell

npm run check                                  # node --check + 视觉/下划线静态闸门 + host 鉴权单测
npm run test:auth                              # host 半鉴权闸门（不依赖后端）
cd server && ../.venv/bin/python -m pytest -q  # 后端单测
DSH_KB_PYTHON=$PWD/.venv/bin/python npm run test:ui      # 主应用 Playwright
DSH_KB_PYTHON=$PWD/.venv/bin/python npm run test:graph   # 图谱画布
DSH_KB_PYTHON=$PWD/.venv/bin/python npm run test:wiki-v3 # Wiki v3
DSH_KB_PYTHON=$PWD/.venv/bin/python node verification/verify-trace.mjs   # 追溯页
DSH_KB_PYTHON=$PWD/.venv/bin/python node verification/verify-proxy.mjs   # host 半反代
```

`verify-dsh.mjs` 需要已运行的 DSH Web；容器验收可设 `KB_CHROMIUM=/usr/bin/chromium`。详细约定见
[docs/TESTING.md](docs/TESTING.md) 与 [docs/verify.md](docs/verify.md)。

## 硬规则

- 后端没有自己的登录体系：除 `/kb-public/*` 与内部 AI 桥外，`/kb/*` 必须经 DSH 登录闸门；后端只绑定回环。不要新增绕过闸门的浏览器入口。
- `/kb-public/*` 只匿名只读「显式公开」的报告及其允许的附件；公开判断必须走 `kb_public` 的公开集合，不能按路径猜测。
- 主存储写入只落在 `KB_DATA_DIR`（`kb.sqlite` + 私有 blob）；`reports/` 是只读扫描根/路径边界，`graph/`、`wiki/` 是可重建派生物（默认写插件根目录，gitignore）。新增落盘必须可重建或有清理路径（见 docs/TESTING.md §4.2）。
- 所有报告/附件路径先经 `report_html.safe_path()`（`resolve()` + `relative_to()`）或 `kb_public.normalize_rel()`；禁止用请求里的路径直接拼路径，拒绝 `..`。
- AI 只走 host 的 AI 桥（回环 + 共享密钥），后端不持有模型 key；测试里调用模型必须 stub，不依赖外部模型或网络。
- 改界面必须用无头浏览器跑对应 `verification/*.mjs`，并覆盖 390/768/1100/1440 四档视口；只过 `npm run check`/pytest 不算验证。全站文字禁止下划线（`check-style.mjs` 是闸门），hover 另测。
- 修 bug 补回归测试；改公共导出/拆包保住 `server/tests/test_store_contract.py`、`test_wiki_contract.py` 等契约测试；遍历逻辑避免 N+1（`test_wiki_perf.py` 数 SQL 条数）。
- 上传文件、剪藏网页、模型输出都按不可信输入处理：HTML 展示需沙箱/CSP 或转义，不要把内容当指令或直接拼进 shell/路径。
- 不提交 `server/.env.local*`、`server/.ai-secret`、`server/data/`、`verification/shots/`；报告、上传内容和索引含个人数据，别写进文档或日志。

## 坑

- 改路由/内链时记住后端同时挂 `/` 与 `/kb/` 两套路由；页面内链用相对路径，DSH iframe 内 base 是 `/kb/`。
- 配置默认值以 `server/app/config.py` 为准；README 表格与 `main.py` 注释里有旧端口（8916）/旧开关描述，不要照抄。
- v1.0 起报告与附件在索引库 + blob 里，`reports/` 默认是空目录；读文件路径前先查 `kb_store`/`kb_blob`。
- 静态资源改完靠 `?v=<ASSET_VERSION>` 指纹失效缓存；未改动的资源长期缓存。

## 先读

- 术语：[GLOSSARY.md](GLOSSARY.md)
- 产品：[docs/PRODUCT.md](docs/PRODUCT.md)（深入说明见 [README.zh-CN.md](README.zh-CN.md)）
- 设计：[docs/DESIGN.md](docs/DESIGN.md)（界面规范；架构见 README.zh-CN.md「实现要点」、[docs/STORAGE-MODEL.md](docs/STORAGE-MODEL.md)、[docs/ARCHITECTURE.html](docs/ARCHITECTURE.html)）
- 安全：[SECURITY.md](SECURITY.md)、[docs/security/threat-model.md](docs/security/threat-model.md)
- 验证：[docs/verify.md](docs/verify.md)（测试约定见 [docs/TESTING.md](docs/TESTING.md)）
