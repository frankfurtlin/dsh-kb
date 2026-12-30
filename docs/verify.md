# Verify

本仓库没有单一 verify 脚本；按改动范围跑下面的命令，详细测试约定见 [TESTING.md](TESTING.md)。

## 必跑

```bash
npm run check                                  # 语法 + 视觉/下划线静态闸门 + host 鉴权单测（CI 也跑）
npm run test:auth                              # host 半鉴权闸门（fake ctx/req/res，不依赖后端）
cd server && ../.venv/bin/python -m pytest -q  # 后端单测
```

基线（2026-12-31）：`npm run check` 通过（含 `verify-auth` 36/36）；`pytest` **385 passed（1 skipped）**。只把新增失败算回归。

## 界面改动

Playwright 脚本自行在回环地址拉起临时后端；`verify-app` 默认把 `server/data` 的索引快照拷到临时目录当种子，
其他脚本用各自隔离夹具。所有脚本都不碰生产索引。

```bash
DSH_KB_PYTHON=$PWD/.venv/bin/python npm run test:ui        # verify-app.mjs，基线 242/242
DSH_KB_PYTHON=$PWD/.venv/bin/python npm run test:graph     # verify-graph.mjs，12/12
DSH_KB_PYTHON=$PWD/.venv/bin/python npm run test:wiki-v3   # verify-wiki-v3.mjs，20/20
DSH_KB_PYTHON=$PWD/.venv/bin/python node verification/verify-trace.mjs  # 追溯页，26/26
DSH_KB_PYTHON=$PWD/.venv/bin/python node verification/verify-proxy.mjs  # host 半，12/12
npm run test:live                                       # 真实模型 6/6（需 DSH + AI 桥；消耗模型调用）
npm run test:dsh-smoke -- --url-file verification/.dsh-url  # 真实 DSH 只读面板 6/6（需登录 token）
```

- 动了哪个页面就跑对应脚本，不能只跑 `verify-app.mjs`（历史上追溯页入口变化只跑 verify-app 未发现）。
- CI（`.github/workflows/ci.yml`）只跑 `npm run check` + `pytest`，不跑 Playwright、`verify-live`、`verify-dsh-smoke`、`verify-dsh` 或外部抓取；界面改动需本地/远程手工跑。
- `verify-dsh-smoke.mjs` 需要已运行的 DSH Web 与真实登录 token（`--url` 直接给，或 `--url-file` 从文件读，
  避免 token 出现在命令行/日志里），只读检查侧栏槽位、`/kb` iframe 与嵌入 Wiki，不修改知识库数据；失败时保存
  `dsh-panel-failed.png`。`verify-dsh.mjs` 是覆盖完整面板操作的历史手工脚本，会写状态、调用模型，
  启动浏览器前要求显式 `--allow-writes`，只能对隔离的 DSH 实例运行，不要对生产运行。
  `verify-proxy.mjs` 不能替代真实宿主点击。
- `verify-app` / `verify-proxy` 默认用 8916；`verify-trace` / `verify-wiki-v3` 默认用 8917；`verify-live` 用 8919。跑前确认端口空闲。

## 环境与变量

- Python 3.11 + 仓库根 `.venv`（`pip install -r server/requirements.txt`）。
- Node（CI 用 24）+ 仓库根 `node_modules`。首次准备：
  `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm i && npx playwright install chromium-headless-shell`
  （仅装 headless shell；playwright 版本钉死在 package.json，别改成 `^`）。
- `DSH_KB_PYTHON` 选后端解释器（部分脚本默认 `/usr/bin/python3.11`；本机缺 `cryptography` 等依赖时显式传 `$PWD/.venv/bin/python`）。
- `verify-app` 的 `KB_VERIFY_SEED_DATA=<目录>` 换索引快照；`=0` 不播种（空库，用于空态）。默认用 `server/data`（存在 `kb.sqlite` 时）；复制后清空临时副本的问答 / 召回运行态。
- `verify-live` 用临时索引与临时报告（不写生产索引），但会真实调用 DSH 的模型桥；需要运行中的 DSH Web（默认 3080）、可用的默认模型和 `server/.ai-secret`，可用 `KB_AI_URL` / `KB_AI_SECRET_FILE` 覆盖。
- `KB_CHROMIUM=/usr/bin/chromium` 复用系统 Chromium（远程/容器验收）；`DSH_KB_PLAYWRIGHT_MODULES` 仅作显式覆盖。
- 远程容器：脚本在 tencentOS 容器按原路径挂载运行，需补 `python3` / `libgomp1` 并用 `DSH_KB_PYTHON` 指向仓库 `.venv`；
  测试仍只写临时库。

## 浏览器 / 真机步骤（UI 改动）

1. 先跑对应 `verification/*.mjs`；主应用要覆盖 390×844 / 768×900 / 1100×900 / 1440×900 四档视口。
2. 检查状态：默认、抽屉、模态、批量模式、空态、错误态；任何视口不得横向溢出。
3. 文字链接 hover 的 computed `text-decoration-line` 不含 underline、无下划线边框（P15 与 `check-style.mjs` 双重覆盖）。
4. 进入图谱 / Wiki 前后主侧栏宽度、导航项数和分类数不变（P14）。
5. 截图存 `verification/shots/`（gitignore），文件名带主题；不要提交截图。

## 需要保存的证据

- 命令、退出码与关键输出（通过/失败数，对比上面的基线）。
- UI 改动的截图路径与视口、验证场景；真机/远程验证记录下地址、步骤、结果。
- 无法自动验证的地方明确写未验证；不要把代码评审或构建通过写成 UI 验证。

## 无法自动验证 / 需手工确认

- DSH 侧栏槽位与真实登录闸门：`verify-dsh-smoke.mjs` 需跑着的 DSH 与登录 token（只读面板）；完整的 `verify-dsh.mjs` 需手工确认、要求 `--allow-writes` 且只能对隔离实例运行；`verify-proxy.mjs` 只覆盖 host 半反代/鉴权分支。
- 模型真实输出与质量：单测 / Playwright 默认 stub 模型；可选 `npm run test:live` 在临时库里经真实 DSH AI 桥完成一次流式问答、轮次落库和缓存命中（6 项，记录见上），会消耗一次真实模型调用、不在 CI；模型内容的正确性仍不是统计门禁。可跑 `cd server && ../.venv/bin/python -m app.cli_eval` 比较检索模式，但只有 16 条 query。
- 外部抓取（微信 / 小红书 / 知乎 / 通用网页）依赖本机脚本、网络与 cookie，CI 不覆盖；改投喂/剪藏需手工验证并记录。
- 真实 COS 镜像、blob 加密与恢复依赖 `~/.secrets/cos.env`、`kb-blob.key` 与网络，不在自动测试中。
- 真机启动方式：`cd server && ../.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8816`，
  健康检查 `curl -s http://127.0.0.1:8816/healthz`；安装为 systemd 见 `deploy/systemd/README.md`。
