# Threat Model

本文件描述 dsh-kb 当前（v0.40.3，2026-12-31）的真实安全环境，不代替 [SECURITY.md](../../SECURITY.md)。
仓库里的资料多为个人内容，插件设计为单用户自托管；下面的“待确认”项无法只靠仓库代码确认。

## 资产

- 知识库内容：`KB_DATA_DIR/kb.sqlite`、私有 blob（报告 / 上传文件 / 剪藏 / 音视频转写）、检索与向量索引、
  AI 摘要/标签/分类与事件记录，以及派生的 `graph/`、`wiki/`。
- 写入状态与公开状态：已读 / 收藏 / 公开标记、`report_events`、来源可信度与适用范围。
- 问答与运营数据（v0.40）：`qa_turn`（会话 id、问题、答案、引用、检索轨迹、反馈）、`qa_card`（问答卡 /
  查询缓存及其知识指纹）、`recall_run` / `recall_case`（最近召回查询与评测题）、`compile_action` 审计。
  这些记录可能包含用户的问题、模型答案与报告片段；只存在 `kb.sqlite`，不进入公开站，也没有导出接口。
- 知识版本：`knowledge_version` 由 SQLite 触发器在 reports / report_tags / wiki_article / wiki_page /
  wiki_fact / wiki_question / wiki_conflict 的知识字段变化时递增，作为缓存 / 问答卡指纹；阅读状态、
  观看计数、向量与同值写不推进版本；标签关系变化会推进版本。
- 阅读状态版本：`state_version` 只由 reports 的 read / starred / later / public 变化推进；带 `view`
  筛选的问答缓存和问答卡在此基础上追加指纹，普通缓存不因阅读状态变化失效。触发器定义在连接时按
  规范化 SQL 比较，定义漂移时自动重建。
- 凭据与密钥（均在仓库外或被 gitignore）：`server/.ai-secret`（AI 桥共享密钥，0600）、
  `~/.secrets/kb-blob.key`（blob AES-256-GCM 密钥）、`~/.secrets/cos.env`（COS 凭据）、
  `server/.env.local`（本地配置，如 `ZHIHU_COOKIE`）、DSH 的会话 cookie/登录凭据。
- 服务与资源：DSH Web 的登录闸门、后端 `127.0.0.1:8816`、DSH 默认模型额度、COS 桶对象。
- 公开面：作者主动公开的报告页与附件；公开链接本身是 bearer 能力的凭据。

## 入口与不可信输入

- 浏览器经 DSH 反代的 `/kb/*`：已登录的 DSH 会话；请求体、路径、查询参数一律不可信。
  渲染入口包括面板数据、上传/剪藏文档、`/kb/doc/<uid>` 查看器、`/kb/blob/<sha>`、`/reports/*`。
- 匿名 `/kb-public/*`：GET/HEAD，只应覆盖显式公开的报告与允许的附件。公开内容（含剪藏 HTML）可能来自外部网页。
- 直接访问 `127.0.0.1:8816`：后端无认证，任何能连回环的本机进程都可读写。
- 投喂 `POST /api/kb/ingest`、`POST /api/kb/upload`：任意文件（上限默认 512 MB）、文本、`http(s)` 链接；
  HTML / PDF / Office / 图片 / 音视频都进入本机解析器。剪藏入口会抓取公众号 / 小红书 / 知乎 / 通用网页。
- AI 桥 `/kb/_internal/ai`、`/ai/stream`、`/ai/status`、`/models`：只接受回环 + 共享密钥；请求可携带 provider/model。
- 模型输出：摘要、标签、分类、Wiki、图谱节点/边由模型基于（可能来自外部的）内容生成。
- 问答与运营请求（v0.40）：`POST /api/kb/ask` 的 `question` / `session_id` / `scope` / 筛选与 `refresh`，
  `POST /api/kb/qa/feedback`、`/qa/cards`，`/api/kb/recall` 的查询 / 参数 / 评测题，`/api/kb/compile/run`
  的动作名，以及图谱 `?node=`、Wiki subject 与待播报的搜索词；都按不可信输入处理。它们走与其余
  `/api/kb/*` 相同的登录校验：`/kb` 路由在 webserver 以 `auth: 'anonymous'` 注册、由插件自己的
  `rejectUnprivileged` 先做 Host/Origin 信任检查再调用 DSH 登录服务（fail-closed），不新增公开入口；
  内部 AI 桥在登录校验之前只处理精确的 `/kb/_internal/*` 路径，并要求回环 + 共享密钥。SQL 全部参数化，
  前端构造 HTML 时转义；问题上限 2000 字，问答卡的问题 / 答案 / 引用分别限制 2000 / 50000 / 20 条，
  citations / assembly / trace 经过结构归一化，非法删除路径 ID 与超范围 `turn_id`（超过 2^63-1）
  返回结构化 400，显式字段卡片若 trace 自称无证据也会被拒绝；审计 payload 截断记录。
- 本地文件：`reports/` 扫描根、`graph/` 与 `wiki/` 派生物；由本机操作者或插件写入。
- 外部服务：DSH 的模型 provider、COS、`KB_EMBED_HF_ENDPOINT`（模型下载）、被抓取网站、平台抓取脚本。

## 信任边界

1. 浏览器 → DSH Web → host 插件：DSH 提供登录会话与 `webserver/authorize` 的 Host 围栏；`/kb` 路由在 webserver
   以 `auth: 'anonymous'` 注册，由插件在 `lib/index.js` 的 `rejectUnprivileged` 对每个浏览器请求重做
   Host/Origin 信任检查（`connection.isTrustedRequest`）并调用登录服务的 authenticate 校验登录态：
   0.4+ 为 `connection:authentication`，0.3 / 0.2.3 为 `connection.authentication`；有
   `connection.requestRejection` 的旧版优先使用它。取不到接口、校验异常或未知返回形状一律 401/403（fail-closed）。
2. host 插件 → 后端回环 `127.0.0.1:8816`：后端没有自己的登录代码，信任任何本机请求；工具（`lib/tools.js`）
   也直接走回环。这里的安全完全依赖“只绑定回环 + 主机访问控制”。
3. 后端 → AI 桥：回环 + `x-kb-ai-secret`（`server/.ai-secret`，0600）；桥再用 DSH 默认模型。能读密钥的本机进程
   可以消耗模型额度并选择 provider/model，这是有意的本机信任。
4. 后端 → COS：blob 在本地用 AES-256-GCM 加密（AAD 绑定 sha，文件格式 `KBENC1 | nonce | ciphertext+tag`），
   大文件主存 COS、小文件也加密镜像；桶按公开读设计，因此只能上传密文。密钥不进 COS、不进仓库。
5. 后端 → 匿名公网（`/kb-public/*`）：只由 `public_site.py` 路由提供，按 `kb_public` 的公开集合与附件白名单输出；
   `/kb-public` 之外的路径不应被 Caddy 反代到后端。
6. 后端 → 本机解析工具 / 互联网：LibreOffice、pdftotext/pdftoppm、ffmpeg/ffprobe、tesseract、SenseVoice 与
   平台抓取 bash 脚本以服务账号运行；未发现操作系统级沙箱。

## 认证 / 授权假设

- 登录身份与可信请求规则由 DSH 提供；插件没有独立账号、密码、session 或登录页。`/kb` 路由自管闸门，
  内部 AI 路径只按回环 + 密钥放行。部署假设：没有把 8816 暴露到回环之外，且 DSH 的登录服务可信；
  后端只监听回环由 systemd 模板约束，实际主机配置待确认。
- 单用户：任何通过 DSH 登录的人都能读/写整库；没有按用户隔离、没有每用户视图。身份只来自 DSH 登录。
- `kb_search` / `kb_get` / `kb_ask` 工具和浏览器共用同一个后端权限；agent 已由 DSH 会话授权，工具不再二次认证。
- 公开链接是 bearer 能力：谁拿到 URL 谁就能读；无密码、无有效期，取消公开后旧链接立即 404（但外部已缓存的副本不受控）。
- 状态修改接口没有仓库内 CSRF token；防护依赖 DSH 的会话 cookie/同源策略与 Host/Origin 检查，具体 cookie 属性待确认。
- AI 桥的调用方是后端进程（共享密钥），不是浏览器用户；密钥文件可读或可写的主机用户可冒用。

## 特权操作与高风险组件

- **写入**：`KB_DATA_DIR` 的 SQLite 迁移、blob 写入/删除、`graph/` 与 `wiki/` 的 markdown 重写（启动自维护会清孤儿）。
  报告路由路径经 `report_html.safe_path()`（`resolve()` + `relative_to()`）或 `kb_public.normalize_rel()` 校验；
  新增路由必须复用同样的边界，不能直接拼请求路径。
- **上传与解析**：`kb_extract` 调 `soffice`、`pdftoppm`/`pdftotext`、`ffmpeg`/`ffprobe`、`tesseract`、SenseVoice；
  `kb_clip` 以 `bash` 委托本机抓取脚本（含平台 cookie）。输入来自用户/外部，存在解析器漏洞与资源耗尽风险，
  当前只有超时和大小上限（`KB_INGEST_MAX_BYTES`、抓取超时、Office 120s）等约束。
- **网络抓取**：URL 投喂与剪藏通用网页统一走 `services/url_safety.py`：只允许 http/https，拒绝带用户名/密码的
  URL；拒绝回环/私网/link-local/组播/保留/未指定地址（域名先解析，所有解析结果都必须是公网单播），重定向不交给
  requests/trafilatura 自动跟随，而是逐跳重新校验；默认拒绝内网，`KB_INGEST_ALLOW_PRIVATE_URLS=1` 可显式放行。
  `kb_clip` 的微信/小红书/知乎分支仍由外部 bash 抓取脚本执行：入口 URL 会先校验，但脚本自身跟随的重定向不在
  逐跳校验内（见“已知限制”）。
- **模型调用**：经 AI 桥使用 DSH 默认模型；可被入库事件、面板操作、工具与脚本触发，消耗模型额度并把输出写入索引/
  派生物。源内容可能含提示注入，诱导摘要、标签或 Wiki 失真；不作为代码执行通道，但影响数据与用户判断。
- **公开切换**：`POST /api/kb/public` 立即暴露报告及其受控附件；只有真实存在的 `.html/.htm` 报告可公开，非公开路径 404。
- **问答与运营写入（v0.40）**：`qa_ask` 会把问答、缓存命中与来源写入审计；`qa_feedback` / `qa_card_*` /
  `recall_*` / `compile_action` 增加新的 `report_events` 种类与 `GET /api/kb/events?kind=` 过滤。答问权限仍与
  读整库相同（单用户），没有按人隔离，也没有速率限制；`compile/run` 会真实触发布块、嵌入、图谱或 Wiki 构建并可能消耗
  DSH 模型额度（Wiki 动作在 AI 未配置时禁用），只对已登录使用者开放，不新增外部网络目标。
- **HTML 展示**：`/kb/doc/<uid>` 对 HTML 走 shadow DOM，取 blob 时 `inline=1` 会先去 `<script>`/`on*` 并带
  `CSP: sandbox; script-src 'none'; object-src 'none'`；`/kb/blob/<sha>` 对 HTML 也加同样 CSP。
  `/kb/reports/*.html` 与 `/kb-public/reports/*.html` 带 `Content-Security-Policy`
  （`default-src 'self'`、`script-src 'self' 'unsafe-inline'`、`style-src 'self' 'unsafe-inline'`、
  `connect-src 'none'`、`object-src 'none'`、`frame-src 'none'`、`base-uri 'self'`、`form-action 'self'`）、
  `X-Content-Type-Options: nosniff` 与 `Referrer-Policy: no-referrer`；报告依赖内联图表脚本、`shell.js` 与
  localStorage，因此不采用禁脚本或 opaque sandbox（见“已知限制”）。
- **凭据**：AI 桥密钥自动生成 0600；blob 密钥默认 0600；仓库忽略 `.env.local*`、`.ai-secret`、`server/data/`。

## 代码之外无法确认的假设

- 主机是否只让 8816 监听回环、是否额外放行局域网/公网；systemd 模板默认 `User=root`，README 建议改专用账号，
  实际是否已改、数据目录权限是否收紧待确认。
- DSH 登录闸门的实现细节：0.3 与 0.4+ 分支、会话失效、退出登录、cookie SameSite/CSRF 行为，以及宿主是否始终把
  `/kb/*` 交给本插件闸门，均由 DSH 负责（待确认）。
- Caddy 是否只把 `/kb-public/*` 反代到后端、`KB_PUBLIC_BASE_URL` 是否一致；若把其他路径也反代到后端，
  会绕过 DSH 鉴权（待确认）。
- COS 桶权限、生命周期和凭据管理；桶是否确为公开读、是否只存密文，仓库无法验证。
- 本机网络出口、抓取脚本与外部 CLI 的安装版本/权限、抓取脚本对 URL 参数的处理（待确认）、
  DSH 模型 provider 的额度与数据政策。
- 宿主操作系统与用户隔离：SECURITY.md 明确不处理已取得本机 shell/root 的攻击者。

## 已知限制

- **SSRF（残余）**：通用抓取已做 URL/IP 校验与重定向逐跳校验；仍有两个残余面：微信/小红书/知乎平台脚本由
  外部 bash 脚本抓取，入口 URL 校验后脚本可自行跟随重定向；DNS 在校验与真正连接之间可能发生重绑定。
  已接受（仅 DSH 已登录用户可触发；收紧平台脚本需改外部脚本或改为受控抓取）。
- **无速率限制/资源隔离**：上传可达 512 MB、批量 20 个文件，Office/音视频解析会起本机子进程；并发请求可能拖慢或打满 CPU/内存。
  待产品决策：上传/投喂/剪藏的最小并发与速率限制（阈值、拒绝语义、多用户语义需产品确定；当前仅剪藏串行、单次大小/数量/超时上限）。
- **问答数据积累**：会话、FAQ、召回历史与审计只在 `kb.sqlite` 追加，没有自动清理 / 保留期；自动查询缓存会在
  新缓存写入后清理过期行并保留最近 200 条。知识版本由触发器维护，读取为单行查询，不再每次问答全库散列。
  问题 / 答案 / 引用已有长度与结构校验；知识版本不包含阅读状态，避免普通缓存因已读 / 收藏失效，带
  `view` 状态筛选的缓存另用状态版本失效，列表 / 统计 / 过期清理都按每张卡片的筛选计算复合指纹。若要长期
  多用户使用，仍需要单独设计保留期与限额。
- **单用户全局状态**：没有多租户隔离或读权限审计；`report_events` 只记录变更，不记录谁读过什么。
- **公开链接无密码、无过期**：取消公开只保证此后 404；已复制、缓存或 CDN/浏览器缓存的副本无法收回。公开 HTML 页
  已带 CSP（见上），但脚本策略仍允许本站与内联脚本，因此被标记公开的 HTML 仍会在公开站同源执行脚本。
  已接受：公开/文件型报告按作者可信内容对待，不要将任意外部 HTML 标记公开。
- **报告 HTML 不使用 sandbox/禁脚本**：报告依赖内联图表与本地 `shell.js`（localStorage/剪贴板/表单），
  用 `script-src 'none'` 或 opaque sandbox 会破坏现有页面；当前用 CSP 限制外部连接、插件与 `<base>` 劫持，
  并保留脚本以维持功能。已接受：`/kb/reports/` 只应存放作者可信内容，不要把任意外部 HTML 直接放进 `reports/`。
- **模型内容不可信**：AI 摘要/分类/Wiki/事实可能有误；Wiki 回验按配置可选（`KB_WIKI_VERIFY_ON_GENERATE` 默认关），
  来源可信度靠人工标注。问答答案、检索轨迹里的人话摘要和缓存内容同样是模型或检索结果，只应作为带引用的草稿；
  引用校验只检查 `[n]` 是否越界，不证明来源真的支持该结论。
- **数据可用性**：DB 型文档与 blob 只在索引/blob/密钥里；删除或损坏 `kb.sqlite`、blob 目录或 blob 密钥会丢失内容，
  备份需同时覆盖三者（见 README.zh-CN.md 的备份说明）。
- **第三方解析/抓取**：LibreOffice、ffmpeg、tesseract、SenseVoice、抓取脚本与 Playwright 不在仓库内；其漏洞与版本漂移
  由本机安装负责。CI 不执行真实外部抓取、COS 镜像或模型调用。
- **Pillow ImageMath（CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9，2026-12-31 复核）**：Pillow 13.0.0 的
  ImageMath 在 INT32_MIN 除以 / 对 -1 取模时会触发 SIGFPE；上游修复 PR #10641 已合并，但 PyPI 最新
  仍是 13.0.0（13.1.0 计划 2027-01-02 发布）。本仓库及已安装的非 Pillow 依赖均不引用 ImageMath，
  图片链路只用 Image.open/load、ImageOps.exif_transpose、convert、thumbnail、save，漏洞代码不在可达路径；
  Dependabot 两条 moderate 告警按“未使用该代码”关闭。待 13.1.0 发布后升级 Pillow 并重新复核，
  升级属于 SECURITY.md 认可的正常依赖维护。

## 更新触发条件

- 新增/删除对外入口、路由、匿名公开面或 Caddy 反代路径；改变登录闸门、会话、Host/Origin 校验或工具认证。
- 新增上传/解析格式、子进程、外部抓取、网络目标或改变大小/超时限制。
- 改变 AI 桥、provider/model 选择、统一模型配置或密钥管理。
- 改变存储（SQLite、blob 加密、COS 镜像）、写入目录、路径校验或备份方式。
- 改变公开分享语义、附件白名单、URL 抓取安全策略、HTML 渲染/CSP/沙箱，或改变单用户/多用户假设。
- 部署单元（绑定地址、用户、权限）或外部依赖政策变化。
