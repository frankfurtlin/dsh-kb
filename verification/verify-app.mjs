#!/usr/bin/env node
/**
 * dsh-kb 端到端验收（直连后端，不依赖 DSH 反代）。
 *
 * 脚本用系统 python3.11 在 127.0.0.1:8916 拉起 FastAPI（KB_DATA_DIR 指向临时目录，
 * 不碰生产索引库），再用 Playwright 走一遍真实用户流程：层次导航（分类/系列/日期）→
 * 全文检索与高亮 → 排序/分页 → 详情抽屉（已读/收藏）→ 打开原文 → 移动端。
 *
 * 关键约束：
 *  - 只监听 127.0.0.1:8916；脚本退出前一定杀掉自己拉起的 uvicorn。
 *  - 页面以 `http://127.0.0.1:8916/kb/` 打开，等价于 DSH iframe 里的相对路径环境。
 *  - 断言页面与报告正文中不残留 `/mine/...` 绝对路径。
 *
 * 用法：node verification/verify-app.mjs [--url http://127.0.0.1:8916/kb/] [--out shots]
 * 退出码：0 = 全部通过，1 = 有 FAIL，2 = 环境/启动失败。
 */

import { spawn } from 'node:child_process'
import { createRequire } from 'node:module'
import { cpSync, existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync } from 'node:fs'
import { homedir, tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const SERVER_DIR = resolve(HERE, '..', 'server')
const PYTHON = process.env.DSH_KB_PYTHON || '/usr/bin/python3.11'
// playwright 是本仓库的 devDependency（npm i 后装在 ./node_modules）。
// 解析顺序：DSH_KB_PLAYWRIGHT_MODULES（显式覆盖）→ 仓库自带 node_modules。
const REPO_ROOT = resolve(HERE, '..')
const MODULES_DIR = process.env.DSH_KB_PLAYWRIGHT_MODULES || join(REPO_ROOT, 'node_modules')
let require
try {
  require = createRequire(join(MODULES_DIR, 'noop.js'))
  require('playwright')
} catch (error) {
  console.error(
    '[playwright] 没找到 playwright。在仓库根目录跑一次：\n' +
    '  PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm i --registry=https://registry.npmjs.org\n' +
    '（浏览器二进制在 ~/.cache/ms-playwright，已存在就不必再下载）'
  )
  throw error
}
const { chromium } = require('playwright')


// Playwright 与浏览器 revision 可能失配（升级 devDependency 后要重装浏览器）：优先用环境变量，
// 否则在默认缺失时回退到浏览器缓存里最新的 headless shell。
function findCachedHeadlessShell() {
  const cacheRoot = process.env.PLAYWRIGHT_BROWSERS_PATH || join(homedir(), '.cache', 'ms-playwright')
  let names
  try {
    names = readdirSync(cacheRoot)
  } catch {
    return ''
  }
  const revisions = names
    .filter((name) => /^chromium_headless_shell-\d+$/.test(name))
    .sort((a, b) => Number(b.split('-').pop()) - Number(a.split('-').pop()))
  for (const name of revisions) {
    const executable = join(cacheRoot, name, 'chrome-headless-shell-linux64', 'chrome-headless-shell')
    if (existsSync(executable)) return executable
  }
  return ''
}
const FALLBACK_CHROME = findCachedHeadlessShell()

async function launchBrowser() {
  // 只用 headless shell（不装完整 chromium，省 400MB）；浏览器二进制由 npx playwright install 提供。
  const options = { headless: true, args: ['--no-sandbox'] }
  if (process.env.KB_CHROMIUM) return chromium.launch({ ...options, executablePath: process.env.KB_CHROMIUM })
  try {
    return await chromium.launch(options)
  } catch (error) {
    if (!String(error).includes('Executable doesn\'t exist')) throw error
    if (!FALLBACK_CHROME) {
      console.error('[playwright] 默认浏览器缺失，浏览器缓存里也没有可用的 headless shell；用 KB_CHROMIUM 指定可执行文件')
      throw error
    }
    console.warn('[playwright] 默认浏览器缺失，回退到缓存里的 headless shell：' + FALLBACK_CHROME)
    return chromium.launch({ ...options, executablePath: FALLBACK_CHROME })
  }
}


function arg(name, fallback) {
  const index = process.argv.indexOf(`--${name}`)
  if (index === -1) return fallback
  const value = process.argv[index + 1]
  return value && !value.startsWith('--') ? value : fallback
}

const PAGE_URL = arg('url', 'http://127.0.0.1:8916/kb/')
const OUT = resolve(arg('out', join(HERE, 'shots')))
const ORIGIN = new URL(PAGE_URL).origin
const PORT = Number(new URL(PAGE_URL).port || 80)
const results = []
let DATA_DIR = ''

function check(name, ok, detail = '') {
  results.push({ name, ok, detail })
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` — ${detail}` : ''}`)
}

async function shot(page, name, fullPage = false) {
  await page.screenshot({ path: join(OUT, name), fullPage })
}

async function waitForServer(url, timeoutMs = 60000) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(1000) })
      if (response.status < 500) return true
    } catch {}
    await new Promise((resolve) => setTimeout(resolve, 250))
  }
  return false
}

async function stopServer(child) {
  if (!child || child.exitCode !== null) return
  child.kill('SIGTERM')
  await Promise.race([
    new Promise((resolve) => child.once('exit', resolve)),
    new Promise((resolve) => setTimeout(resolve, 4000)),
  ])
  if (child.exitCode === null) child.kill('SIGKILL')
}

async function api(path, options = undefined) {
  const response = await fetch(ORIGIN + path, options)
  return { status: response.status, json: response.headers.get('content-type')?.includes('json') ? await response.json() : null }
}

async function postState(body) {
  const response = await fetch(ORIGIN + '/api/kb/state', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  return { status: response.status, json: await response.json().catch(() => null) }
}


async function seedAi(reportPath, payload) {
  const env = { ...process.env, KB_DATA_DIR: DATA_DIR }
  const code = [
    'from app.services import kb_store',
    `kb_store.set_ai(${JSON.stringify(reportPath)}, ${JSON.stringify(payload)})`,
    'print("seeded")',
  ].join('\n')
  return new Promise((resolvePromise) => {
    const child = spawn(PYTHON, ['-c', code], { cwd: SERVER_DIR, env })
    let output = ''
    child.stdout.on('data', (chunk) => { output += chunk.toString() })
    child.stderr.on('data', (chunk) => { output += chunk.toString() })
    seedLog = output
    child.on('exit', (codeValue) => resolvePromise(codeValue === 0 && output.includes('seeded')))
    child.on('error', () => resolvePromise(false))
  })
}

async function seedArticles(entries) {
  const env = { ...process.env, KB_DATA_DIR: DATA_DIR }
  const lines = ['from app.services import kb_store']
  for (const entry of entries) {
    lines.push(`kb_store.save_wiki_article(${JSON.stringify(entry.slug)}, title=${JSON.stringify(entry.title)}, kind="topic", subject=${JSON.stringify(entry.title)}, overview=${JSON.stringify(entry.overview || '')}, body_md=${JSON.stringify(entry.body || '')}, source_hash=${JSON.stringify('h-' + entry.slug)}, sources=${JSON.stringify(entry.sources || [])}, model="verify-app", takeaways=1)`)
  }
  lines.push('print("seeded")')
  return new Promise((resolvePromise) => {
    const child = spawn(PYTHON, ['-c', lines.join('\n')], { cwd: SERVER_DIR, env })
    let output = ''
    child.stdout.on('data', (chunk) => { output += chunk.toString() })
    child.stderr.on('data', (chunk) => { output += chunk.toString() })
    seedLog = output
    child.on('exit', (codeValue) => resolvePromise(codeValue === 0 && output.includes('seeded')))
    child.on('error', () => resolvePromise(false))
  })
}

async function seedQaTurn(turn) {
  const env = { ...process.env, KB_DATA_DIR: DATA_DIR }
  const lines = [
    'import json',
    'from app.services import kb_store',
    `data = json.loads(${JSON.stringify(JSON.stringify(turn))})`,
    'turn_id = kb_store.save_qa_turn(',
    '    data["session_id"], data["question"], data["answer"],',
    '    scope=data.get("scope", "all"), filters=data.get("filters", {}),',
    '    citations=data.get("citations", []), assembly=data.get("assembly", {}),',
    '    trace=data.get("trace", {}), citation_check=data.get("citation_check", {}),',
    '    model=data.get("model", ""), cached=bool(data.get("cached", False)),',
    '    cache_kind=data.get("cache_kind", ""),',
    ')',
    'print(json.dumps({"turn_id": turn_id}))',
  ]
  return new Promise((resolvePromise) => {
    const child = spawn(PYTHON, ['-c', lines.join('\n')], { cwd: SERVER_DIR, env })
    let output = ''
    child.stdout.on('data', (chunk) => { output += chunk.toString() })
    child.stderr.on('data', (chunk) => { output += chunk.toString() })
    seedLog = output
    child.on('exit', (codeValue) => {
      let turnId = null
      try {
        const last = output.trim().split('\n').pop()
        turnId = JSON.parse(last).turn_id
      } catch {}
      resolvePromise(codeValue === 0 && Number.isInteger(turnId) ? turnId : null)
    })
    child.on('error', () => resolvePromise(null))
  })
}

async function seedClassify(reportPath, payload) {
  const env = { ...process.env, KB_DATA_DIR: DATA_DIR }
  const code = [
    'from app.services import kb_store',
    `kb_store.set_classify(${JSON.stringify(reportPath)}, ${JSON.stringify(payload)}, model="verify-app")`,
    'print("seeded")',
  ].join('\n')
  return new Promise((resolvePromise) => {
    const child = spawn(PYTHON, ['-c', code], { cwd: SERVER_DIR, env })
    let output = ''
    child.stdout.on('data', (chunk) => { output += chunk.toString() })
    child.stderr.on('data', (chunk) => { output += chunk.toString() })
    seedLog = output
    child.on('exit', (codeValue) => resolvePromise(codeValue === 0 && output.includes('seeded')))
    child.on('error', () => resolvePromise(false))
  })
}

let seedLog = ''

/** 临时副本里清掉问答/召回运行态，避免生产数据让「无卡 / 首会话」断言随使用而漂移。 */
async function clearSeedQaState() {
  const env = { ...process.env, KB_DATA_DIR: DATA_DIR }
  const lines = [
    'import os, sqlite3',
    'path = os.path.join(os.environ["KB_DATA_DIR"], "kb.sqlite")',
    'if os.path.exists(path):',
    '    conn = sqlite3.connect(path)',
    '    for table in ("qa_turn", "qa_card", "recall_run", "recall_case"):',
    '        try:',
    '            conn.execute("DELETE FROM " + table)',
    '        except sqlite3.OperationalError:',
    '            pass',
    '    conn.commit()',
    '    conn.close()',
    'print("qa-state-cleared")',
  ]
  return new Promise((resolvePromise) => {
    const child = spawn(PYTHON, ['-c', lines.join('\n')], { cwd: SERVER_DIR, env })
    let output = ''
    child.stdout.on('data', (chunk) => { output += chunk.toString() })
    child.stderr.on('data', (chunk) => { output += chunk.toString() })
    child.on('exit', (codeValue) => resolvePromise(codeValue === 0 && output.includes('qa-state-cleared')))
    child.on('error', () => resolvePromise(false))
  })
}

async function main() {
  mkdirSync(OUT, { recursive: true })
  DATA_DIR = mkdtempSync(join(tmpdir(), 'dsh-kb-verify-'))
  // v1.0 起报告的唯一事实源是索引库 + 私有 blob；`server/data/reports` 只是个空的扫描根。
  // 所以临时实例要先用一份索引快照当底座，否则扫出来 0 篇（KB_VERIFY_SEED_DATA=<data 目录>）。
  // 默认用仓库自己的索引快照（server/data）当底座，开箱即可跑；
  // KB_VERIFY_SEED_DATA 显式指定别处，KB_VERIFY_SEED_DATA=0 表示不播种（空库）。
  const seedEnv = process.env.KB_VERIFY_SEED_DATA
  const defaultSeed = join(SERVER_DIR, 'data')
  const seedPath =
    seedEnv === '0' ? '' : seedEnv ? resolve(seedEnv) : existsSync(join(defaultSeed, 'kb.sqlite')) ? defaultSeed : ''
  if (seedPath) {
    const seed = seedPath
    cpSync(join(seed, 'kb.sqlite'), join(DATA_DIR, 'kb.sqlite'))
    if (existsSync(join(seed, 'blobs'))) cpSync(join(seed, 'blobs'), join(DATA_DIR, 'blobs'), { recursive: true })
    console.log(`[seed] 已拷贝索引快照：${seed}`)
    const cleared = await clearSeedQaState()
    if (!cleared) throw new Error('清空临时问答 / 召回状态失败')
    console.log('[seed] 已清空临时副本的问答 / 召回运行态')
  }
  const child = spawn(PYTHON, ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(PORT), '--log-level', 'warning'], {
    cwd: SERVER_DIR,
    env: { ...process.env, KB_DATA_DIR: DATA_DIR, KB_WIKI_ARTICLES_DIR: join(DATA_DIR, 'wiki'), KB_EMBED_ENABLED: '0', KB_AI_SECRET_FILE: join(DATA_DIR, 'no-ai-bridge-secret'), KB_GRAPH_MIN_REPORTS: '1', KB_WIKI_MIN_REPORTS: '2' },
    stdio: ['ignore', 'pipe', 'pipe'],
  })
  let serverLog = ''
  child.stdout.on('data', (chunk) => { serverLog += chunk.toString() })
  child.stderr.on('data', (chunk) => { serverLog += chunk.toString() })
  let browser = null
  try {
    const up = await waitForServer(ORIGIN + '/api/kb/tree')
    check(`后端启动 (${ORIGIN})`, up, up ? '' : serverLog.slice(-500))
    if (!up) throw new Error('后端未启动')

    const tree = (await api('/api/kb/tree')).json
    check('GET /api/kb/tree 200 且有分类/系列/日期', tree && tree.total > 0 && tree.categories.length > 0 && tree.series.length > 0,
      `total=${tree?.total} cats=${tree?.categories?.length} series=${tree?.series?.length}`)
    check('GET /api/kb 200 且 items>0', (await api('/api/kb')).json?.items?.length > 0)
    check('GET /kb/api/kb 200（反代前缀同样可用）', (await api('/kb/api/kb')).status === 200)
    check('GET /kb 无尾斜杠 → 重定向 /kb/', await (async () => {
      const response = await fetch(ORIGIN + '/kb', { redirect: 'manual' })
      return [302, 307, 308].includes(response.status) && (response.headers.get('location') || '').endsWith('/kb/')
    })())
    const reportPath = (await api('/api/kb?limit=1')).json.items[0].path
    check('GET /api/kb/report/<path> 200 且含 preview',
      (await api('/api/kb/report/' + reportPath.split('/').map(encodeURIComponent).join('/'))).json?.item?.preview?.length > 40)

    // ---------- P0/P1：健康检查 / 统一错误体 / 静态缓存与压缩 ----------
    const health = await api('/healthz')
    check('P0 GET /healthz 返回版本、统计与能力',
      health.status === 200 && health.json?.ok === true && /^\d+\.\d+\.\d+/.test(health.json?.version || '') &&
        health.json?.reports?.total > 0 && typeof health.json?.ai?.configured === 'boolean',
      JSON.stringify(health.json).slice(0, 90))
    const missing = await api('/reports/does-not-exist.html')
    check('P1 未命中报告返回统一错误体',
      missing.status === 404 && missing.json?.ok === false && typeof missing.json?.error === 'string',
      JSON.stringify(missing.json))
    const versioned = await fetch(`${ORIGIN}/static/kb.js?v=test1234`)
    check('P0 带指纹的静态资源走 immutable 长缓存',
      (versioned.headers.get('cache-control') || '').includes('immutable'),
      versioned.headers.get('cache-control') || '(none)')
    const plain = await fetch(`${ORIGIN}/static/kb.js`)
    check('P0 无指纹的静态资源不给长缓存',
      (plain.headers.get('cache-control') || '').includes('max-age=300'),
      plain.headers.get('cache-control') || '(none)')
    const gzipped = await fetch(`${ORIGIN}/api/kb?limit=20`, { headers: { 'accept-encoding': 'gzip' } })
    check('P1 JSON 响应经 gzip 压缩',
      (gzipped.headers.get('content-encoding') || '') === 'gzip',
      gzipped.headers.get('content-encoding') || '(none)')

    // ---------- P1：AI sidecar（直接种进临时索引库，验收不依赖模型/网络） ----------
    const aiSeeded = await seedAi(reportPath, {
      summary_ai: '这是一条 AI 摘要：报告复盘了今日 A 股主要指数的涨跌与资金流向，并给出次日观察点。',
      key_points: ['三大指数集体上涨', '成交额放大到 2 万亿', '资金向头部集中'],
      entities: [{ type: '指数', name: '上证指数' }, { type: '板块', name: '半导体' }],
      tags: ['A股', '复盘', '资金流向', '半导体', '风险提示'],
    })
    check('P1 索引库可写入 AI sidecar', aiSeeded, aiSeeded ? '' : seedLog.slice(-300))
    const aiStats = (await api('/api/kb/ai/stats')).json
    check('P1 GET /api/kb/ai/stats 统计正确', aiStats?.total > 0 && aiStats?.enriched >= 1,
      `enriched=${aiStats?.enriched} total=${aiStats?.total} configured=${aiStats?.configured}`)
    const aiReport = (await api('/api/kb/report/' + reportPath.split('/').map(encodeURIComponent).join('/'))).json?.item
    check('P1 报告详情返回摘要/要点/标签/实体',
      (aiReport?.summary_ai || '').startsWith('这是一条 AI 摘要') &&
      (aiReport?.key_points || []).length === 3 && (aiReport?.tags || []).length === 5 &&
      (aiReport?.entities || []).length === 2, `tags=${(aiReport?.tags || []).length}`)
    check('P1 列表接口返回 AI 字段', ((await api('/api/kb?limit=1')).json?.items?.[0]?.tags || []).length === 5)

    // ---------- v0.3：标签关系 / 时间戳 ----------
    const tagList = (await api('/api/kb/tags')).json?.tags || []
    check('v0.3 GET /api/kb/tags 返回标签关系',
      tagList.some((row) => row.name === 'A股' && row.reports >= 1), `tags=${tagList.length}`)
    const tagFiltered = (await api('/api/kb?tag=' + encodeURIComponent('A股'))).json
    check('v0.3 按标签筛选列表',
      tagFiltered?.total >= 1 && (tagFiltered.items || []).every((item) => (item.tags || []).includes('A股')),
      `total=${tagFiltered?.total}`)
    const treeTag = (await api('/api/kb/tree?tag=' + encodeURIComponent('A股'))).json
    check('v0.3 树的 total 随标签收敛', treeTag?.total === tagFiltered?.total,
      `tree=${treeTag?.total} list=${tagFiltered?.total}`)
    const metaItem = (await api('/api/kb/report/' + reportPath.split('/').map(encodeURIComponent).join('/'))).json?.item
    check('v0.3 报告带入库/索引时间与模型字段',
      !!metaItem?.created_at && !!metaItem?.updated_at && 'ai_model' in metaItem)

    // ---------- R1：AI 分类（直接种进索引库，验收不依赖模型） ----------
    const classifyStats0 = (await api('/api/kb/classify/stats')).json
    check('R1 GET /api/kb/classify/stats 返回进度',
      typeof classifyStats0?.total === 'number' && typeof classifyStats0?.pending === 'number' && classifyStats0?.version >= 1,
      `pending=${classifyStats0?.pending} version=${classifyStats0?.version}`)
    // 只有「本来没分类」的报告，种入后 classified+1 / pending-1 才成立；
    // 拿列表第一条会随种子数据漂移（2026-12-05 就因此在 already-classified 的报告上假红）。
    const classifyCandidates = (await api('/api/kb?limit=60')).json.items || []
    const unclassified = classifyCandidates.find((item) => !item.category_ai && !item.classify_version)
    check('R1 能挑出一篇未分类的报告做进度断言', !!unclassified,
      `items=${classifyCandidates.length} 都已分类，换一批种子数据再跑`)
    const targetPath = unclassified?.path || reportPath
    const classifySeeded = await seedClassify(targetPath, { category: '市场全景', series: 'A股市场全景（验收）', reason: '验收种入' })
    check('R1 索引库可写入 AI 分类', classifySeeded, classifySeeded ? '' : seedLog.slice(-300))
    const classifyStats1 = (await api('/api/kb/classify/stats')).json
    check('R1 分类进度随写入推进',
      classifyStats1?.classified === (classifyStats0?.classified || 0) + 1 &&
      classifyStats1?.pending === classifyStats0?.pending - 1,
      `classified=${classifyStats1?.classified} pending=${classifyStats1?.pending}`)
    const classifiedItem = (await api('/api/kb/report/' + targetPath.split('/').map(encodeURIComponent).join('/'))).json?.item
    check('R1 报告返回分类来源字段',
      classifiedItem?.category_ai === '市场全景' && classifiedItem?.category_rule === '市场全景' &&
      classifiedItem?.series_ai === 'A股市场全景（验收）' && classifiedItem?.classify_version >= 1,
      `ai=${classifiedItem?.category_ai} rule=${classifiedItem?.category_rule}`)
    const classifyEvents = (await api('/api/kb/events?path=' + encodeURIComponent(targetPath))).json?.events || []
    check('R1 分类写入留下 classify 事件',
      classifyEvents.some((event) => event.kind === 'classify' && event.payload?.source === 'ai'),
      classifyEvents.slice(0, 2).map((event) => event.kind).join(','))

    // ---------- P2/P3/P5：向量/问答/周报接口（临时后端无模型，验证降级路径） ----------
    const embedStats = await api('/api/kb/embed/stats')
    check('P2 GET /api/kb/embed/stats 返回模型与统计',
      embedStats.status === 200 && typeof embedStats.json?.available === 'boolean' && embedStats.json?.stats?.total > 0,
      `available=${embedStats.json?.available} total=${embedStats.json?.stats?.total}`)
    const hybrid = await api('/api/kb/search?q=' + encodeURIComponent('铝业') + '&mode=hybrid&limit=5')
    check('P2 混合检索可用（模型缺席时自动降级）',
      hybrid.status === 200 && hybrid.json?.total > 0 && ['hybrid', 'lexical'].includes(hybrid.json?.mode),
      `mode=${hybrid.json?.mode} total=${hybrid.json?.total}`)
    const ask = await api('/api/kb/ask', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ question: '测试' }) })
    const askStream = await api('/api/kb/ask/stream', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ question: '测试' }) })
    check('AI 未配置时流式问答返回 503', askStream.status === 503, `status=${askStream.status}`)
    check('P3 问答在未配置模型时返回结构化错误',
      ask.status === 503 || ask.json?.ok === false, `status=${ask.status}`)
    const digest = await api('/api/kb/digest?days=90')
    check('P5 GET /api/kb/digest 返回窗口/主题/统计',
      digest.status === 200 && digest.json?.ok === true && digest.json?.total > 0 &&
      Array.isArray(digest.json?.themes) && Array.isArray(digest.json?.categories),
      `total=${digest.json?.total} themes=${digest.json?.themes?.length}`)

    // ---------- P6：公开分享（匿名只读外链） ----------
    const publicList = await api('/api/kb/public')
    check('P6 GET /api/kb/public 返回基址与集合',
      publicList.status === 200 && typeof publicList.json?.base === 'string' && Array.isArray(publicList.json?.paths),
      publicList.json?.base)
    const pubPair = (await api('/api/kb?limit=2')).json.items
    const pubPath = pubPair[0].path
    const privPath = pubPair[1].path
    const setPub = await api('/api/kb/public', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path: pubPath, public: true }) })
    check('P6 设置公开成功并返回外链',
      setPub.status === 200 && setPub.json?.ok === true && setPub.json?.public === true && String(setPub.json?.url).includes('/kb-public/reports/'),
      setPub.json?.url)
    const pubResp = await fetch(ORIGIN + '/kb-public/reports/' + pubPath.split('/').map(encodeURIComponent).join('/'))
    const pubText = await pubResp.text()
    check('P6 公开报告可匿名访问且内链改写',
      pubResp.status === 200 && /<html/i.test(pubText) &&
      (!pubText.includes('href="reports/') || pubText.includes('/kb-public/reports/')), `${pubResp.status}`)
    const pubIndexResp = await fetch(ORIGIN + '/kb-public/')
    const pubIndexText = await pubIndexResp.text()
    check('P6 公开目录页列出该报告',
      pubIndexResp.status === 200 && pubIndexText.includes(pubPair[0].title.slice(0, 12)), `${pubIndexResp.status}`)
    check('P2-1 公开页有标题栏与分类筛选',
      pubIndexText.includes('class="brand"') && pubIndexText.includes('class="chip'),
      `brand=${pubIndexText.includes('class="brand"')} chips=${pubIndexText.includes('class="chip')}`)
    check('P2-1 公开页卡片显示阅读时长', /约 \d+ 分钟/.test(pubIndexText))
    const pubFilterResp = await fetch(ORIGIN + '/kb-public/?cat=' + encodeURIComponent(pubPair[0].category || ''))
    check('P2-1 公开页分类筛选可用', pubFilterResp.status === 200, `${pubFilterResp.status}`)
    const privResp = await fetch(ORIGIN + '/kb-public/reports/' + privPath.split('/').map(encodeURIComponent).join('/'))
    check('P6 未公开报告匿名访问 404', privResp.status === 404, `${privResp.status}`)
    const sharedAsset = await fetch(ORIGIN + '/kb-public/reports/assets/shell.css')
    check('P6 共享资源可匿名访问', sharedAsset.status === 200, `${sharedAsset.status}`)
    const apiLeak = await fetch(ORIGIN + '/kb-public/api/kb/tree')
    check('P6 公开前缀不暴露 /api/*', apiLeak.status === 404, `${apiLeak.status}`)
    const traversal = await fetch(ORIGIN + '/kb-public/reports/%2e%2e%2f%2e%2e%2fetc%2fpasswd')
    check('P6 公开路径拒绝目录穿越', traversal.status === 404, `${traversal.status}`)
    const unsetPub = await api('/api/kb/public', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path: pubPath, public: false }) })
    check('P6 取消公开成功', unsetPub.status === 200 && unsetPub.json?.public === false)

    browser = await launchBrowser()
    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      permissions: ['clipboard-read', 'clipboard-write'],
    })
    const page = await context.newPage()
    const consoleErrors = []
    page.on('console', (message) => { if (message.type() === 'error') consoleErrors.push(message.text()) })
    page.on('pageerror', (error) => consoleErrors.push('pageerror: ' + error.message))
    page.on('dialog', (dialog) => dialog.accept('验收筛选'))
    await page.goto(PAGE_URL, { waitUntil: 'networkidle' })
    await page.waitForSelector('.kb-item', { timeout: 15000 })

    check('页面标题包含「知识库」', (await page.title()).includes('知识库'), await page.title())
    const pageHtml = await page.content()
    check('页面 HTML 无 /mine/ 绝对路径残留', !pageHtml.includes('/mine/'))
    check('P0 模板给静态资源加 ?v= 指纹', /static\/kb\.js\?v=[0-9a-f]{6,}/.test(pageHtml))
    check('P0 侧栏显示插件版本号', /^v\d+\.\d+\.\d+$/.test((await page.locator('#kb-side-version').innerText()).trim()),
      (await page.locator('#kb-side-version').innerText()).trim())

    // ---------- 层次导航 ----------
    const navCounts = await page.evaluate(() => ({
      all: document.getElementById('count-all')?.textContent?.trim(),
      unread: document.getElementById('count-unread')?.textContent?.trim(),
      starred: document.getElementById('count-starred')?.textContent?.trim(),
    }))
    check('左导航视图计数与 tree 一致',
      navCounts.all === String(tree.total) && navCounts.unread === String(tree.unread) && navCounts.starred === String(tree.starred),
      JSON.stringify(navCounts))
    const catButtons = await page.locator('#kb-cats .kb-cat').count()
    check('分类列表数量 = 分类数（最多 8 行）+ 全部',
      catButtons === Math.min(tree.categories.length, 8) + 1,
      `${catButtons} vs ${tree.categories.length} 个分类`)
    await shot(page, '01-home.png', true)

    const catName = tree.categories.find((cat) => cat.count > 1 && cat.count < tree.total)?.name || tree.categories[0].name
    await page.click(`#kb-cats .kb-cat[data-cat="${catName}"]`)
    await page.waitForTimeout(400)
    const catApi = (await api('/api/kb?category=' + encodeURIComponent(catName))).json
    const catCards = await page.locator('.kb-item').count()
    check(`分类筛选「${catName}」`, catCards === Math.min(catApi.total, 20),
      `ui=${catCards} api=${catApi.total}`)
    const seriesButton = page.locator('#kb-series-list .kb-series[data-series]:not([data-series=""])').first()
    if (await seriesButton.count()) {
      const seriesName = await seriesButton.getAttribute('data-series')
      await seriesButton.click()
      await page.waitForTimeout(400)
      const seriesApi = (await api(`/api/kb?category=${encodeURIComponent(catName)}&series=${encodeURIComponent(seriesName)}`)).json
      const seriesCards = await page.locator('.kb-item').count()
      check(`系列筛选「${seriesName}」`, seriesCards === Math.min(seriesApi.total, 20), `ui=${seriesCards} api=${seriesApi.total}`)
    } else {
      check('系列筛选', false, '该分类没有系列')
    }
    await shot(page, '02-nested.png', true)
    await page.click('#kb-cats .kb-cat[data-cat=""]')
    await page.waitForTimeout(300)

    const bucket = tree.timeline.find((row) => row.key !== 'all' && row.key !== 'today' && row.count > 0)
    await page.click(`.kb-tl[data-tl="${bucket.key}"]`)
    await page.waitForTimeout(500)
    check(`时间桶筛选「${bucket.label}」`,
      (await page.locator('.kb-item').count()) === Math.min(bucket.count, 20), `bucket=${bucket.count}`)
    await page.click('.kb-tl[data-tl="all"]')
    await page.waitForTimeout(400)

    // 自定义日期区间：填两个日期 → 应用，卡片数应与 API 区间查询一致
    const sortedDates = tree.dates.map((row) => row.date).filter(Boolean).sort()
    const rangeFrom = sortedDates[0]
    const rangeTo = sortedDates[sortedDates.length - 1]
    await page.click('.kb-range-wrap summary')
    await page.waitForTimeout(200)
    await page.fill('#kb-from', rangeFrom)
    await page.fill('#kb-to', rangeTo)
    await page.click('.kb-range-go')
    await page.waitForTimeout(500)
    const rangeApi = (await api(`/api/kb?date_from=${rangeFrom}&date_to=${rangeTo}`)).json
    check(`P0 自定义日期区间 ${rangeFrom} → ${rangeTo}`,
      (await page.locator('.kb-item').count()) === Math.min(rangeApi.total, 20), `api=${rangeApi.total}`)
    check('P0 区间筛选出现可清除的筛选条',
      (await page.locator('#kb-filterbar').innerText()).includes('日期：'))
    const badFrom = sortedDates[sortedDates.length - 1]
    const badTo = sortedDates[0]
    await page.fill('#kb-from', badFrom)
    await page.fill('#kb-to', badTo)
    await page.click('.kb-range-go')
    await page.waitForTimeout(300)
    check('P0 起止日期倒置时拒绝筛选并提示', (await page.locator('.bl-toast').innerText()).includes('起始日期'))
    await page.click('#kb-filterbar .kb-chip:has-text("日期：")')
    await page.waitForTimeout(400)
    check('P0 清除区间后恢复全量', (await page.locator('.kb-item').count()) === Math.min(tree.total, 20))

    // ---------- v0.3：标签导航 ----------
    await page.click('#kb-tags-fold summary')
    await page.waitForTimeout(200)
    const tagButtons = page.locator('#kb-tags button.kb-tag-chip')
    check('v0.3 左导航渲染标签栏', (await tagButtons.count()) >= 3, `chips=${await tagButtons.count()}`)
    const firstTagBtn = page.locator('#kb-tags button.kb-tag-chip', { hasText: 'A股' }).first()
    const tagName = (await firstTagBtn.getAttribute('data-tag')) || 'A股'
    await firstTagBtn.click()
    await page.waitForTimeout(500)
    const tagApiTotal = ((await api('/api/kb?tag=' + encodeURIComponent(tagName))).json || {}).total
    const tagBarText = await page.locator('#kb-filterbar').innerText()
    check('v0.3 点标签后出现筛选 chip', tagBarText.includes('标签：') && tagBarText.includes(tagName), tagBarText.replace(/\s+/g, ' ').slice(0, 60))
    check('v0.3 标签筛选列表数量与 API 一致',
      (await page.locator('#kb-result').innerText()).includes('/ ' + tagApiTotal), `api=${tagApiTotal}`)
    await firstTagBtn.click()
    await page.waitForTimeout(400)

    // ---------- v0.19：来源（渠道轴）与主题分类分开 ----------
    const channelList = ((await api('/api/kb/tree')).json || {}).channels || []
    const legacyCats = ((await api('/api/kb/tree')).json || {}).categories
      .map((row) => row.name)
      .filter((name) => ['博客', '剪藏', '周度推送', '资讯日报'].includes(name))
    check('分类轴不再混入来源值', legacyCats.length === 0, legacyCats.join(' / ') || '干净')
    if (channelList.length) {
      await page.click('#kb-channels-fold summary')
      await page.waitForTimeout(250)
      const chipCount = await page.locator('.kb-channel-chip').count()
      check('来源 chips 与接口一致', chipCount === channelList.length, `ui=${chipCount} api=${channelList.length}`)
      const firstChannel = channelList[0]
      await page.locator('.kb-channel-chip', { hasText: firstChannel.name }).first().click()
      await page.waitForTimeout(700)
      const channelResult = await page.locator('#kb-result').innerText()
      check(`按来源筛选「${firstChannel.name}」`,
        channelResult.includes('/ ' + firstChannel.count), `result=${channelResult.replace(/\s+/g, ' ')}`)
      check('来源筛选出现在筛选条',
        (await page.locator('#kb-filterbar').innerText()).includes('来源：'))
      await page.locator('#kb-filterbar .kb-chip', { hasText: '来源：' }).click()
      await page.waitForTimeout(600)
      check('清除来源筛选后恢复全量',
        (await page.locator('#kb-result').innerText()).includes('/ ' + tree.total))
      await shot(page, '19-channels.png')
    } else {
      check('来源轴（该库无渠道数据，跳过 UI 断言）', true)
    }

    // ---------- 检索 ----------
    await page.fill('#kb-search', '铝业')
    await page.waitForTimeout(700)
    const searchApi = (await api('/api/kb?q=' + encodeURIComponent('铝业'))).json
    check('标题搜索「铝业」结果一致且高亮', (await page.locator('.kb-item').count()) === Math.min(searchApi.total, 20) &&
      (await page.locator('.kb-item mark').count()) > 0, `api=${searchApi.total}`)
    // P1-3：搜索态分类计数不再随搜索收敛——「全部分类」显示全库数，具体分类显示「—」，
    // 避免把「839 条结果」误读成分类规模。
    const filteredAll = (await page.locator('#kb-cats .kb-cat[data-cat=""] .kb-cat-n').innerText()).trim()
    const firstCatCount = (await page.locator('#kb-cats .kb-cat').nth(1).locator('.kb-cat-n').innerText()).trim()
    check('P1-3 搜索态「全部分类」显示全库数', filteredAll === String(tree.total), `ui=${filteredAll} tree=${tree.total}`)
    check('P1-3 搜索态具体分类计数降级为「—」', firstCatCount === '—', `first=${firstCatCount}`)
    await shot(page, '03-search.png', true)

    const bodyQuery = '资产负债率'
    await page.fill('#kb-search', bodyQuery)
    await page.waitForTimeout(700)
    const bodyApi = (await api('/api/kb?q=' + encodeURIComponent(bodyQuery))).json
    const bodyHit = await page.locator('.kb-item mark').count()
    check(`正文检索「${bodyQuery}」有命中且高亮`, bodyApi.total > 0 && bodyHit > 0, `api=${bodyApi.total} marks=${bodyHit}`)
    await page.click('#kb-search-clear')
    await page.waitForTimeout(500)
    await page.click('#kb-more-btn')
    check('P0-1 三种检索模式并存', (await page.locator('#kb-menu-more [data-mode]').count()) === 3)
    await page.keyboard.press('Escape')
    await page.fill('#kb-search', 'zzz-no-such-keyword')
    await page.waitForTimeout(900)
    check('P0-1 垃圾词不再返回全库', (await page.locator('#kb-result').innerText()).includes('没有结果'),
      await page.locator('#kb-result').innerText())
        await page.fill('#kb-search', '铝业')
    await page.waitForTimeout(900)
    const countSem = await page.evaluate(() => ({
      label: document.querySelector('.kb-navitem[data-view="all"] .kb-navlabel').textContent,
      cats: document.querySelector('.kb-cat[data-cat=""] .kb-cat-n').textContent,
      result: document.getElementById('kb-result').textContent.trim(),
    }))
    check('P1-3 搜索态把「全部」改名为「搜索结果」', countSem.label === '搜索结果', countSem.label)
    check('P1-3 搜索态分类计数显示全库数', countSem.cats === String(tree.total), `cats=${countSem.cats} tree=${tree.total}`)
    check('P1-3 分页文案标注命中口径', /篇含关键词|篇匹配|篇语义相关/.test(countSem.result), countSem.result)
await page.fill('#kb-search', '')
    await page.waitForTimeout(700)
    check('清空搜索后恢复全量', (await page.locator('.kb-item').count()) === Math.min(tree.total, 20))

    // ---------- 排序 / 分页 ----------
    const titleApi = (await api('/api/kb?sort=title&limit=1')).json
    await page.click('#kb-more-btn')
    await page.click('#kb-sort-title')
    await page.keyboard.press('Escape')
    await page.waitForTimeout(500)
    const firstTitle = (await page.locator('.kb-item-open').first().innerText()).trim()
    check('按标题排序', firstTitle === titleApi.items[0].title, firstTitle.slice(0, 24))
    await page.click('#kb-more-btn')
    await page.click('#kb-sort-date-desc')
    await page.keyboard.press('Escape')
    await page.waitForTimeout(400)

    check('分页器可见', await page.locator('#kb-pager').isVisible())
    const firstPathBefore = await page.locator('.kb-item').first().getAttribute('data-path')
    await page.click('#kb-next')
    await page.waitForTimeout(500)
    const firstPathAfter = await page.locator('.kb-item').first().getAttribute('data-path')
    check('下一页翻页生效', firstPathBefore !== firstPathAfter && (await page.locator('#kb-prev').isEnabled()))
    check('分页信息显示页码范围', /\/ \d+$/.test(await page.locator('#kb-result').innerText()))
    await page.click('#kb-prev')
    await page.waitForTimeout(500)

    // ---------- 详情抽屉 / 已读收藏 ----------
    // 用一份真实索引快照跑时，列表里可能混着「投喂」进来的 doc/*.html。
    // 公开分享只对报告开放（doc 给的是下载原件），所以这里显式挑一张报告卡。
    // 报告卡的「原文」链接以 reports/ 开头；投喂进来的 doc 卡是 doc/<uid>，没有公开分享。
    const reportIndex = await page.evaluate(() => {
      const cards = [...document.querySelectorAll('.kb-item')]
      const index = cards.findIndex((el) => /\.html?$/i.test(el.getAttribute('data-path') || ''))
      return index < 0 ? 0 : index
    })
    const cardHref = await page.locator('.kb-item .kb-item-raw').nth(reportIndex).getAttribute('href')
    const cardTitle = (await page.locator('.kb-item-open').nth(reportIndex).innerText()).trim()
    const cardPath = await page.locator('.kb-item').nth(reportIndex).getAttribute('data-path')
    await postState({ path: cardPath, read: false })
    await page.reload({ waitUntil: 'networkidle' })
    await page.waitForSelector('.kb-item')
    const unreadBefore = (await api('/api/kb/tree')).json.unread
    check('准备一篇未读报告用于已读回归', unreadBefore >= 1, `unread=${unreadBefore}`)
    await page.click(`.kb-item-open >> nth=${reportIndex}`)
    await page.waitForSelector('#kb-drawer:not(.bl-hidden)')
    await page.waitForTimeout(600)
    const drawerTitle = (await page.locator('#kb-drawer-title').innerText()).trim()
    const drawerMeta = await page.locator('#kb-drawer-meta').innerText()
    check('抽屉打开并显示标题', drawerTitle === cardTitle,
      `drawer=${drawerTitle.slice(0, 24)} card=${cardTitle.slice(0, 24)}`)
    const kickerTitle = await page.locator('#kb-drawer-kicker .kb-badge').getAttribute('title')
    check('抽屉分类徽章标注来源（AI/规则）', /AI 分类|规则分类/.test(kickerTitle || ''), `title=${kickerTitle}`)
    const drawerText = await page.locator('#kb-drawer-body').innerText()
    check('抽屉展示正文摘要（preview）', drawerText.length > 60, `len=${drawerText.length}`)
    const drawerHref = await page.locator('#kb-drawer-actions a.kb-btn-primary').getAttribute('href')
    check('抽屉「打开原文」链接指向相对路径', drawerHref === cardHref, `${drawerHref} vs ${cardHref}`)
    const unreadAfter = (await api('/api/kb/tree')).json.unread
    check('打开抽屉自动标记已读', unreadAfter === unreadBefore - 1, `${unreadBefore} → ${unreadAfter}`)
    check('P2-5 自动已读给出撤销入口', (await page.locator('.kb-undo').count()) > 0)
    await shot(page, '04-drawer.png', true)

    await page.click('#kb-drawer-star')
    await page.waitForTimeout(600)
    const starredCount = (await api('/api/kb/tree')).json.starred
    check('抽屉收藏写入后端', starredCount === 1, `starred=${starredCount}`)
    await page.click('#kb-drawer-close')
    await page.waitForTimeout(300)

    // ---------- P1-1：抽屉焦点陷阱与焦点归还 ----------
    const opener = page.locator('.kb-item-open').first()
    await opener.focus()
    await opener.click()
    await page.waitForSelector('#kb-drawer:not(.bl-hidden)', { timeout: 5000 })
    await page.waitForTimeout(300)
    let trapped = 0
    for (let i = 0; i < 25; i++) {
      await page.keyboard.press('Tab')
      const inside = await page.evaluate(() => document.getElementById('kb-drawer').contains(document.activeElement))
      if (inside) trapped += 1
    }
    check('P1-1 抽屉焦点陷阱（25 次 Tab 不逃逸）', trapped === 25, `inside=${trapped}`)
    await page.keyboard.press('Escape')
    await page.waitForTimeout(300)
    const focusBack = await page.evaluate(() => ({
      hidden: document.getElementById('kb-drawer').classList.contains('bl-hidden'),
      cls: document.activeElement ? document.activeElement.className : '',
    }))
    check('P1-1 Esc 关闭后焦点回到卡片', focusBack.hidden && String(focusBack.cls).includes('kb-item-open'), JSON.stringify(focusBack))

    // ---------- P1：AI 在界面上的呈现 ----------
    await page.locator('#count-all').click()
    await page.waitForTimeout(300)
    check('P1 卡片显示 AI 标记与标签', (await page.locator('.kb-ai-mark').count()) >= 1 && (await page.locator('.kb-item-tags .kb-tag').count()) >= 3,
      `marks=${await page.locator('.kb-ai-mark').count()} tags=${await page.locator('.kb-item-tags .kb-tag').count()}`)
    await page.locator('.kb-item-open').first().click()
    await page.waitForSelector('#kb-drawer:not(.bl-hidden)', { timeout: 5000 })
    check('P1 抽屉展示 AI 摘要块', await page.locator('.kb-ai-block').isVisible())
    check('P1 抽屉展示要点列表', (await page.locator('.kb-points li').count()) >= 3)
    check('P1 抽屉展示标签与实体', (await page.locator('.kb-drawer-tags .kb-tag').count()) >= 3 && (await page.locator('.kb-entity').count()) >= 2)
    await page.locator('#kb-drawer-close').click()
    await page.waitForTimeout(200)

    // ---------- P6：公开分享 UI ----------
    const publicCount = (await api('/api/kb/tree')).json.public
    check('P6 左导航出现公开计数', (await page.locator('#count-public').innerText()).trim() === String(publicCount), `${publicCount}`)
    await page.locator('.kb-item-open').nth(reportIndex).click()
    await page.waitForSelector('#kb-drawer:not(.bl-hidden)', { timeout: 5000 })
    check('P6 抽屉有公开按钮', (await page.locator('#kb-drawer-public').count()) === 1)
    await page.locator('#kb-drawer-public').click()
    await page.waitForTimeout(900)
    const afterPub = (await api('/api/kb/public')).json
    check('P6 抽屉切换公开写入后端', (afterPub?.paths || []).length >= 1, JSON.stringify(afterPub?.paths))
    await page.click('#kb-drawer-btn')
    await page.waitForTimeout(200)
    check('P6 公开后⋯菜单里出现复制链接', (await page.locator('#kb-menu-drawer #kb-drawer-copy').count()) === 1)
    await page.keyboard.press('Escape')
    await page.waitForTimeout(150)
    const publicPathsAfter = ((await api('/api/kb/public')).json?.paths || []).length
    check('P6 卡片出现公开徽标', (await page.locator('.kb-pub-mark').count()) >= 1)
    await shot(page, '09-public.png', true)
    await page.locator('#kb-drawer-public').click()
    await page.waitForTimeout(900)
    check('P6 取消公开后该篇移出集合',
      ((await api('/api/kb/public')).json?.paths || []).length === publicPathsAfter - 1)
    await page.locator('#kb-drawer-close').click()
    await page.waitForTimeout(300)

    await page.click('.kb-navitem[data-view="starred"]')
    await page.waitForTimeout(500)
    check('收藏视图出现已收藏报告', (await page.locator('.kb-item').count()) >= 1 && await page.locator('.kb-item .kb-star.is-on').count() >= 1)
    await page.click('.kb-navitem[data-view="unread"]')
    await page.waitForTimeout(500)
    const unreadUi = (await api('/api/kb?view=unread')).json.total
    check('未读视图计数一致', (await page.locator('.kb-item').count()) === Math.min(unreadUi, 20), `api=${unreadUi}`)
    await page.click('.kb-navitem[data-view="all"]')
    await page.waitForTimeout(400)

    // ---------- 打开原文 ----------
    await page.click('.kb-item-open >> nth=0')
    await page.waitForSelector('#kb-drawer:not(.bl-hidden)')
    const [reportPage] = await Promise.all([
      context.waitForEvent('page'),
      page.click('#kb-drawer-actions a.kb-btn-primary'),
    ])
    await reportPage.waitForURL(/\/(reports|doc)\//, { timeout: 20000 }).catch(() => {})
    await reportPage.waitForLoadState('load').catch(() => {})
    const reportUrl = reportPage.url()
    check('打开原文：面板内相对路径能打开报告',
      reportUrl.includes(`/kb/reports/${cardPath}`) || /\/kb\/doc\/[0-9a-f]+$/.test(reportUrl), reportUrl)
    check('报告正文无 /mine/ 路径且标题非空',
      !(await reportPage.content()).includes('/mine/') && (await reportPage.title()).trim().length > 0)
    await reportPage.screenshot({ path: join(OUT, '05-report.png'), fullPage: true })
    await reportPage.close()

    // ---------- P5：周报面板 ----------
    await page.keyboard.press('Escape')
    await page.waitForTimeout(200)
    await page.click('#kb-digest-entry')
    await page.waitForSelector('#kb-digest:not(.bl-hidden)')
    await page.waitForSelector('#kb-digest-body .kb-digest-meta', { timeout: 15000 })
    const digestText = await page.locator('#kb-digest-body').innerText()
    check('P5 周报面板展示概览与分类统计',
      digestText.includes('篇报告') && digestText.includes('分类'),
      digestText.slice(0, 60).replace(/\s+/g, ' '))
    check('P2-4 周报显示生成时间或新增提示', /生成于|今天已生成/.test(digestText), digestText.slice(0, 120).replace(/\s+/g, ' '))
    check('P5 周报主题卡片或统计视图存在',
      (await page.locator('.kb-theme').count()) > 0 || (await page.locator('.kb-digest-chip').count()) > 0)
    await shot(page, '08-digest.png', true)
    await page.click('#kb-digest .kb-ask-foot .kb-btn-primary')
    await page.waitForTimeout(200)
    check('P5 关闭周报回到列表', await page.locator('#kb-digest').evaluate((node) => node.classList.contains('bl-hidden')))

    // ---------- v0.24：三栏骨架（问 AI 常驻右栏）+ 模态层 ----------
    check('问 AI 常驻右栏', await page.locator('#kb-rail').isVisible() && await page.locator('#kb-ask').isVisible())
    await page.click('#kb-review-entry')
    await page.waitForSelector('#kb-review:not(.bl-hidden)')
    const modalLayerOpen = await page.locator('#kb-modals .kb-modal-stack #kb-review').count()
    check('回顾在模态层里打开', modalLayerOpen === 1 && await page.locator('#kb-modals').isVisible())
    await shot(page, '19-review-modal.png', true)
    await page.keyboard.press('Escape')
    await page.waitForTimeout(250)
    check('Esc 关闭模态层', await page.locator('#kb-review').evaluate((node) => node.classList.contains('bl-hidden')))

    // ---------- v0.18：回顾（往年今天 / 还没读 / 随便翻翻） ----------
    await page.keyboard.press('Escape')
    await page.waitForTimeout(150)
    const reviewApi = (await api('/api/kb/review?limit=3')).json
    await page.click('#kb-review-entry')
    await page.waitForSelector('#kb-review:not(.bl-hidden)')
    await page.waitForTimeout(600)
    const reviewRows = await page.locator('.kb-review-row').count()
    const reviewExpected = (reviewApi.groups || []).reduce((sum, group) => sum + group.items.length, 0)
    check('回顾面板渲染三组条目', reviewRows === reviewExpected && reviewRows > 0,
      `ui=${reviewRows} api=${reviewExpected}`)
    const reviewMeta = await page.locator('.kb-review-row').first().innerText()
    check('回顾条目带原因与日期', /年前的|还没读|随便翻翻|\d{4}\.\d{2}\.\d{2}/.test(reviewMeta),
      reviewMeta.replace(/\s+/g, ' ').slice(0, 60))
    await shot(page, '17-review.png', true)
    await page.locator('.kb-review-row').first().click()
    await page.waitForSelector('#kb-drawer:not(.bl-hidden)')
    await page.waitForTimeout(400)
    check('回顾条目能打开详情抽屉', (await page.locator('#kb-drawer-title').innerText()).trim().length > 0)
    await page.keyboard.press('Escape')
    await page.waitForTimeout(200)
    await page.click('#kb-review-reshuffle')
    await page.waitForTimeout(700)
    check('换一批后仍有条目', (await page.locator('.kb-review-row').count()) > 0)
    await page.locator('#kb-review .kb-ask-foot .kb-btn-primary').click()
    await page.waitForTimeout(200)

    // ---------- v0.18：命令面板（⌘K） ----------
    await page.keyboard.press('Control+k')
    await page.waitForSelector('#kb-palette:not(.bl-hidden)')
    const paletteGroups = await page.locator('.kb-palette-group').allInnerTexts()
    check('⌘K 打开命令面板并按组展示',
      paletteGroups.includes('动作') && paletteGroups.includes('视图') && paletteGroups.includes('分类'),
      paletteGroups.join(' / '))
    await shot(page, '18-palette.png')
    await page.fill('#kb-palette-input', '铝业')
    await page.waitForTimeout(800)
    const paletteHits = await page.locator('.kb-palette-item').count()
    check('命令面板输入即搜报告', paletteHits >= 2, `items=${paletteHits}`)
    await page.keyboard.press('Escape')
    await page.waitForTimeout(200)
    check('Esc 关闭命令面板', await page.locator('#kb-palette').evaluate((node) => node.classList.contains('bl-hidden')))
    await page.keyboard.press('Control+k')
    await page.waitForSelector('#kb-palette:not(.bl-hidden)')
    await page.keyboard.type('星标')
    await page.waitForTimeout(300)
    await page.keyboard.press('Enter')
    await page.waitForTimeout(600)
    check('命令面板执行跳转（只看星标）',
      (await page.locator('.kb-navitem[data-view="starred"]').getAttribute('aria-pressed')) === 'true')
    await page.click('.kb-navitem[data-view="all"]')
    await page.waitForTimeout(400)

    // ---------- 批量操作（P7） ----------
    await page.click('.kb-navitem[data-view="all"]')
    await page.waitForTimeout(400)
    const batchBefore = (await api('/api/kb/tree')).json
    await page.click('#kb-more-btn')
    await page.waitForTimeout(120)
    await page.click('#kb-select-toggle')
    await page.waitForSelector('.kb-check')
    check('P7 批量模式出现勾选框', (await page.locator('.kb-check').count()) > 0)
    await page.locator('.kb-check').nth(0).check()
    await page.locator('.kb-check').nth(1).check()
    check('P7 批量条显示已选数量', (await page.locator('#kb-batch-count').innerText()).trim() === '已选 2 篇',
      await page.locator('#kb-batch-count').innerText())
    const selPaths = await page.$$eval('.kb-check:checked', (els) => els.map((el) => el.dataset.path))
    await page.click('[data-batch="star"]')
    await page.waitForTimeout(1200)
    const starredItems = (await api('/api/kb?view=starred&limit=500')).json.items.map((item) => item.path)
    const batchAfter = (await api('/api/kb/tree')).json
    check('P7 批量收藏写入后端', selPaths.every((path) => starredItems.includes(path)) &&
      batchAfter.starred >= batchBefore.starred + 1,
      `${batchBefore.starred} → ${batchAfter.starred}，选中 ${selPaths.length} 篇`)
    check('P7 批量操作后清空勾选', (await page.locator('.kb-check:checked').count()) === 0)
    check('P2-5 批量收藏给出撤销入口', (await page.locator('.kb-undo').count()) > 0)
    await page.locator('.kb-undo-btn').first().click()
    await page.waitForTimeout(1200)
    const undoTree = (await api('/api/kb/tree')).json
    check('P2-5 撤销恢复收藏状态', undoTree.starred === batchBefore.starred, `${batchAfter.starred} → ${undoTree.starred}`)
    await page.click('#kb-more-btn')
    await page.waitForTimeout(120)
    await page.click('#kb-select-toggle')
    await page.waitForTimeout(300)
    check('P2-7 侧栏显示索引时间', /索引于/.test(await page.locator('#kb-side-hint').innerText()),
      await page.locator('#kb-side-hint').innerText())
    await page.keyboard.press('?')
    await page.waitForTimeout(300)
    check('P2-6 ? 打开快捷键帮助', (await page.locator('#kb-help').count()) === 1)
    await page.keyboard.press('Escape')
    await page.waitForTimeout(200)
    check('P2-6 Esc 关闭快捷键帮助', (await page.locator('#kb-help').count()) === 0)
    await page.keyboard.press('j')
    await page.waitForTimeout(200)
    check('P2-6 j 键移动列表光标', (await page.locator('.kb-item.is-cursor').count()) === 1)

    // ---------- 搜索历史（P7） ----------
    await page.fill('#kb-search', '铝业')
    await page.waitForTimeout(1000)
    await page.fill('#kb-search', '')
    await page.waitForTimeout(500)
    check('P7 搜索历史记录了刚搜过的词', (await page.locator('.kb-hist-item').count()) >= 1,
      `${await page.locator('.kb-hist-item').count()} 条`)
    await shot(page, '14-history.png', true)

    // ---------- 已保存筛选（P7） ----------
    await page.click('#kb-more-btn')
    await page.waitForTimeout(120)
    await page.click('#kb-save-filter')
    await page.waitForTimeout(500)
    check('P7 保存筛选出现在左导航', (await page.locator('.kb-saved-item').count()) === 1,
      await page.locator('#kb-saved').innerText())
    await page.locator('.kb-saved-item').first().click()
    await page.waitForTimeout(900)
    check('P7 套用已保存筛选后列表正常', (await page.locator('.kb-item').count()) > 0)
    await shot(page, '15-saved-filter.png', true)
    await page.locator('.kb-saved-del').first().click()
    await page.waitForTimeout(300)
    check('P7 删除保存筛选后列表消失', (await page.locator('.kb-saved-item').count()) === 0)

    // ---------- P13：LLM Wiki 文章层（临时后端无模型 → 验证降级路径） ----------
    const wikiListing = await api('/api/wiki/articles')
    // mode 跟的是「模型可用性」，不是「库里有没有文章」：临时后端没有 AI，
    // 即使用真实索引快照（里面已有文章）也必须是 disabled。
    const aiConfigured = (await api('/api/kb/ai/stats')).json?.configured === true
    const wikiTotal = wikiListing.json?.total
    const wikiMode = wikiListing.json?.mode
    check('P13 GET /api/wiki/articles 返回文章集与模式',
      wikiListing.status === 200 && Number.isInteger(wikiTotal) &&
      Array.isArray(wikiListing.json?.items) &&
      (aiConfigured ? wikiMode !== 'disabled' : wikiMode === 'disabled'),
      `status=${wikiListing.status} total=${wikiTotal} mode=${wikiMode} ai=${aiConfigured}`)
    const wikiStats = await api('/api/wiki/stats')
    check('P13 GET /api/wiki/stats 显示候选与禁用状态',
      Number.isInteger(wikiStats.json?.candidates) && wikiStats.json.candidates >= 0 &&
      Number.isInteger(wikiStats.json?.articles) &&
      (aiConfigured ? wikiStats.json.mode !== 'disabled' : wikiStats.json.mode === 'disabled'),
      `candidates=${wikiStats.json?.candidates} mode=${wikiStats.json?.mode} ai=${aiConfigured}`)
    const wikiCompile = await api('/api/wiki/compile', { method: 'POST' })
    check('P13 AI 未配置时 compile 返回 503', wikiCompile.status === 503, `${wikiCompile.status}`)
    const wikiHtmlResp = await fetch(ORIGIN + '/wiki/')
    const wikiHtml = await wikiHtmlResp.text()
    check('P13 /wiki/ 索引页可访问且与图谱分层',
      wikiHtmlResp.status === 200 && wikiHtml.includes('LLM Wiki') && wikiHtml.includes('知识图谱'))
    check('P13 /wiki/<不存在> 返回 404', (await fetch(ORIGIN + '/wiki/no-such-article')).status === 404)
    check('P13 侧栏有独立「LLM Wiki」入口', (await page.locator('#kb-wiki-entry').count()) === 1)

    // ---------- v0.30：Wiki v2（目录 / 日志 / 交叉引用 / 问答回流） ----------
    const indexMd = await fetch(ORIGIN + '/wiki/index.md')
    const indexMdText = await indexMd.text()
    check('v0.30 /wiki/index.md 是机器可读目录',
      indexMd.status === 200 && indexMdText.startsWith('# LLM Wiki 索引') &&
      /\[.+?\]\(\/wiki\/[^)]+\)/.test(indexMdText),
      `status=${indexMd.status} bytes=${indexMdText.length}`)

    const logMd = await fetch(ORIGIN + '/wiki/log.md')
    const logMdText = await logMd.text()
    check('v0.30 /wiki/log.md 是追加式变更日志',
      logMd.status === 200 && logMdText.includes('# 变更日志') && /^## \[/m.test(logMdText),
      `status=${logMd.status} entries=${(logMdText.match(/^## \[/gm) || []).length}`)

    const seededSlug = wikiListing.json?.items?.[0]?.slug
    if (seededSlug) {
      const articleHtml = await (await fetch(`${ORIGIN}/wiki/${encodeURIComponent(seededSlug)}`)).text()
      const outLinks = [...articleHtml.matchAll(/href="([^"]*\/wiki\/[^"#]+)"/g)]
        .map((match) => match[1])
        .filter((href) => !href.endsWith(`/wiki/${seededSlug}`))
      check('v0.30 文章正文有指向其它 wiki 页的交叉引用', outLinks.length >= 1,
        `slug=${seededSlug} links=${outLinks.length}`)
      check('v0.30 引用标记渲染成可点击上标',
        /class="cite"><a href="#src-\d+"/.test(articleHtml) ||
        !/\[\d+\]/.test(articleHtml.replace(/<[^>]+>/g, '')),
        'no cite markers')
    } else {
      check('v0.30 文章正文有指向其它 wiki 页的交叉引用', false, '没有种子文章')
      check('v0.30 引用标记渲染成可点击上标', false, '没有种子文章')
    }

    const answerSave = await api('/api/wiki/answer', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        question: '验收：两融余额现在是什么水平？',
        answer: '验收用答案，引用一篇来源[1]。',
        sources: [{ path: 'doc/6b0fc6b07cc357d2.html', title: 'A股市场全景分析报告 | 2026-12-02 收盘' }],
      }),
    })
    check('v0.30 问答可以存成 Wiki 页',
      answerSave.status === 200 && answerSave.json?.ok === true && !!answerSave.json?.slug,
      `status=${answerSave.status} slug=${answerSave.json?.slug || ''}`)
    if (answerSave.json?.slug) {
      const savedHtml = await fetch(`${ORIGIN}/wiki/${encodeURIComponent(answerSave.json.slug)}`)
      check('v0.30 存下来的问答页可访问', savedHtml.status === 200, `${savedHtml.status}`)
    } else {
      check('v0.30 存下来的问答页可访问', false, '没有 slug')
    }

    // ---------- 中等宽度：工具栏不能把按钮挤成竖排文字 ----------
    // 回归：860–1300px 曾是单行 flex 且不换行，按钮被压到 41px 宽、逐字竖排
    // （保存筛选 5 行、追溯 3 行）。现在要求换行而不是压缩。
    const toolbarIssues = []
    for (const width of [900, 1000, 1100, 1280]) {
      await page.setViewportSize({ width, height: 900 })
      await page.waitForTimeout(150)
      const metrics = await page.evaluate(() => {
        const toolbar = document.querySelector('.kb-toolbar')
        const controls = [...toolbar.querySelectorAll('button, select, .kb-sort-label, .kb-result')]
        return {
          tall: controls
            .map((el) => ({
              label: (el.innerText || el.value || '').replace(/\s+/g, ' ').trim().slice(0, 12),
              h: Math.round(el.getBoundingClientRect().height),
            }))
            .filter((item) => item.h > 44),
          searchW: Math.round(document.querySelector('.kb-search-wrap').getBoundingClientRect().width),
          overflowX: document.documentElement.scrollWidth > window.innerWidth + 1,
        }
      })
      if (metrics.tall.length || metrics.searchW < 200 || metrics.overflowX) toolbarIssues.push({ width, ...metrics })
    }
    check('P0-4 中等宽度（900–1280）：工具栏不竖排、搜索框可用、无横向溢出',
      toolbarIssues.length === 0,
      toolbarIssues.map((item) => `${item.width}px tall=${JSON.stringify(item.tall)} search=${item.searchW} overflowX=${item.overflowX}`).join(' | '))
    await page.setViewportSize({ width: 1100, height: 900 })
    await page.waitForTimeout(200)
    await shot(page, '16-toolbar-1100.png')

    // ---------- 移动端 ----------
    await page.setViewportSize({ width: 390, height: 844 })
    await page.reload({ waitUntil: 'networkidle' })
    await page.waitForSelector('.kb-item')
    check('移动端：侧栏与卡片可见', await page.locator('.kb-side').isVisible() && await page.locator('.kb-item').first().isVisible())
    await page.fill('#kb-search', '全景')
    await page.waitForTimeout(700)
    check('移动端：搜索可用', (await page.locator('.kb-item').count()) > 0)
    const mobileMetrics = await page.evaluate(() => {
      const nav = [...document.querySelectorAll('.kb-navitem')]
      const cards = [...document.querySelectorAll('.kb-item')]
      return {
        navWrapped: nav.filter((el) => el.getBoundingClientRect().height > 44).length,
        overflowX: document.documentElement.scrollWidth > window.innerWidth + 1,
        visibleCards: cards.filter((el) => el.getBoundingClientRect().top < window.innerHeight).length,
      }
    })
    check('P0-2 移动端：导航不逐字换行', mobileMetrics.navWrapped === 0, `wrapped=${mobileMetrics.navWrapped}`)
    check('P0-2 移动端：无横向溢出', !mobileMetrics.overflowX)
    check('P0-2 移动端：首屏至少 2 张卡片', mobileMetrics.visibleCards >= 2, `visible=${mobileMetrics.visibleCards}`)
    await shot(page, '06-mobile.png', true)

    // P13+：文章时间线/相关文章 + 图谱画布
    const seededArticles = await seedArticles([
      { slug: 'topic-verify-a', title: '校验主题 A', overview: '主题 A 的总览', body: '# 校验主题 A\n\n总览 A\n\n## 小节一\n\n正文 [1]\n\n## 小节二\n\n更多 [2]\n',
        sources: [
          { path: '20260101/a-share-report.html', title: 'A股市场全景分析报告', date: '2026-01-01' },
          { path: '20260115/xhs-note.html', title: '小红书爆款笔记精读', date: '2026-01-15' },
        ] },
      { slug: 'topic-verify-b', title: '校验主题 B', overview: '主题 B 的总览', body: '# 校验主题 B\n\n总览 B\n\n## 小节一\n\n正文 [1]\n\n## 小节二\n\n更多 [2]\n',
        sources: [
          { path: '20260101/a-share-report.html', title: 'A股市场全景分析报告', date: '2026-01-01' },
          { path: '20260115/xhs-note.html', title: '小红书爆款笔记精读', date: '2026-01-15' },
        ] },
    ])
    check('种子文章写入索引', seededArticles, seedLog.slice(0, 160))
    const detail = await (await fetch(ORIGIN + '/api/wiki/article/topic-verify-a')).json().catch(() => ({}))
    const wikiIndexHtml = await (await fetch(ORIGIN + '/wiki/')).text()
    const articleHtml = await (await fetch(ORIGIN + '/wiki/topic-verify-a')).text()
    check('P2-3 Wiki 文章页生成目录与阅读进度',
      articleHtml.includes('class="toc"') && articleHtml.includes('id="readbar-i"') &&
      articleHtml.includes('<h2 id="sec-1"'),
      `toc=${articleHtml.includes('class="toc"')} bar=${articleHtml.includes('id="readbar-i"')}`)
    // 不变式：按钮数 = 过期文章数 + 顶部「生成一篇」，不给每张卡挂高成本按钮
    const wikiListForButtons = (await api('/api/wiki/articles?limit=200')).json || {}
    const staleCount = (wikiListForButtons.items || []).filter((item) => item.state !== 'live').length
    const genButtons = wikiIndexHtml.split('onclick="gen(').length - 1
    check('P1-4 Wiki 索引页只为过期文章保留重新生成', genButtons === staleCount + 1,
      `genButtons=${genButtons} stale=${staleCount}`)

    check('文章详情返回时间线与相关文章',
      (detail.timeline || []).length >= 2 && (detail.related || []).length >= 1,
      `timeline=${(detail.timeline || []).length} related=${(detail.related || []).length}`)
    await fetch(ORIGIN + '/api/graph/compile?force=1', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{"force":true}' })
    const graphPayload = await (await fetch(ORIGIN + '/api/graph/graph?limit=50')).json().catch(() => ({}))
    check('图谱画布数据接口返回节点与边',
      (graphPayload.nodes || []).length >= 1 && Array.isArray(graphPayload.edges),
      `nodes=${(graphPayload.nodes || []).length} edges=${(graphPayload.edges || []).length}`)
    const canvasResponse = await page.goto(ORIGIN + '/graph/canvas', { waitUntil: 'load' })
    const canvasCount = await page.locator('#kb-canvas').count()
    check('图谱画布页可打开', canvasResponse.status() === 200 && canvasCount === 1,
      `status=${canvasResponse.status()} canvas=${canvasCount}`)
    await page.waitForFunction(() => /个节点/.test(document.getElementById('kb-meta')?.textContent || ''), null, { timeout: 20000 })
    const canvasPixels = await page.evaluate(() => document.getElementById('kb-canvas').toDataURL().length)
    check('P0-3 画布：布局完成后有像素输出', canvasPixels > 8000, `dataUrl=${canvasPixels}`)
    const t0 = Date.now()
    await page.reload({ waitUntil: 'load' })
    await page.waitForFunction(() => /个节点/.test(document.getElementById('kb-meta')?.textContent || ''), null, { timeout: 5000 })
    const reloadMs = Date.now() - t0
    check('P0-3 画布：二次进入命中布局缓存', reloadMs < 3000, `${reloadMs}ms`)
    await page.screenshot({ path: join(OUT, '22-graph-canvas.png'), fullPage: false })
    await page.goto(ORIGIN + '/', { waitUntil: 'load' })

    // 计算可见按钮里「内容」相对按钮盒子的偏移：|dx|、|dy| 超过 1px 就是没居中。
    // 跳过左对齐的列表行、带伪元素装饰（如分隔点）的按钮。
    const centeringIssues = async () => page.evaluate(() => {
      const SKIP = /kb-cat|kb-navitem|kb-hint-chip|kb-menu-item|kb-footbtn|kb-star|kb-tag|kb-review-row|kb-item-open/
      const issues = []
      for (const el of document.querySelectorAll('.kb-iconbtn, .kb-btn')) {
        if (el.offsetParent === null || SKIP.test(String(el.className))) continue
        const before = getComputedStyle(el, '::before').content
        const after = getComputedStyle(el, '::after').content
        const hasPseudo = [before, after].some((v) => v && v !== 'none' && v !== 'normal')
        if (hasPseudo) continue
        const box = el.getBoundingClientRect()
        if (box.width < 12 || box.height < 12) continue
        let left = Infinity, right = -Infinity, top = Infinity, bottom = -Infinity
        for (const kid of el.children) {
          const r = kid.getBoundingClientRect()
          if (!r.width && !r.height) continue
          left = Math.min(left, r.left); right = Math.max(right, r.right)
          top = Math.min(top, r.top); bottom = Math.max(bottom, r.bottom)
        }
        const textNodes = [...el.childNodes].filter((n) => n.nodeType === 3 && n.textContent.trim())
        if (textNodes.length) {
          const range = document.createRange()
          textNodes.forEach((n) => range.selectNodeContents(n))
          const r = range.getBoundingClientRect()
          if (r.width) {
            left = Math.min(left, r.left); right = Math.max(right, r.right)
            top = Math.min(top, r.top); bottom = Math.max(bottom, r.bottom)
          }
        }
        if (!isFinite(left)) continue
        const dx = ((left + right) / 2) - (box.left + box.right) / 2
        const dy = ((top + bottom) / 2) - (box.top + box.bottom) / 2
        if (Math.abs(dx) > 1 || Math.abs(dy) > 1) {   // 实测最大 0.89px，1.5px 的「图标偏上」能被抓住
          issues.push(`${String(el.className).slice(0, 24)} "${(el.textContent || '').trim().slice(0, 8)}" dx=${dx.toFixed(1)} dy=${dy.toFixed(1)}`)
        }
      }
      return issues
    })

    // ---------- v0.28：布局一致性回归 ----------
    // 只断言「不变式」：同一行的控件必须同高、不同视口不许横向溢出、
    // 窄屏主栏不能被侧边栏挤窄。不锁具体像素，样式怎么调都不会误报。
    const LAYOUT_VIEWPORTS = [[390, 844], [768, 900], [1100, 900], [1440, 900]]
    const layoutIssues = []
    const outerScrollIssues = []
    for (const [width, height] of LAYOUT_VIEWPORTS) {
      await page.setViewportSize({ width, height })
      await page.goto(ORIGIN + '/', { waitUntil: 'networkidle' })
      await page.waitForSelector('.kb-item')
      await page.waitForTimeout(250)
      const probe = await page.evaluate(() => {
        const heights = (sel) => {
          const row = document.querySelector(sel)
          if (!row) return []
          return [...new Set([...row.querySelectorAll('button, a.kb-btn')]
            .filter((el) => el.offsetParent !== null)
            .map((el) => Math.round(el.getBoundingClientRect().height)))]
        }
        const main = document.querySelector('.kb-main').getBoundingClientRect()
        // 主栏内部滚到底之后，外层文档必须撑不住滚动，否则会露出空白。
        window.scrollTo(0, 99999)
        const outerScrollY = window.scrollY
        window.scrollTo(0, 0)
        return {
          overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
          main: Math.round(main.width),
          viewport: window.innerWidth,
          toolbar: heights('.kb-toolbar'),
          outerScrollY,
        }
      })
      if (probe.overflow > 0) layoutIssues.push(`${width}px 横向溢出 ${probe.overflow}px`)
      // 移动端主栏必须独占视口（导航是抽屉）；桌面/中屏只要不被压到不可用即可
      const minMain = width <= 860 ? Math.round(width * 0.9) : 600
      if (probe.main < minMain) layoutIssues.push(`${width}px 主栏只有 ${probe.main}px（应 ≥ ${minMain}）`)
      if (probe.toolbar.length > 1) layoutIssues.push(`${width}px 工具条高度不一致 ${probe.toolbar.join('/')}`)
      // 移动端需要整页滚动，桌面/中屏则是 100vh 应用外壳，外层不允许滚出空白。
      if (width > 860 && probe.outerScrollY > 0) outerScrollIssues.push(`${width}px 外层文档可滚动 ${probe.outerScrollY}px`)
    }
    check('四档视口：无横向溢出、主栏不被压缩、工具条同高', layoutIssues.length === 0, layoutIssues.join(' | '))
    check('桌面主面板：外层文档滚不动（主栏滚到底不露空白）',
      outerScrollIssues.length === 0, outerScrollIssues.join(' | '))

    await page.setViewportSize({ width: 1440, height: 900 })
    await page.reload({ waitUntil: 'networkidle' })
    await page.waitForSelector('.kb-item')
    await page.locator('.kb-item-open').first().click()
    await page.waitForSelector('#kb-drawer:not(.bl-hidden)')
    await page.waitForTimeout(300)
    const drawerHeights = await page.evaluate(() => [...new Set([...document.querySelectorAll('#kb-drawer-actions .kb-btn, #kb-drawer-actions .kb-iconbtn')]
      .filter((el) => el.offsetParent !== null).map((el) => Math.round(el.getBoundingClientRect().height)))])
    check('抽屉动作行控件同高', drawerHeights.length === 1, `heights=${drawerHeights.join('/')}`)
    const drawerCentering = await centeringIssues()
    check('抽屉按钮内容居中', drawerCentering.length === 0, drawerCentering.slice(0, 3).join(' | '))
    await page.keyboard.press('Escape')
    await page.waitForTimeout(200)

    await page.evaluate(() => kbReviewOpen())
    await page.waitForSelector('#kb-review:not(.bl-hidden)')
    await page.waitForTimeout(300)
    const footHeights = await page.evaluate(() => [...new Set([...document.querySelectorAll('#kb-review .kb-ask-foot .kb-btn')]
      .filter((el) => el.offsetParent !== null).map((el) => Math.round(el.getBoundingClientRect().height)))])
    check('模态脚注按钮同高', footHeights.length === 1, `heights=${footHeights.join('/')}`)
    const footCentering = await centeringIssues()
    check('模态与工具栏按钮内容居中', footCentering.length === 0, footCentering.slice(0, 3).join(' | '))
    await page.keyboard.press('Escape')
    await page.waitForTimeout(200)

    // ---------- v0.36.1：图谱 / Wiki 在主区内切换，左侧筛选栏不换 ----------
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto(ORIGIN + '/', { waitUntil: 'networkidle' })
    await page.waitForSelector('.kb-item')
    const sideBefore = await page.locator('#kb-side').evaluate((el) => ({
      width: Math.round(el.getBoundingClientRect().width),
      navs: el.querySelectorAll('.kb-navitem').length,
      cats: el.querySelectorAll('.kb-cat').length,
      visible: !!el.offsetParent,
    }))
    await page.click('#kb-graph-entry')
    await page.waitForSelector('#kb-explore-view:not(.bl-hidden)')
    await page.waitForTimeout(900)
    const graphExplore = await page.evaluate(() => ({
      width: (() => { const el = document.querySelector('#kb-side'); return el ? Math.round(el.getBoundingClientRect().width) : 0 })(),
      navs: document.querySelectorAll('#kb-side .kb-navitem').length,
      cats: document.querySelectorAll('#kb-side .kb-cat').length,
      visible: !!document.querySelector('#kb-side')?.offsetParent,
      listVisible: !!document.querySelector('#kb-list')?.offsetParent,
      back: !!document.querySelector('#kb-explore-back')?.offsetParent,
      url: location.pathname,
      frameSrc: document.querySelector('#kb-explore-frame')?.getAttribute('src') || '',
    }))
    const graphFrame = page.frames().find((item) => item.url().includes('/graph/'))
    const graphInner = graphFrame ? await graphFrame.evaluate(() => ({
      embedded: document.documentElement.classList.contains('vk-embedded'),
      side: getComputedStyle(document.querySelector('.vk-sidebar')).display,
      pageTitle: document.querySelector('.vk-page-title')?.textContent || '',
      canvas: !!document.querySelector('#kb-canvas'),
    })) : null
    check('P14 知识图谱在主区内打开，左侧筛选栏原样保留',
      graphExplore.url === '/' && graphExplore.visible && !graphExplore.listVisible &&
      graphExplore.width === sideBefore.width && graphExplore.navs === sideBefore.navs && graphExplore.cats === sideBefore.cats &&
      graphExplore.back && /embed=1/.test(graphExplore.frameSrc) && graphInner?.embedded && graphInner.side === 'none' &&
      graphInner.canvas && graphInner.pageTitle === '知识图谱',
      JSON.stringify({ graphExplore, graphInner, sideBefore }))
    await page.click('#kb-explore-back')
    await page.waitForTimeout(250)
    const backToReports = await page.evaluate(() => ({
      listVisible: !!document.querySelector('#kb-list')?.offsetParent,
      exploreHidden: !!document.querySelector('#kb-explore-view')?.classList.contains('bl-hidden'),
      searchVisible: !!document.querySelector('.kb-searchbar')?.offsetParent,
    }))
    await page.click('#kb-wiki-entry')
    await page.waitForSelector('#kb-explore-view:not(.bl-hidden)')
    await page.waitForTimeout(900)
    const wikiFrame = page.frames().find((item) => item.url().includes('/wiki/'))
    const wikiInner = wikiFrame ? await wikiFrame.evaluate(() => ({
      embedded: document.documentElement.classList.contains('vk-embedded'),
      side: getComputedStyle(document.querySelector('.vk-sidebar')).display,
      title: document.querySelector('.vk-page-title')?.textContent || '',
      cards: document.querySelectorAll('.card.wiki-item').length,
    })) : null
    const wikiSidebar = await page.locator('#kb-side').evaluate((el) => ({
      visible: !!el.offsetParent,
      navs: el.querySelectorAll('.kb-navitem').length,
    }))
    check('P14 LLM Wiki 与图谱共用同一内嵌区，返回报告列表正常',
      backToReports.listVisible && backToReports.exploreHidden && backToReports.searchVisible &&
      wikiSidebar.visible && wikiSidebar.navs === sideBefore.navs && wikiInner?.embedded && wikiInner.side === 'none' &&
      wikiInner.cards > 0 && wikiInner.title === 'LLM Wiki',
      JSON.stringify({ backToReports, wikiSidebar, wikiInner }))
    await page.click('#kb-explore-back')
    await page.waitForTimeout(200)

    // ---------- v0.37：统一来源片段 / 问答范围与证据装配 / 复制重生成 / 召回 / 状态 / 记录 ----------
    let evidenceDoc = null
    const evidencePool = (await api('/api/kb?limit=80')).json?.items || []
    for (const item of evidencePool) {
      const doc = (await api('/api/kb/trace/doc?path=' + encodeURIComponent(item.path))).json
      const block = (doc?.blocks || []).find((row) => (row.text || '').trim().length >= 40)
      if (block) { evidenceDoc = { item, block }; break }
    }
    check('v0.37 找到带真实块的报告用于来源断言', !!evidenceDoc, `sampled=${evidencePool.length}`)
    if (!evidenceDoc) throw new Error('没有可用于来源预览的命中块')

    const evidenceSeed = await seedArticles([{
      slug: 'topic-evidence-v37',
      title: '证据抽屉验收',
      overview: '用于验收统一来源片段抽屉的条目。',
      body: '# 证据抽屉验收\n\n## 第一节\n\n用于来源片段与引用抽屉验收的正文 [1]\n',
      sources: [{
        path: evidenceDoc.item.path,
        title: evidenceDoc.item.title,
        date: evidenceDoc.item.date || '2026-01-01',
      }],
    }])
    check('v0.37 种入带真实来源的验收 Wiki 文章', evidenceSeed, seedLog.slice(0, 160))

    const askStreamGlob = '**/api/kb/ask/stream*'
    const waitSourceLoaded = () => page.waitForFunction(() => {
      const layer = document.querySelector('.kb-src-layer')
      const title = layer && !layer.hidden ? layer.querySelector('.kb-src-title') : null
      return title && title.textContent && !title.textContent.includes('正在读取来源')
    }, null, { timeout: 5000 })
    const mockAnswer = '结论：验收问答通过 [1]。'
    const askLog = []
    await page.route(askStreamGlob, async (route) => {
      if (route.request().method() !== 'POST') return route.continue()
      const body = JSON.parse(route.request().postData() || '{}')
      askLog.push(body)
      const scope = body.scope || 'all'
      const citation = {
        n: 1,
        kind: 'report',
        title: evidenceDoc.item.title,
        path: evidenceDoc.item.path,
        url: `reports/${evidenceDoc.item.path}`,
        date: evidenceDoc.item.date || '',
        category: evidenceDoc.item.category || '',
        score: 0.9123,
        summary: '验收来源摘要',
        block: {
          ord: evidenceDoc.block.ord,
          kind: evidenceDoc.block.kind,
          heading: evidenceDoc.block.heading || '',
          text: evidenceDoc.block.text,
          score: 0.9,
          match: 'title',
        },
      }
      const assembly = {
        scope,
        mode: 'hybrid',
        candidate_total: 12,
        included: 1,
        omitted: 11,
        kinds: { report: 1, article: 0, node: 0 },
        filters: scope === 'current' ? { ...(body.filters || {}) } : {},
      }
      const events = [
        `event: citations\ndata: ${JSON.stringify({ citations: [citation], related: [], mode: 'hybrid', assembly, model: 'verify-app' })}\n\n`,
        `event: delta\ndata: ${JSON.stringify({ text: mockAnswer })}\n\n`,
        `event: done\ndata: ${JSON.stringify({ answer: mockAnswer, model: 'verify-app' })}\n\n`,
      ].join('')
      await new Promise((done) => setTimeout(done, 120))
      await route.fulfill({
        status: 200,
        headers: { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-cache' },
        body: events,
      })
    })

    check('v0.37 问答范围控件默认全部知识',
      (await page.locator('#kb-ask-scope').inputValue()) === 'all' &&
      (await page.locator('#kb-ask-scope-state').innerText()).includes('报告 + Wiki + 图谱'))
    const askFirstReq = page.waitForRequest((request) =>
      request.method() === 'POST' && request.url().includes('/api/kb/ask/stream'))
    await page.fill('#kb-ask-input', '市场')
    await page.click('#kb-ask-submit')
    await askFirstReq
    await page.waitForFunction(() =>
      document.getElementById('kb-ask-submit')?.textContent === '提问' && document.getElementById('kb-ask-copy'),
    null, { timeout: 15000 })
    check('v0.37 问答请求带 scope=all，且 mock 回答渲染完成',
      askLog.length === 1 && askLog[0].scope === 'all', JSON.stringify(askLog[0]?.scope))
    const inlineCiteButton = page.locator('#kb-ask-result .kb-ask-answer .kb-cite-jump')
    check('v0.37 正文 [n] 引用变成可点击来源按钮',
      (await inlineCiteButton.count()) === 1 &&
      (await inlineCiteButton.first().getAttribute('data-path')) === evidenceDoc.item.path &&
      (await inlineCiteButton.first().getAttribute('data-ord')) === String(evidenceDoc.block.ord))
    const assemblyText = await page.locator('#kb-ask-result .kb-ask-assembly').innerText()
    check('v0.37 证据装配显示范围 / 候选 / 引用 / 未引用 / 来源构成',
      assemblyText.includes('证据装配') && assemblyText.includes('全部知识') &&
      assemblyText.includes('候选') && assemblyText.includes('12') &&
      assemblyText.includes('引用') && assemblyText.includes('未引用') && assemblyText.includes('报告 1'),
      assemblyText.replace(/\s+/g, ' ').slice(0, 140))
    check('v0.37 回答有复制 / 重新生成 / 存为 Wiki 三个动作',
      (await page.locator('#kb-ask-copy').count()) === 1 &&
      (await page.locator('#kb-ask-retry').count()) === 1 &&
      (await page.locator('#kb-ask-save-wiki').count()) === 1)

    await page.click('#kb-ask-copy')
    await page.waitForFunction(() => (document.querySelector('.bl-toast')?.textContent || '').includes('答案已复制'),
      null, { timeout: 5000 })
    check('v0.37 复制答案给出成功反馈', true)

    await inlineCiteButton.first().click()
    await waitSourceLoaded()
    const sourceText = (await page.locator('.kb-src-layer').innerText()).replace(/\s+/g, ' ')
    const blockSnippet = String(evidenceDoc.block.text || '').replace(/\s+/g, ' ').trim().slice(0, 24)
    check('v0.37 点击问答 [1] 打开来源片段抽屉并展示原文块',
      sourceText.includes(evidenceDoc.item.title) && sourceText.includes(blockSnippet) &&
      sourceText.includes('报告 · 来源片段') && (await page.locator('.kb-src-layer [data-kb-src-open-report]').count()) === 1 &&
      (await page.locator('.kb-src-layer a.kb-src-btn', { hasText: '定位原文' }).count()) === 1,
      sourceText.slice(0, 140))
    await shot(page, '75-source-preview.png')
    await page.keyboard.press('Escape')
    await page.waitForFunction(() => document.querySelector('.kb-src-layer')?.hidden === true)
    check('v0.37 来源抽屉 Escape 关闭且不关掉底下问答', await page.locator('#kb-ask').isVisible())

    const askBeforeRetry = askLog.length
    const retryReq = page.waitForRequest((request) =>
      request.method() === 'POST' && request.url().includes('/api/kb/ask/stream'))
    await page.click('#kb-ask-retry')
    await retryReq
    await page.waitForFunction(() =>
      document.getElementById('kb-ask-submit')?.textContent === '提问' && document.getElementById('kb-ask-copy'),
    null, { timeout: 15000 })
    check('v0.37 重新生成再次请求并保留同一来源',
      askLog.length === askBeforeRetry + 1 &&
      (await page.locator('#kb-ask-result .kb-ask-answer .kb-cite-jump').count()) === 1)
    const retryAnswer = await page.locator('#kb-ask-result .kb-ask-answer').innerText()
    check('v0.37 重新生成后答案内容正常', retryAnswer.includes('验收问答通过'), retryAnswer.slice(0, 60))

    const qaCategory = tree.categories.find((cat) => cat.count > 1 && cat.count < tree.total)?.name || tree.categories[0].name
    await page.click(`#kb-cats .kb-cat[data-cat="${qaCategory}"]`)
    await page.waitForTimeout(450)
    await page.selectOption('#kb-ask-scope', 'current')
    await page.waitForFunction((name) =>
      (document.getElementById('kb-ask-scope-state')?.textContent || '').includes(name) &&
      (document.getElementById('kb-ask-scope-state')?.textContent || '').includes('按当前筛选'), qaCategory,
    { timeout: 5000 })
    const currentReq = page.waitForRequest((request) =>
      request.method() === 'POST' && request.url().includes('/api/kb/ask/stream'))
    await page.fill('#kb-ask-input', '市场')
    await page.click('#kb-ask-submit')
    await currentReq
    await page.waitForFunction(() =>
      document.getElementById('kb-ask-submit')?.textContent === '提问' && document.getElementById('kb-ask-copy'),
    null, { timeout: 15000 })
    const currentAsk = askLog[askLog.length - 1]
    const currentAssembly = await page.locator('#kb-ask-result .kb-ask-assembly').innerText()
    check('v0.37 当前筛选范围作为 scope=current + filters 发出',
      currentAsk.scope === 'current' && currentAsk.filters?.category === qaCategory &&
      currentAssembly.includes('当前筛选') && currentAssembly.includes(qaCategory),
      JSON.stringify({ scope: currentAsk.scope, category: currentAsk.filters?.category, text: currentAssembly.replace(/\s+/g, ' ').slice(0, 120) }))
    await page.click('#kb-filterbar .kb-chip-clear')
    await page.waitForTimeout(350)
    await page.selectOption('#kb-ask-scope', 'all')

    await page.selectOption('#kb-ask-scope', 'wiki')
    await page.check('#kb-ask-evidence')
    await page.fill('#kb-ask-input', '主题')
    await page.click('#kb-ask-submit')
    await page.waitForSelector('#kb-ask-result .kb-evidence', { timeout: 10000 })
    const evidenceText = await page.locator('#kb-ask-result').innerText()
    check('v0.37 只看证据跟随范围：仅 Wiki 命中文章并显示证据装配',
      (await page.locator('#kb-ask-result .kb-evidence').count()) >= 1 &&
      (await page.locator('#kb-ask-result .kb-kind-tag').first().innerText()).includes('Wiki') &&
      evidenceText.includes('仅 Wiki') && evidenceText.includes('证据装配'),
      evidenceText.replace(/\s+/g, ' ').slice(0, 140))
    await page.locator('#kb-ask-result .kb-evidence .kb-linkbtn').first().click()
    await waitSourceLoaded()
    const articleSourceText = await page.locator('.kb-src-layer').innerText()
    check('v0.37 证据里的 Wiki 来源也能打开统一片段抽屉',
      articleSourceText.includes('LLM Wiki') && articleSourceText.includes('打开 Wiki 页'),
      articleSourceText.replace(/\s+/g, ' ').slice(0, 100))
    await page.keyboard.press('Escape')
    await page.waitForFunction(() => document.querySelector('.kb-src-layer')?.hidden === true)
    await page.uncheck('#kb-ask-evidence')
    await page.selectOption('#kb-ask-scope', 'all')
    await page.unroute(askStreamGlob)

    // 召回测试
    await page.click('#kb-more-btn')
    await page.click('#kb-recall-entry')
    await page.waitForSelector('#kb-recall:not(.bl-hidden)')
    await page.fill('#kb-recall-q', '市场')
    await page.selectOption('#kb-recall-mode', 'lexical')
    await page.selectOption('#kb-recall-limit', '4')
    await page.click('#kb-recall-run')
    await page.waitForSelector('#kb-recall-body .kb-recall-item', { timeout: 10000 })
    const recallItems = await page.locator('#kb-recall-body .kb-recall-item').count()
    const recallText = await page.locator('#kb-recall').innerText()
    check('v0.37 召回测试显示 Top-K 结果、分数、来源与模式',
      recallItems >= 1 && recallItems <= 4 &&
      (await page.locator('#kb-recall-body .kb-recall-meta').count()) === recallItems &&
      recallText.includes('综合') && recallText.includes('模式 词法检索') && recallText.includes('用时'),
      `items=${recallItems} hint=${(await page.locator('#kb-recall-hint').innerText()).slice(0, 90)}`)
    await shot(page, '76-recall-test.png')
    await page.locator('#kb-recall-body .kb-recall-title').first().click()
    await waitSourceLoaded()
    check('v0.37 召回条目可打开来源片段抽屉',
      (await page.locator('.kb-src-layer .kb-src-title').innerText()).trim().length > 2)
    await page.keyboard.press('Escape')
    await page.waitForFunction(() => document.querySelector('.kb-src-layer')?.hidden === true)
    check('v0.37 关闭来源抽屉不关闭底下召回模态', await page.locator('#kb-recall').isVisible())
    await page.fill('#kb-recall-q', 'zzzz-绝对不命中的词')
    await page.click('#kb-recall-run')
    await page.waitForSelector('#kb-recall-body .kb-empty-card', { timeout: 5000 })
    check('v0.37 召回测试空态提示',
      (await page.locator('#kb-recall-body').innerText()).includes('没有召回结果'))
    const recallGlob = '**/api/kb/recall*'
    await page.route(recallGlob, (route) => route.fulfill({
      status: 200,
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ ok: false, error: '验收模拟召回失败' }),
    }))
    await page.fill('#kb-recall-q', '触发验收错误')
    await page.click('#kb-recall-run')
    await page.waitForSelector('#kb-recall-body .kb-ask-error', { timeout: 5000 })
    check('v0.37 召回测试错误态展示原因',
      (await page.locator('#kb-recall-body').innerText()).includes('验收模拟召回失败'))
    await page.unroute(recallGlob)
    await page.click('#kb-recall .kb-ask-foot .kb-btn-primary')
    await page.waitForFunction(() => document.getElementById('kb-recall')?.classList.contains('bl-hidden'))

    // 编译状态
    await page.click('#kb-more-btn')
    await page.click('#kb-compile-entry')
    await page.waitForSelector('#kb-compile-status:not(.bl-hidden)')
    await page.waitForFunction(() => document.querySelectorAll('#kb-compile-body .kb-ops-card').length === 4,
      null, { timeout: 10000 })
    const compileText = await page.locator('#kb-compile-body').innerText()
    check('v0.37 编译状态展示四类构建与编译链',
      compileText.includes('编译链') && compileText.includes('块索引') && compileText.includes('向量') &&
      compileText.includes('知识图谱') && compileText.includes('LLM Wiki') &&
      compileText.includes('平均覆盖') && compileText.includes('过期'),
      compileText.replace(/\s+/g, ' ').slice(0, 140))
    await shot(page, '77-compile-status.png')
    await page.click('#kb-compile-status .kb-ask-foot .kb-btn-primary')
    await page.waitForFunction(() => document.getElementById('kb-compile-status')?.classList.contains('bl-hidden'))

    // 操作记录
    await page.click('#kb-more-btn')
    await page.click('#kb-audit-entry')
    await page.waitForSelector('#kb-audit:not(.bl-hidden)')
    await page.waitForFunction(() => document.querySelectorAll('#kb-audit-body .kb-audit-row').length >= 1,
      null, { timeout: 10000 })
    const auditRows = await page.locator('#kb-audit-body .kb-audit-row').count()
    const auditText = await page.locator('#kb-audit').innerText()
    check('v0.37 操作记录按时间倒序展示并可读',
      auditRows >= 1 && (await page.locator('#kb-audit-body .kb-audit-day').count()) >= 1 &&
      /入库|AI 摘要|AI 分类|状态|分类|记录/.test(auditText) &&
      (await page.locator('#kb-audit-hint').innerText()).includes('最近'),
      `rows=${auditRows} text=${auditText.replace(/\s+/g, ' ').slice(0, 100)}`)
    await shot(page, '78-audit-timeline.png')
    await page.click('#kb-audit .kb-ask-foot .kb-btn-primary')
    await page.waitForFunction(() => document.getElementById('kb-audit')?.classList.contains('bl-hidden'))

    // Wiki 文章：来源列表与正文引用都走统一来源抽屉
    await page.goto(ORIGIN + '/wiki/topic-evidence-v37', { waitUntil: 'networkidle' })
    await page.waitForSelector('.wiki-reader')
    const wikiSourceLink = page.locator('.wiki-reader .sources a[data-kb-source]').first()
    check('v0.37 Wiki 来源链接带来源抽屉数据', (await wikiSourceLink.count()) === 1)
    await wikiSourceLink.click()
    await waitSourceLoaded()
    check('v0.37 Wiki 来源列表可打开统一来源抽屉',
      (await page.locator('.kb-src-layer').innerText()).includes(evidenceDoc.item.title))
    await page.keyboard.press('Escape')
    await page.waitForFunction(() => document.querySelector('.kb-src-layer')?.hidden === true)
    const wikiCite = page.locator('.wiki-reader .wiki-body .cite a').first()
    if (await wikiCite.count()) {
      await wikiCite.click()
      await waitSourceLoaded()
      check('v0.37 Wiki 正文 [n] 上标也打开统一来源抽屉',
        (await page.locator('.kb-src-layer').innerText()).includes(evidenceDoc.item.title))
      await page.keyboard.press('Escape')
      await page.waitForFunction(() => document.querySelector('.kb-src-layer')?.hidden === true)
    } else {
      check('v0.37 Wiki 正文 [n] 上标也打开统一来源抽屉', false, '文章正文没有上标引用')
    }

    // 移动端：新模态与来源抽屉不横向溢出
    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto(ORIGIN + '/', { waitUntil: 'networkidle' })
    await page.waitForSelector('.kb-item')
    await page.evaluate(() => kbRecallOpen('市场'))
    await page.waitForSelector('#kb-recall:not(.bl-hidden)')
    await page.selectOption('#kb-recall-mode', 'lexical')
    await page.click('#kb-recall-run')
    await page.waitForSelector('#kb-recall-body .kb-recall-item', { timeout: 10000 })
    const mobileRecall = await page.evaluate(() => {
      const form = document.querySelector('#kb-recall .kb-recall-form')
      const rect = form ? form.getBoundingClientRect() : { right: 0 }
      return {
        vw: window.innerWidth,
        overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        right: Math.round(rect.right),
        bodyRight: Math.round(document.querySelector('#kb-recall-body')?.getBoundingClientRect().right || 0),
      }
    })
    check('移动端召回测试单列且无横向溢出',
      mobileRecall.overflow <= 0 && mobileRecall.right <= mobileRecall.vw + 1 && mobileRecall.bodyRight <= mobileRecall.vw + 1,
      JSON.stringify(mobileRecall))
    await shot(page, '79-recall-mobile.png')
    await page.keyboard.press('Escape')
    await page.waitForFunction(() => document.getElementById('kb-recall')?.classList.contains('bl-hidden'))
    await page.evaluate((args) => window.kbSourcePreview.open(args), {
      path: evidenceDoc.item.path,
      ord: evidenceDoc.block.ord,
      q: '',
    })
    await waitSourceLoaded()
    const mobileSource = await page.evaluate(() => {
      const dialog = document.querySelector('.kb-src-dialog')
      const rect = dialog ? dialog.getBoundingClientRect() : null
      return rect ? {
        vw: window.innerWidth,
        vh: window.innerHeight,
        left: Math.round(rect.left),
        right: Math.round(rect.right),
        top: Math.round(rect.top),
        bottom: Math.round(rect.bottom),
      } : null
    })
    check('移动端来源抽屉落在视口内（底部抽屉）',
      !!mobileSource && mobileSource.left >= -1 && mobileSource.right <= mobileSource.vw + 1 &&
      mobileSource.bottom <= mobileSource.vh + 1,
      JSON.stringify(mobileSource))
    await shot(page, '80-source-mobile.png')
    await page.keyboard.press('Escape')
    await page.waitForFunction(() => document.querySelector('.kb-src-layer')?.hidden === true)
    await page.setViewportSize({ width: 1440, height: 900 })

    // ---------- v0.38：来源可信度与适用范围 ----------
    const trustSeed = (await api('/api/kb?limit=1')).json?.items?.[0]
    if (trustSeed?.path) {
      await api('/api/kb/source-meta', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: trustSeed.path, source_credibility: 'unknown', source_scope: '' }),
      })
    }
    await page.goto(PAGE_URL, { waitUntil: 'networkidle' })
    await page.waitForSelector('.kb-item')
    check('v0.38 侧栏有四级来源可信度筛选',
      (await page.locator('#kb-credibility .kb-trust-chip').count()) === 4)
    const trustTree = (await api('/api/kb/tree')).json
    check('v0.38 树接口带可信度计数',
      Array.isArray(trustTree?.credibilities) && trustTree.credibilities.length === 4)

    const trustCard = page.locator('.kb-item').first()
    const trustPath = await trustCard.getAttribute('data-path')
    await trustCard.locator('.kb-item-open').click()
    await page.waitForSelector('#kb-drawer:not(.bl-hidden) #kb-drawer-credibility')
    check('v0.38 抽屉默认可信度为未标',
      (await page.locator('#kb-drawer-credibility').inputValue()) === 'unknown' &&
      (await page.locator('#kb-source-cred-tag').innerText()) === '未标')
    await page.locator('#kb-drawer-credibility').selectOption('high')
    await page.locator('#kb-drawer-scope').fill('仅用于 A 股 2026-01 验收')
    await page.locator('#kb-source-save').click()
    await page.waitForFunction(() => document.querySelector('#kb-source-cred-tag')?.textContent === '高')
    const trustSaved = (await api(
      '/api/kb/report/' + trustPath.split('/').map(encodeURIComponent).join('/')
    )).json?.item
    check('v0.38 抽屉保存可信度与适用范围',
      trustSaved?.source_credibility === 'high' &&
      trustSaved?.source_scope === '仅用于 A 股 2026-01 验收')
    const trustTreeAfter = (await api('/api/kb/tree')).json
    const highCount = (tree) => (tree?.credibilities || []).find((row) => row.name === 'high')?.count
    check('v0.38 可信度计数随之更新', highCount(trustTreeAfter) === highCount(trustTree) + 1,
      `${highCount(trustTree)} → ${highCount(trustTreeAfter)}`)
    await page.waitForSelector('.kb-item .kb-badge-cred-high')
    check('v0.38 列表出现可信度徽标',
      (await page.locator('.kb-item .kb-badge-cred-high').first().innerText()).includes('高可信'))
    await shot(page, '82-source-credibility-drawer.png')
    await page.keyboard.press('Escape')
    await page.waitForFunction(() => document.getElementById('kb-drawer')?.classList.contains('bl-hidden'))

    await page.evaluate((path) => window.kbSourcePreview.open({ path, ord: -1, q: '' }), trustPath)
    await waitSourceLoaded()
    const trustPreview = await page.locator('#kb-src-meta').innerText()
    check('v0.38 来源片段显示可信度与适用范围',
      trustPreview.includes('可信度：高') && trustPreview.includes('仅用于 A 股 2026-01 验收'))
    await page.keyboard.press('Escape')
    await page.waitForFunction(() => document.querySelector('.kb-src-layer')?.hidden === true)

    const highChip = page.locator('#kb-credibility .kb-trust-chip[data-credibility="high"]')
    await highChip.click()
    await page.waitForFunction((path) => {
      const items = [...document.querySelectorAll('.kb-item')]
      return items.length > 0 &&
        items.some((item) => item.getAttribute('data-path') === path) &&
        items.every((item) => !!item.querySelector('.kb-badge-cred-high'))
    }, trustPath)
    const trustAsk = await page.evaluate(() => ({
      filters: window.kbAskFilters(),
      labels: window.kbAskFilterLabels(window.kbAskFilters()),
    }))
    check('v0.38 侧栏按可信度筛选并带入问答过滤',
      trustAsk.filters.credibility === 'high' && trustAsk.labels.includes('可信度：高'))
    await shot(page, '83-source-credibility-filter.png')
    await highChip.click()
    await page.waitForFunction(() =>
      !document.querySelector('#kb-credibility .kb-trust-chip[data-credibility="high"]')?.classList.contains('is-on'))
    await api('/api/kb/source-meta', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: trustPath, source_credibility: 'unknown', source_scope: '' }),
    })

    // ---------- v0.40：问答轨迹 / 多轮历史 / 反馈 / 问答卡 / 召回高级 / 编译动作 / 互跳 ----------
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto(PAGE_URL, { waitUntil: 'networkidle' })
    await page.waitForSelector('.kb-item')
    const v040Session = 'verify-v040-session'
    const v040Question = '已归档的验收问题'
    const v040Answer = '已归档的验收回答 [1]。'
    const v040Citation = {
      n: 1,
      kind: 'report',
      title: evidenceDoc.item.title,
      path: evidenceDoc.item.path,
      url: `reports/${evidenceDoc.item.path}`,
      date: evidenceDoc.item.date || '',
      category: evidenceDoc.item.category || '',
      score: 0.91,
      summary: '验收来源摘要',
      block: {
        ord: evidenceDoc.block.ord,
        kind: evidenceDoc.block.kind,
        heading: evidenceDoc.block.heading || '',
        text: evidenceDoc.block.text,
        score: 0.9,
      },
    }
    const v040Assembly = {
      scope: 'reports',
      mode: 'hybrid',
      candidate_total: 12,
      included: 1,
      omitted: 11,
      kinds: { report: 1, article: 0, node: 0 },
      stale: 0,
      filters: {},
    }
    const v040Trace = {
      steps: [
        { label: '问题解析', detail: '范围：仅报告；筛选：无；追问：否' },
        { label: '证据检索', detail: '模式：hybrid；候选：12 条' },
        { label: '证据装配', detail: '纳入 1 条；未纳入 11 条；过期 0 条；来源：报告 1 / Wiki 0 / 图谱 0' },
        { label: '引用校验', detail: '引用编号：[1]；越界：无' },
      ],
      source: 'model',
      citation_check: { cited: [1], invalid: [] },
      empty: false,
      empty_reason: '',
    }
    const v040TurnId = await seedQaTurn({
      session_id: v040Session,
      question: v040Question,
      answer: v040Answer,
      scope: 'reports',
      filters: {},
      citations: [v040Citation],
      assembly: v040Assembly,
      trace: v040Trace,
      citation_check: { cited: [1], invalid: [] },
      model: 'verify-app',
      cached: false,
      cache_kind: '',
    })
    check('v0.40 种入已完成的问答会话', Number.isInteger(v040TurnId) && v040TurnId > 0, `turn=${v040TurnId}`)
    await page.evaluate((sid) => {
      localStorage.setItem('kb:qa-session', sid)
      localStorage.removeItem('kb:qa-thread')
    }, v040Session)
    await page.reload({ waitUntil: 'networkidle' })
    await page.waitForSelector('.kb-item')
    await page.waitForFunction(() => document.querySelectorAll('#kb-ask-result .kb-ask-turn').length >= 1,
      null, { timeout: 12000 })
    const restoredQa = await page.evaluate(() => ({
      turns: document.querySelectorAll('#kb-ask-result .kb-ask-turn').length,
      question: document.querySelector('#kb-ask-result .kb-ask-q-text')?.textContent || '',
      trace: document.querySelector('#kb-ask-result .kb-ask-trace summary')?.textContent || '',
      steps: document.querySelectorAll('#kb-ask-result .kb-ask-trace-step').length,
      feedbackDisabled: [...document.querySelectorAll('#kb-ask-result .kb-ask-fb')].some((node) => node.disabled),
    }))
    check('v0.40 刷新后恢复历史会话与四步检索轨迹',
      restoredQa.turns === 1 && restoredQa.question.includes(v040Question) &&
      restoredQa.trace.includes('检索轨迹') && restoredQa.steps === 4 && !restoredQa.feedbackDisabled,
      JSON.stringify(restoredQa))
    await shot(page, '97-qa-thread-trace.png')
    const localThread = await page.evaluate(() => {
      try { return JSON.parse(window.localStorage.getItem('kb:qa-thread') || 'null') } catch { return null }
    })
    const turnsRoute = '**/api/kb/qa/turns*'
    await page.route(turnsRoute, (route) => route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: false, error: '接口暂不可用' }),
    }))
    await page.reload({ waitUntil: 'networkidle' })
    await page.waitForSelector('.kb-item')
    await page.waitForFunction(() =>
      document.querySelectorAll('#kb-ask-result .kb-ask-turn').length >= 1,
    null, { timeout: 12000 })
    const localRestored = await page.evaluate(() => ({
      turns: document.querySelectorAll('#kb-ask-result .kb-ask-turn').length,
      question: document.querySelector('#kb-ask-result .kb-ask-q-text')?.textContent || '',
      trace: document.querySelector('#kb-ask-result .kb-ask-trace summary')?.textContent || '',
    }))
    await page.unroute(turnsRoute)
    check('v0.40 刷新时先用本地线程缓存恢复（接口无数据时不空白）',
      localThread?.session_id === v040Session && Array.isArray(localThread?.turns) &&
      localThread.turns.length >= 1 && localRestored.turns === 1 &&
      localRestored.question.includes(v040Question) && localRestored.trace.includes('检索轨迹'),
      JSON.stringify({ cached: localThread?.turns?.length, localRestored }))

    const qaUp = page.locator('#kb-ask-result .kb-ask-fb[data-feedback="1"]').first()
    await qaUp.click()
    await page.waitForFunction(() =>
      document.querySelector('#kb-ask-result .kb-ask-fb[data-feedback="1"]')?.classList.contains('is-on'))
    const feedbackSaved = (await api(
      '/api/kb/qa/turns?session_id=' + encodeURIComponent(v040Session)
    )).json?.turns?.[0]?.feedback
    await qaUp.click()
    await page.waitForFunction(() =>
      !document.querySelector('#kb-ask-result .kb-ask-fb[data-feedback="1"]')?.classList.contains('is-on'))
    const feedbackCleared = (await api(
      '/api/kb/qa/turns?session_id=' + encodeURIComponent(v040Session)
    )).json?.turns?.[0]?.feedback
    check('v0.40 回答反馈写入轮次并支持再次点击取消',
      feedbackSaved === 1 && feedbackCleared === 0, `${feedbackSaved}/${feedbackCleared}`)
    const v040Helpers = await page.evaluate(() => ({
      warn: kbAskCitationWarnHtml({
        answer: '结论 [9]',
        citations: [{ n: 1 }],
        citation_check: { cited: [9], invalid: [9] },
      }),
      card: kbAskSourceBadgeHtml({ cached: true, cache_kind: 'qa_card', trace: { source: 'qa_card' } }),
      cache: kbAskSourceBadgeHtml({ cached: true, cache_kind: 'cache', trace: { source: 'cache' } }),
    }))
    check('v0.40 引用越界提示与缓存 / 问答卡命中标记可渲染',
      v040Helpers.warn.includes('没有对应来源') &&
      v040Helpers.card.includes('问答卡命中') && v040Helpers.card.includes('未调用模型') &&
      v040Helpers.cache.includes('缓存命中'), JSON.stringify(v040Helpers))

    // 引用定位只走数据属性：恶意 path 不进入 inline onclick 的 JS 字符串，点击仍能带入 path / ord。
    const citeSafety = await page.evaluate(() => {
      const evilPath = "evil');alert(1)//<x>\"&"
      const evilN = "9'\"<img src=x>"
      const html = kbAskCiteList([{
        n: evilN,
        title: '可疑来源',
        path: evilPath,
        kind: 'report',
        block: { ord: 7 },
      }], true, '当前安全问题')
      const container = document.createElement('div')
      container.innerHTML = html
      document.body.appendChild(container)
      const locate = container.querySelector('.kb-cite-loc')
      const onclick = locate ? (locate.getAttribute('onclick') || '') : ''
      const handlers = [...container.querySelectorAll('[onclick]')]
        .map((el) => el.getAttribute('onclick') || '').join('\n')
      const dataPath = locate ? (locate.getAttribute('data-kb-trace-path') || '') : ''
      const dataOrd = locate ? (locate.getAttribute('data-kb-trace-ord') || '') : ''
      const nText = container.querySelector('.kb-cite-n')?.textContent || ''
      const injectedImg = container.querySelectorAll('img').length
      const handlerHasPath = handlers.includes('evil') || handlers.includes('alert(1)')
      let captured = null
      const original = window.kbTraceOpen
      window.kbTraceOpen = function (path, ord) { captured = { path, ord } }
      try {
        if (locate && !handlerHasPath) locate.click()
      } finally {
        window.kbTraceOpen = original
      }
      container.remove()
      return {
        escapedAttr: html.includes(
          'data-kb-trace-path="evil&#39;);alert(1)//&lt;x&gt;&quot;&amp;"'),
        onclick,
        handlerHasPath,
        dataPathOk: dataPath === evilPath,
        dataOrdOk: dataOrd === '7',
        capturedPathOk: !!captured && captured.path === evilPath,
        capturedOrdOk: !!captured && captured.ord === 7,
        nOk: nText === '[' + evilN + ']',
        injectedImg,
      }
    })
    check('v0.40 引用定位只用数据属性，恶意 path 不进入可执行 onclick 且点击仍可用',
      citeSafety.escapedAttr && !citeSafety.handlerHasPath &&
      citeSafety.onclick === 'kbTraceOpenFromButton(this)' &&
      citeSafety.dataPathOk && citeSafety.dataOrdOk &&
      citeSafety.capturedPathOk && citeSafety.capturedOrdOk &&
      citeSafety.nOk && citeSafety.injectedImg === 0, JSON.stringify(citeSafety))
    const liveTurnHelper = await page.evaluate(() => {
      const savedThread = _kbAskThread.slice()
      try {
        const older = kbAskTurnFromData({
          id: 910001,
          question: '旧轮问题',
          answer: '',
          scope: 'reports',
          pending: true,
          citations: [{ n: 1, title: '来源', path: '20260101/a-share-report.html' }],
        })
        const latest = kbAskTurnFromData({
          id: 910002,
          question: '最新问题',
          answer: '最新完整答案',
          citations: [],
        })
        _kbAskThread = [older, latest]
        kbAskRenderThread()
        older.answer = '旧轮流式片段'
        kbAskUpdateLiveAnswer()
        const turns = document.querySelectorAll('#kb-ask-result .kb-ask-turn')
        return {
          count: turns.length,
          older: turns[0]?.querySelector('.kb-ask-turn-answer')?.textContent || '',
          latest: turns[1]?.querySelector('.kb-ask-answer')?.textContent || '',
        }
      } finally {
        _kbAskThread = savedThread
        kbAskSyncLast()
        kbAskRenderThread()
      }
    })
    check('v0.40 旧轮替换时流式片段也写入对应轮次',
      liveTurnHelper.count === 2 && liveTurnHelper.older.includes('旧轮流式片段') &&
      liveTurnHelper.latest.includes('最新完整答案'),
      JSON.stringify(liveTurnHelper))
    const askMaxLength = await page.locator('#kb-ask-input').getAttribute('maxlength')
    check('v0.40 问答输入限制 2000 字', askMaxLength === '2000', String(askMaxLength))

    await page.click('#kb-ask-save-card')
    await page.waitForFunction(() =>
      (document.getElementById('kb-ask-save-card')?.textContent || '').includes('已存为问答卡'),
    null, { timeout: 5000 })
    const cardSaved = (await api('/api/kb/qa/cards')).json
    check('v0.40 好答案可存为问答卡（FAQ）',
      !!cardSaved && cardSaved.ok === true &&
      (cardSaved.items || []).some((item) => item.question === v040Question) &&
      Number(cardSaved.stats?.faq || 0) >= 1,
      JSON.stringify(cardSaved?.stats))
    await page.click('#kb-more-btn')
    await page.click('#kb-qa-cards-entry')
    await page.waitForSelector('#kb-qa-cards:not(.bl-hidden)')
    await page.waitForFunction((question) =>
      (document.querySelector('#kb-qa-cards-body')?.innerText || '').includes(question),
    v040Question, { timeout: 8000 })
    const cardsText = await page.locator('#kb-qa-cards-body').innerText()
    check('v0.40 问答卡模态列出 FAQ 与缓存统计',
      cardsText.includes(v040Question) && cardsText.includes('FAQ') && cardsText.includes('缓存'))
    await shot(page, '98-qa-cards-v040.png')
    await page.locator('#kb-qa-cards-body .kb-qa-item-actions button').first().click()
    await page.waitForFunction(() =>
      (document.querySelector('#kb-qa-cards-body')?.innerText || '').includes('还没有问答卡'),
    null, { timeout: 8000 })
    check('v0.40 问答卡可删除',
      (await page.locator('#kb-qa-cards-body').innerText()).includes('还没有问答卡'))
    await page.click('#kb-qa-cards .kb-ask-foot .kb-btn-primary')
    await page.waitForFunction(() => document.getElementById('kb-qa-cards')?.classList.contains('bl-hidden'))

    await page.click('#kb-ask-history')
    await page.waitForSelector('#kb-qa-history:not(.bl-hidden)')
    await page.waitForFunction(() =>
      document.querySelectorAll('#kb-qa-history-body .kb-qa-session').length >= 1,
    null, { timeout: 8000 })
    const historyText = await page.locator('#kb-qa-history-body').innerText()
    check('v0.40 对话历史模态列出当前会话',
      historyText.includes(v040Question) || historyText.includes(v040Question.slice(0, 12)))
    await shot(page, '99-qa-history-v040.png')
    await page.locator('#kb-qa-history-body .kb-qa-session').first().click()
    await page.waitForFunction(() => document.getElementById('kb-qa-history')?.classList.contains('bl-hidden'),
      null, { timeout: 8000 })
    check('v0.40 可从对话历史恢复整段线程',
      (await page.locator('#kb-ask-result .kb-ask-turn').count()) >= 1)

    // 多轮追问 + 无答案出口（模型/SSE 用 mock，因为测试后端不接模型）
    const v040AskBodies = []
    let v040MockMode = 'answer'
    let v040MockIdSeq = 900000
    const askStreamV040 = '**/api/kb/ask/stream*'
    await page.route(askStreamV040, async (route) => {
      if (route.request().method() !== 'POST') return route.continue()
      const body = JSON.parse(route.request().postData() || '{}')
      v040AskBodies.push(body)
      const mockTurnId = Number.isInteger(body.replace_turn_id) ? body.replace_turn_id : ++v040MockIdSeq
      const assembly = { ...v040Assembly, scope: body.scope || 'all' }
      let sse
      if (v040MockMode === 'empty') {
        sse = `event: empty\ndata: ${JSON.stringify({
          answer: '证据不足，没有生成结论。',
          assembly,
          citation_check: { cited: [], invalid: [] },
          trace: {
            steps: [
              { label: '问题解析', detail: '范围：全部知识；筛选：无；追问：是' },
              { label: '证据检索', detail: '未命中候选' },
              { label: '证据装配', detail: '纳入 0 条' },
              { label: '引用校验', detail: '证据不足，未生成结论' },
            ],
            source: 'empty',
            citation_check: { cited: [], invalid: [] },
            empty: true,
            empty_reason: 'no_evidence',
          },
          empty_reason: 'no_evidence',
          turn_id: mockTurnId,
          session_id: body.session_id || '',
        })}\n\n`
      } else {
        const answer = '追问回答：这条线索来自同一块原文 [1]。'
        sse = [
          `event: citations\ndata: ${JSON.stringify({
            citations: [v040Citation],
            related: [],
            mode: 'hybrid',
            assembly,
            model: 'verify-app',
            trace: { steps: v040Trace.steps.slice(0, 3), source: 'model', empty: false },
            cached: false,
            cache_kind: '',
          })}\n\n`,
          `event: delta\ndata: ${JSON.stringify({ text: answer })}\n\n`,
          `event: done\ndata: ${JSON.stringify({
            answer,
            model: 'verify-app',
            citation_check: { cited: [1], invalid: [] },
            trace: v040Trace,
            turn_id: mockTurnId,
            cached: false,
            cache_kind: '',
            session_id: body.session_id || '',
          })}\n\n`,
        ].join('')
      }
      await route.fulfill({
        status: 200,
        headers: { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-cache' },
        body: sse,
      })
    })
    await page.fill('#kb-ask-input', '追问：这些来源足够吗？')
    await page.click('#kb-ask-submit')
    await page.waitForFunction(() =>
      document.querySelectorAll('#kb-ask-result .kb-ask-turn').length === 2 &&
      !document.getElementById('kb-ask-submit')?.disabled &&
      document.querySelectorAll('#kb-ask-result .kb-ask-turn-latest .kb-ask-trace-step').length >= 3,
    null, { timeout: 12000 })
    const multiTurn = {
      body: v040AskBodies[0] || {},
      turns: await page.locator('#kb-ask-result .kb-ask-turn').count(),
      latest: await page.locator('#kb-ask-result .kb-ask-turn-latest').innerText(),
      latestId: await page.locator('#kb-ask-result .kb-ask-turn-latest').getAttribute('data-turn-id'),
    }
    check('v0.40 追问请求携带会话 id 并渲染多轮线程',
      multiTurn.body.session_id === v040Session && multiTurn.body.refresh === false &&
      !Object.prototype.hasOwnProperty.call(multiTurn.body, 'replace_turn_id') &&
      !!multiTurn.latestId &&
      multiTurn.turns === 2 && multiTurn.latest.includes('追问回答'), JSON.stringify({
        session: multiTurn.body.session_id,
        refresh: multiTurn.body.refresh,
        turns: multiTurn.turns,
      }))
    check('v0.40 多轮回答也显示检索轨迹',
      multiTurn.latest.includes('检索轨迹') && multiTurn.latest.includes('模型作答'))
    await shot(page, '100-qa-multiturn-v040.png')

    // 重新生成：被替换轮已有 id 时携带 replace_turn_id，且成功 done 的同一 id 落回本地。
    const retryRequestPromise = page.waitForRequest((request) =>
      request.method() === 'POST' && request.url().includes('/api/kb/ask/stream'))
    await page.click('#kb-ask-retry')
    const retryRequest = await retryRequestPromise
    await page.waitForFunction((id) => {
      const latest = document.querySelector('#kb-ask-result .kb-ask-turn-latest')
      const submit = document.getElementById('kb-ask-submit')
      return document.querySelectorAll('#kb-ask-result .kb-ask-turn').length === 2 &&
        !submit?.disabled && submit?.textContent === '提问' &&
        latest?.getAttribute('data-turn-id') === id &&
        (latest?.innerText || '').includes('追问回答')
    }, String(multiTurn.latestId), { timeout: 12000 })
    const retryBody = JSON.parse(retryRequest.postData() || '{}')
    const retryState = await page.evaluate(() => ({
      turns: document.querySelectorAll('#kb-ask-result .kb-ask-turn').length,
      latestId: document.querySelector('#kb-ask-result .kb-ask-turn-latest')?.getAttribute('data-turn-id') || '',
      latest: document.querySelector('#kb-ask-result .kb-ask-turn-latest')?.innerText || '',
    }))
    check('v0.40 重新生成携带 replace_turn_id 并把同一 id 落回本地轮次',
      retryBody.refresh === true &&
      Number.isInteger(retryBody.replace_turn_id) &&
      retryBody.replace_turn_id === Number(multiTurn.latestId) &&
      retryState.turns === 2 && retryState.latestId === String(multiTurn.latestId) &&
      retryState.latest.includes('追问回答'),
      JSON.stringify({ sent: retryBody.replace_turn_id, before: multiTurn.latestId, after: retryState.latestId }))

    // 较早的空证据轮（scope=reports）后面再有一轮，用于验证旧卡片出口仍作用于旧轮。
    await page.selectOption('#kb-ask-scope', 'reports')
    v040MockMode = 'empty'
    await page.fill('#kb-ask-input', '没有依据的追问')
    await page.click('#kb-ask-submit')
    await page.waitForSelector('#kb-ask-result .kb-ask-empty', { timeout: 12000 })
    await page.waitForFunction(() =>
      !document.getElementById('kb-ask-submit')?.disabled && document.querySelectorAll('#kb-ask-result .kb-ask-turn').length === 3,
    null, { timeout: 12000 })
    const emptyUi = {
      exits: await page.locator('#kb-ask-result .kb-ask-empty .kb-ask-exits button').count(),
      title: await page.locator('#kb-ask-result .kb-ask-empty').innerText(),
      trace: await page.locator('#kb-ask-result .kb-ask-turn-latest .kb-ask-trace summary').innerText(),
      actions: await page.locator('#kb-ask-result .kb-ask-turn-latest .kb-ask-actions button').allInnerTexts(),
      turnId: await page.locator('#kb-ask-result .kb-ask-turn-latest').getAttribute('data-turn-id'),
    }
    const emptyRequest = v040AskBodies[v040AskBodies.length - 1] || {}
    check('v0.40 无证据回答显示重新检索出口',
      emptyUi.exits === 3 && emptyUi.title.includes('扩大范围') && emptyUi.title.includes('去召回测试') &&
      v040AskBodies.length === 3 && emptyRequest.question === '没有依据的追问' &&
      emptyRequest.session_id === v040Session && emptyRequest.scope === 'reports' &&
      emptyRequest.replace_turn_id === undefined && Number(emptyUi.turnId) > 0,
      emptyUi.title.slice(0, 80))
    const v040EmptyTurnId = Number(emptyUi.turnId)
    const emptyTraceHelpers = await page.evaluate(() => ({
      flag: kbAskTraceHtml({ trace: { steps: [], source: 'model', empty: true } }),
      source: kbAskTraceHtml({ trace: { steps: [], source: 'empty', empty: false } }),
    }))
    const emptyActions = emptyUi.actions.map((text) => text.trim())
    check('v0.40 无证据轮隐藏保存入口、保留重试并标注证据不足',
      emptyUi.trace.includes('证据不足') && !emptyUi.trace.includes('模型作答') &&
      emptyActions.includes('重新生成') && emptyActions.includes('复制入输入') &&
      !emptyActions.some((text) => text.includes('存为 Wiki') || text.includes('存为问答卡')) &&
      !emptyActions.some((text) => text.includes('复制答案')) &&
      emptyTraceHelpers.flag.includes('证据不足') && !emptyTraceHelpers.flag.includes('模型作答') &&
      emptyTraceHelpers.source.includes('证据不足') && !emptyTraceHelpers.source.includes('模型作答'),
      JSON.stringify({ trace: emptyUi.trace, actions: emptyActions, helpers: emptyTraceHelpers }))
    const saveGuards = await page.evaluate(async () => {
      const calls = []
      const original = window.showToast
      window.showToast = function (msg) { calls.push(String(msg || '')) }
      try {
        await kbAskSaveWikiTurn({ question: '空答案', answer: '', empty: false, error: '' }, null)
        await kbAskSaveCardTurn({ question: '空答案', answer: '   ', empty: false, error: '' }, null)
        await kbAskSaveCardTurn({ question: '空证据', answer: '证据不足，未生成结论。', empty: true, error: '' }, null)
        await kbAskSaveWikiTurn({ question: '出错轮', answer: '部分内容', empty: false, error: '回答失败' }, null)
      } finally {
        window.showToast = original
      }
      return calls
    })
    check('v0.40 保存 Wiki / 问答卡函数拒绝空答案与无证据轮',
      saveGuards.length === 4 && saveGuards.every((msg) => msg.includes('还没有可保存')),
      JSON.stringify(saveGuards))
    await page.locator('#kb-ask-result .kb-ask-empty button', { hasText: '去召回测试' }).click()
    await page.waitForSelector('#kb-recall:not(.bl-hidden)')
    check('v0.40 无证据出口能带着原问题打开召回测试',
      (await page.locator('#kb-recall-q').inputValue()) === '没有依据的追问')
    await page.click('#kb-recall .kb-ask-foot .kb-btn-primary')
    await page.waitForFunction(() => document.getElementById('kb-recall')?.classList.contains('bl-hidden'))

    await page.selectOption('#kb-ask-scope', 'all')
    v040MockMode = 'answer'
    const v040LatestQuestion = '空态之外的最新追问'
    await page.fill('#kb-ask-input', v040LatestQuestion)
    await page.click('#kb-ask-submit')
    await page.waitForFunction((question) => {
      const latest = document.querySelector('#kb-ask-result .kb-ask-turn-latest')
      const submit = document.getElementById('kb-ask-submit')
      return document.querySelectorAll('#kb-ask-result .kb-ask-turn').length === 4 &&
        !submit?.disabled && (latest?.querySelector('.kb-ask-q-text')?.textContent || '') === question
    }, v040LatestQuestion, { timeout: 12000 })
    const oldEmptyTurn = page.locator('#kb-ask-result .kb-ask-turn', { hasText: '没有依据的追问' })
    await oldEmptyTurn.locator('.kb-ask-empty button', { hasText: '去召回测试' }).click()
    await page.waitForSelector('#kb-recall:not(.bl-hidden)')
    const oldRecallValue = await page.locator('#kb-recall-q').inputValue()
    await page.click('#kb-recall .kb-ask-foot .kb-btn-primary')
    await page.waitForFunction(() => document.getElementById('kb-recall')?.classList.contains('bl-hidden'))
    // 旧轮替换用分块 SSE：在 done 之前先看到旧轮自己的答案容器更新，避免只有 helper 级验证。
    await page.evaluate(({ citation, trace, assembly, turnId }) => {
      window.__kbStreamProbe = { bodies: [], restore: null }
      const originalFetch = window.fetch.bind(window)
      window.__kbStreamProbe.restore = () => { window.fetch = originalFetch }
      const encoder = new TextEncoder()
      const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
      const event = (name, payload) => `event: ${name}\ndata: ${JSON.stringify(payload)}\n\n`
      window.fetch = async function (input, init) {
        const rawUrl = typeof input === 'string' ? input : (input && input.url) || ''
        let pathname = rawUrl
        try { pathname = new URL(rawUrl, window.location.href).pathname } catch (error) { /* 保留原值 */ }
        if (pathname.endsWith('/api/kb/ask/stream') && init && init.method === 'POST') {
          const bodyText = String(init.body || '{}')
          window.__kbStreamProbe.bodies.push(bodyText)
          const body = JSON.parse(bodyText)
          const stream = new ReadableStream({
            async start(controller) {
              controller.enqueue(encoder.encode(event('citations', {
                citations: [citation],
                related: [],
                mode: 'hybrid',
                assembly,
                model: 'verify-app',
                trace: { ...trace, steps: trace.steps.slice(0, 3) },
                cached: false,
                cache_kind: '',
              })))
              await wait(150)
              controller.enqueue(encoder.encode(event('delta', { text: '追问回答：旧轮流式' })))
              await wait(900)
              controller.enqueue(encoder.encode(event('delta', { text: '更新完成 [1]。' })))
              await wait(100)
              controller.enqueue(encoder.encode(event('done', {
                answer: '追问回答：旧轮流式更新完成 [1]。',
                model: 'verify-app',
                citation_check: { cited: [1], invalid: [] },
                trace,
                turn_id: turnId,
                cached: false,
                cache_kind: '',
                session_id: body.session_id || '',
              })))
              controller.close()
            },
          })
          return new Response(stream, {
            status: 200,
            headers: { 'content-type': 'text/event-stream; charset=utf-8', 'cache-control': 'no-cache' },
          })
        }
        return originalFetch(input, init)
      }
    }, { citation: v040Citation, trace: v040Trace, assembly: { ...v040Assembly, scope: 'all' }, turnId: v040EmptyTurnId })
    let oldExpandBody = {}
    let oldExitState = {}
    let oldTurnMid = {}
    try {
      await oldEmptyTurn.locator('.kb-ask-empty button', { hasText: '扩大范围' }).click()
      const midHandle = await page.waitForFunction(() => {
        const turns = [...document.querySelectorAll('#kb-ask-result .kb-ask-turn')]
        const target = turns.find((turn) =>
          (turn.querySelector('.kb-ask-q-text')?.textContent || '') === '没有依据的追问')
        const submit = document.getElementById('kb-ask-submit')
        if (!target || !submit?.disabled) return false
        const answer = target.querySelector('.kb-ask-turn-answer')
        const text = answer?.textContent || ''
        if (!text.includes('旧轮流式')) return false
        const latest = document.querySelector('#kb-ask-result .kb-ask-turn-latest')
        return {
          answer: text,
          submit: submit.textContent || '',
          latestQuestion: latest?.querySelector('.kb-ask-q-text')?.textContent || '',
          latestText: latest?.innerText || '',
        }
      }, null, { timeout: 8000 })
      oldTurnMid = await midHandle.jsonValue()
      await page.waitForFunction((oldId) => {
        const turns = [...document.querySelectorAll('#kb-ask-result .kb-ask-turn')]
        const submit = document.getElementById('kb-ask-submit')
        if (turns.length !== 4 || submit?.disabled) return false
        const target = turns.find((turn) =>
          (turn.querySelector('.kb-ask-q-text')?.textContent || '') === '没有依据的追问')
        return !!target && target.getAttribute('data-turn-id') === oldId &&
          (target.innerText || '').includes('全部知识') &&
          (target.innerText || '').includes('旧轮流式更新完成')
      }, String(v040EmptyTurnId), { timeout: 12000 })
      const captured = await page.evaluate(() => window.__kbStreamProbe.bodies.slice())
      oldExpandBody = JSON.parse(captured[captured.length - 1] || '{}')
      oldExitState = await page.evaluate((latestQuestion) => {
        const turns = [...document.querySelectorAll('#kb-ask-result .kb-ask-turn')]
        const oldTurn = turns.find((turn) =>
          (turn.querySelector('.kb-ask-q-text')?.textContent || '') === '没有依据的追问')
        const latest = document.querySelector('#kb-ask-result .kb-ask-turn-latest')
        return {
          oldId: oldTurn?.getAttribute('data-turn-id') || '',
          oldText: oldTurn?.innerText || '',
          latestQuestion: latest?.querySelector('.kb-ask-q-text')?.textContent || '',
          latestHasEmpty: !!latest?.querySelector('.kb-ask-empty'),
        }
      }, v040LatestQuestion)
    } finally {
      await page.evaluate(() => {
        if (window.__kbStreamProbe && typeof window.__kbStreamProbe.restore === 'function') {
          window.__kbStreamProbe.restore()
        }
        delete window.__kbStreamProbe
      }).catch(() => {})
    }
    check('v0.40 旧轮替换在分块 SSE 中先写回旧轮片段',
      oldTurnMid.answer?.includes('旧轮流式') && oldTurnMid.submit?.includes('生成中') &&
      oldTurnMid.latestQuestion === v040LatestQuestion &&
      !oldTurnMid.latestText.includes('旧轮流式'),
      JSON.stringify(oldTurnMid))
    check('v0.40 旧空态卡片出口作用于旧问题而非最新问题',
      oldRecallValue === '没有依据的追问' &&
      oldExpandBody.question === '没有依据的追问' &&
      oldExpandBody.scope === 'all' && oldExpandBody.refresh === true &&
      oldExpandBody.replace_turn_id === v040EmptyTurnId &&
      oldExitState.oldId === String(v040EmptyTurnId) &&
      oldExitState.oldText.includes('全部知识') && oldExitState.oldText.includes('追问回答') &&
      oldExitState.latestQuestion === v040LatestQuestion && !oldExitState.latestHasEmpty,
      JSON.stringify({
        oldRecallValue,
        sent: {
          question: oldExpandBody.question, scope: oldExpandBody.scope,
          replace_turn_id: oldExpandBody.replace_turn_id,
        },
        state: oldExitState,
      }))
    await page.click('#kb-more-btn')
    await page.click('#kb-recall-entry')
    await page.waitForSelector('#kb-recall:not(.bl-hidden)')
    await page.unroute(askStreamV040)

    // 召回：范围 / 权重 / 阈值 / 历史 / 评测题 / 评测
    await page.fill('#kb-recall-q', '市场')
    await page.selectOption('#kb-recall-mode', 'lexical')
    await page.selectOption('#kb-recall-limit', '4')
    await page.locator('#kb-recall-advanced summary').click()
    await page.selectOption('#kb-recall-scope', 'reports')
    await page.fill('#kb-recall-sem-weight', '0.5')
    await page.fill('#kb-recall-min-score', '0')
    await page.fill('#kb-recall-expected', '市场')
    const recallReq = page.waitForRequest((request) =>
      request.method() === 'GET' && request.url().includes('/api/kb/recall?'))
    await page.click('#kb-recall-run')
    const recallRequest = await recallReq
    await page.waitForSelector('#kb-recall-body .kb-recall-item', { timeout: 10000 })
    await page.waitForFunction(() => (document.getElementById('kb-recall-hint')?.textContent || '').includes('返回'),
      null, { timeout: 5000 })
    const recallUrl = recallRequest.url()
    const recallHint = await page.locator('#kb-recall-hint').innerText()
    check('v0.40 召回测试传范围/权重/最低分并回显',
      recallUrl.includes('scope=reports') && recallUrl.includes('semantic_weight=0.5') &&
      recallUrl.includes('min_score=0') && recallHint.includes('范围 仅报告') &&
      recallHint.includes('权重 0.50') && recallHint.includes('最低分 0.00'), recallHint.slice(0, 120))
    await shot(page, '101-recall-advanced-v040.png')
    await page.click('#kb-recall-history-toggle')
    await page.waitForSelector('#kb-recall-history-panel .kb-recall-hist', { timeout: 8000 })
    check('v0.40 最近召回测试记录可查',
      (await page.locator('#kb-recall-history-panel').innerText()).includes('市场'))
    await page.click('#kb-recall-save-case')
    await page.waitForSelector('#kb-recall-cases-panel .kb-recall-case', { timeout: 8000 })
    const caseText = await page.locator('#kb-recall-cases-panel').innerText()
    check('v0.40 可把当前查询保存为评测题',
      caseText.includes('预期：市场') && caseText.includes('模式 词法检索'))
    const evalResultsBefore = await page.locator('#kb-recall-cases-panel .kb-recall-case-result').count()
    await page.click('#kb-recall-eval')
    await page.waitForSelector('#kb-recall-cases-panel .kb-recall-case-result', { timeout: 12000 })
    const evalText = await page.locator('#kb-recall-cases-panel').innerText()
    const evalBadge = page.locator('#kb-recall-cases-panel .kb-recall-case-result .kb-recall-case-badge').first()
    const evalBadgeText = (await evalBadge.count()) ? (await evalBadge.innerText()).trim() : ''
    const evalBadgePass = (await evalBadge.count())
      ? await evalBadge.evaluate((el) => el.classList.contains('is-pass'))
      : false
    check('v0.40 评测题逐题结果标出通过状态（不靠静态说明文字）',
      evalResultsBefore === 0 &&
      evalText.includes('评测完成') && evalText.includes('已标注') &&
      evalText.includes('预期：市场') &&
      evalBadgeText === '通过' && evalBadgePass,
      `badge=${evalBadgeText} pass=${evalBadgePass} before=${evalResultsBefore}`)
    const clearRecall = page.waitForResponse((response) =>
      response.request().method() === 'DELETE' && response.url().includes('/api/kb/recall/history'))
    await page.click('#kb-recall-clear-history')
    await clearRecall
    await page.waitForTimeout(100)
    const recallHistoryAfter = (await api('/api/kb/recall/history')).json?.items || []
    check('v0.40 可清空召回历史', recallHistoryAfter.length === 0)
    await page.click('#kb-recall .kb-ask-foot .kb-btn-primary')
    await page.waitForFunction(() => document.getElementById('kb-recall')?.classList.contains('bl-hidden'))

    // 编译工作台：无模型环境下仅补块索引可点
    await page.click('#kb-more-btn')
    await page.click('#kb-compile-entry')
    await page.waitForSelector('#kb-compile-status:not(.bl-hidden)')
    await page.waitForFunction(() => document.querySelectorAll('#kb-compile-body .kb-ops-card').length === 4,
      null, { timeout: 10000 })
    const actionCount = await page.locator('#kb-compile-status [data-compile-action]').count()
    const wikiDisabled = await page.locator('#kb-compile-act-wiki').isDisabled()
    const compileNote = await page.locator('#kb-compile-actions-note').innerText()
    check('v0.40 编译状态提供真实动作且 AI 未配置时禁用 Wiki 动作',
      actionCount === 5 && wikiDisabled && compileNote.includes('AI 桥未配置'), `${actionCount} / ${compileNote}`)
    const compileRequest = page.waitForRequest((request) =>
      request.method() === 'POST' && request.url().includes('/api/kb/compile/run'))
    await page.click('#kb-compile-act-blocks')
    await compileRequest
    await page.waitForFunction(() => {
      const box = document.getElementById('kb-compile-result')
      return box && box.classList.contains('is-ok') &&
        (box.textContent || '').includes('补块索引')
    }, null, { timeout: 15000 })
    await page.waitForFunction(() =>
      (document.getElementById('kb-compile-recent')?.innerText || '').includes('补块索引'),
    null, { timeout: 10000 })
    check('v0.40 编译动作执行后有结果并写入最近编译操作',
      (await page.locator('#kb-compile-result').innerText()).includes('补块索引') &&
      (await page.locator('#kb-compile-recent').innerText()).includes('补块索引'))
    await shot(page, '102-compile-actions-v040.png')
    await page.click('#kb-compile-status .kb-ask-foot .kb-btn-primary')
    await page.waitForFunction(() => document.getElementById('kb-compile-status')?.classList.contains('bl-hidden'))

    // 图谱 node 深链 + 节点面板「用图谱提问」+ Wiki「查看关联图谱」
    const graphNodes = (await api('/api/graph/nodes?limit=1')).json?.items || []
    const graphNode = graphNodes[0]
    check('v0.40 验收图谱节点可用', !!graphNode?.slug, graphNode?.slug || 'empty')
    if (graphNode) {
      const graphWikiSeed = await seedArticles([{
        slug: 'topic-graph-link-v40',
        title: graphNode.title,
        overview: '用于验证 Wiki 到图谱的关联跳转。',
        body: `# ${graphNode.title}\n\n## 关联\n\n这是一篇关联验收词条。\n`,
        sources: [],
      }])
      check('v0.40 种入可匹配图谱节点的 Wiki 词条', graphWikiSeed)
      await page.goto(ORIGIN + '/wiki/topic-graph-link-v40', { waitUntil: 'networkidle' })
      await page.waitForSelector('.wiki-reader')
      const graphLink = page.locator('.wiki-reader-head .actions a', { hasText: '查看关联图谱' }).first()
      const graphHref = (await graphLink.count()) ? await graphLink.getAttribute('href') : ''
      check('v0.40 Wiki 词条头按 subject 匹配并展示关联图谱链接',
        !!graphHref && graphHref.includes('/graph/?node='), graphHref)
      if (graphHref) {
        await graphLink.click()
        await page.waitForURL((url) => url.pathname.endsWith('/graph/') && !!url.searchParams.get('node'),
          { timeout: 15000 })
        await page.waitForSelector('#kb-panel [data-graph-ask]', { timeout: 15000 })
        const graphPanel = await page.locator('#kb-panel').innerText()
        check('v0.40 图谱 node 深链自动选中节点并显示用图谱提问',
          graphPanel.includes(graphNode.title) && graphPanel.includes('用图谱提问'), graphPanel.slice(0, 100))
        await shot(page, '103-graph-node-v040.png')
        await page.click('#kb-panel [data-graph-ask]')
        await page.waitForURL((url) => !!url.searchParams.get('ask') && url.searchParams.get('scope') === 'graph',
          { timeout: 15000 })
        await page.waitForSelector('#kb-ask-input')
        await page.waitForFunction(() => document.getElementById('kb-ask-scope')?.value === 'graph')
        const graphAskInput = await page.locator('#kb-ask-input').inputValue()
        check('v0.40 图谱节点提问跳主面板并带入 scope=graph',
          graphAskInput.includes(graphNode.title) && graphAskInput.includes('相关事实与来源'),
          graphAskInput.slice(0, 80))
      }
    }
    await page.goto(PAGE_URL, { waitUntil: 'networkidle' })
    await page.waitForSelector('.kb-item')
    if (graphNode) {
      // 真实 iframe 链路：主页面点侧栏 Wiki → 嵌入词条 → 词条头关联图谱 → 用图谱提问。
      // 不再手动派发桥接消息：桥接必须由 iframe 内真实点击触发。
      await page.click('#kb-wiki-entry')
      await page.waitForSelector('#kb-explore-view:not(.bl-hidden)')
      const exploreHandle = await page.waitForSelector('#kb-explore-frame')
      const exploreFrame = await exploreHandle.contentFrame()
      await exploreFrame.waitForSelector('a[href*="topic-graph-link-v40"]', { timeout: 15000 })
      const wikiEntryLink = exploreFrame.locator('.wiki-item .wi-title a[href*="topic-graph-link-v40"]').first()
      const wikiEntryHref = await wikiEntryLink.getAttribute('href')
      await wikiEntryLink.click()
      // 嵌入首页自带一篇默认阅读器；点词条后必须等到真的导航到目标词条再断言。
      await exploreFrame.waitForFunction(() =>
        location.pathname.includes('/wiki/topic-graph-link-v40') &&
        new URLSearchParams(location.search).get('embed') === '1',
      null, { timeout: 15000 })
      await exploreFrame.waitForFunction((title) =>
        document.querySelector('.wiki-reader-head h1')?.textContent === title,
      graphNode.title, { timeout: 15000 })
      const embedArticle = await exploreFrame.evaluate(() => ({
        url: location.href,
        embedded: document.documentElement.classList.contains('vk-embedded'),
        title: document.querySelector('.wiki-reader-head h1')?.textContent || '',
      }))
      check('v0.40 嵌入 Wiki 内真实点击词条进入阅读器',
        (wikiEntryHref || '').includes('topic-graph-link-v40') &&
        embedArticle.url.includes('/wiki/topic-graph-link-v40') &&
        embedArticle.url.includes('embed=1') &&
        embedArticle.embedded && embedArticle.title === graphNode.title,
        JSON.stringify({ href: wikiEntryHref, ...embedArticle }))

      const embedGraphLink = exploreFrame.locator('.wiki-reader-head .actions a', {
        hasText: '查看关联图谱',
      }).first()
      const embedGraphHrefBefore = (await embedGraphLink.count())
        ? await embedGraphLink.getAttribute('href') : ''
      // 嵌入页脚本在点击时给链接补 embed=1；先用阻止默认跳转的探针读出「实际点击的 href」。
      const embedGraphHref = await exploreFrame.evaluate(() => {
        const link = [...document.querySelectorAll('.wiki-reader-head .actions a')]
          .find((item) => (item.textContent || '').includes('查看关联图谱'))
        if (!link) return ''
        let seen = ''
        const probe = (event) => {
          seen = link.getAttribute('href') || ''
          event.preventDefault()
          event.stopImmediatePropagation()
        }
        document.addEventListener('click', probe, true)
        try { link.click() } finally { document.removeEventListener('click', probe, true) }
        return seen
      })
      const embedGraphHrefBeforeNode = (() => {
        try { return new URL(embedGraphHrefBefore, ORIGIN).searchParams.get('node') || '' } catch { return '' }
      })()
      const embedGraphHrefNode = (() => {
        try { return new URL(embedGraphHref, ORIGIN).searchParams.get('node') || '' } catch { return '' }
      })()
      check('v0.40 嵌入 Wiki 词条头的关联图谱链接带 node 与 embed=1',
        !!embedGraphHrefBefore && embedGraphHrefBefore.includes('/graph/?node=') &&
        embedGraphHrefBeforeNode === graphNode.slug &&
        embedGraphHref.includes('/graph/?node=') && embedGraphHref.includes('embed=1') &&
        embedGraphHrefNode === graphNode.slug,
        `${embedGraphHrefBefore} -> ${embedGraphHref}`)
      await embedGraphLink.click()
      await exploreFrame.waitForSelector('#kb-panel [data-graph-ask]', { timeout: 15000 })
      const embedGraph = await exploreFrame.evaluate(() => ({
        url: location.href,
        embedded: document.documentElement.classList.contains('vk-embedded'),
        panel: document.getElementById('kb-panel')?.innerText || '',
      }))
      check('v0.40 嵌入 Wiki 真实跳转到图谱并选中节点',
        (() => {
          try {
            const url = new URL(embedGraph.url)
            return url.pathname.endsWith('/graph/') && url.searchParams.get('embed') === '1' &&
              url.searchParams.get('node') === graphNode.slug
          } catch (error) { return false }
        })() &&
        embedGraph.url.includes('embed=1') && embedGraph.embedded &&
        embedGraph.panel.includes('用图谱提问'), JSON.stringify({
          url: embedGraph.url,
          embedded: embedGraph.embedded,
          panel: embedGraph.panel.slice(0, 80),
        }))
      await exploreFrame.locator('#kb-panel [data-graph-ask]').click()
      await page.waitForFunction((title) => {
        const input = document.getElementById('kb-ask-input')
        const scope = document.getElementById('kb-ask-scope')
        return !!input && input.value.includes(title) && scope?.value === 'graph'
      }, graphNode.title, { timeout: 8000 })
      const bridgeState = await page.evaluate(() => ({
        input: document.getElementById('kb-ask-input')?.value || '',
        scope: document.getElementById('kb-ask-scope')?.value || '',
        askVisible: !!document.getElementById('kb-ask') &&
          !document.getElementById('kb-ask').classList.contains('bl-hidden'),
        exploreHidden: !!document.getElementById('kb-explore-view')?.classList.contains('bl-hidden'),
      }))
      check('v0.40 嵌入图谱用图谱提问经真实点击带入主面板问答（scope=graph）',
        bridgeState.input.includes(graphNode.title) &&
        bridgeState.input.includes('相关事实与来源') &&
        bridgeState.scope === 'graph' && bridgeState.askVisible,
        JSON.stringify({ ...bridgeState, input: bridgeState.input.slice(0, 80) }))
    }
    await page.goto(PAGE_URL, { waitUntil: 'networkidle' })
    await page.waitForSelector('.kb-item')

    // 扩展审计：问答反馈 / 问答卡 / 召回 / 评测 / 编译
    await page.click('#kb-more-btn')
    await page.click('#kb-audit-entry')
    await page.waitForSelector('#kb-audit:not(.bl-hidden)')
    await page.waitForFunction(() => document.querySelectorAll('#kb-audit-body .kb-audit-row').length >= 1,
      null, { timeout: 10000 })
    const auditV040 = await page.locator('#kb-audit').innerText()
    check('v0.40 操作记录覆盖问答、问答卡、召回与编译',
      ['回答反馈', '问答卡', '召回测试', '编译操作'].every((label) => auditV040.includes(label)),
      auditV040.replace(/\s+/g, ' ').slice(0, 160))
    await shot(page, '104-audit-v040.png')
    await page.click('#kb-audit .kb-ask-foot .kb-btn-primary')
    await page.waitForFunction(() => document.getElementById('kb-audit')?.classList.contains('bl-hidden'))

    // 移动端：线程 / 轨迹与召回高级区不横向溢出
    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto(PAGE_URL, { waitUntil: 'networkidle' })
    await page.waitForSelector('.kb-item')
    await page.evaluate(() => window.kbAskOpen())
    await page.waitForFunction(() => document.querySelectorAll('#kb-ask-result .kb-ask-turn').length >= 1,
      null, { timeout: 10000 })
    await page.locator('#kb-ask-result .kb-ask-trace summary').first().click()
    const mobileThread = await page.evaluate(() => {
      const rail = document.getElementById('kb-ask')
      const result = document.getElementById('kb-ask-result')
      const rr = rail ? rail.getBoundingClientRect() : null
      const br = result ? result.getBoundingClientRect() : null
      return {
        vw: window.innerWidth,
        overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        railRight: rr ? Math.round(rr.right) : 0,
        resultRight: br ? Math.round(br.right) : 0,
      }
    })
    check('v0.40 移动端问答线程与轨迹无横向溢出',
      mobileThread.overflow <= 0 && mobileThread.railRight <= mobileThread.vw + 1 &&
      mobileThread.resultRight <= mobileThread.vw + 1, JSON.stringify(mobileThread))
    await shot(page, '105-qa-mobile-v040.png')
    await page.evaluate(() => { window.kbAskClose(); window.kbRecallOpen('市场') })
    await page.waitForSelector('#kb-recall:not(.bl-hidden)')
    await page.locator('#kb-recall-advanced summary').click()
    const mobileRecallV040 = await page.evaluate(() => {
      const modal = document.getElementById('kb-recall')
      const tools = modal ? modal.querySelector('.kb-recall-tools') : null
      const mr = modal ? modal.getBoundingClientRect() : null
      const tr = tools ? tools.getBoundingClientRect() : null
      return {
        vw: window.innerWidth,
        overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        modalRight: mr ? Math.round(mr.right) : 0,
        toolsRight: tr ? Math.round(tr.right) : 0,
      }
    })
    check('v0.40 移动端召回高级区不横向溢出',
      mobileRecallV040.overflow <= 0 && mobileRecallV040.modalRight <= mobileRecallV040.vw + 1 &&
      mobileRecallV040.toolsRight <= mobileRecallV040.vw + 1, JSON.stringify(mobileRecallV040))
    await shot(page, '106-recall-mobile-v040.png')
    await page.keyboard.press('Escape')
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto(PAGE_URL, { waitUntil: 'networkidle' })
    await page.waitForSelector('.kb-item')

    // ---------- P15 v0.36.2：全站文字链接 hover 不加下划线 ----------
    const underlineViolations = []
    const hoverUnderline = async (label, selector) => {
      const target = page.locator(selector).first()
      if (!(await target.count()) || !(await target.isVisible())) {
        underlineViolations.push(`${label} 缺失`)
        return
      }
      try {
        await target.scrollIntoViewIfNeeded()
        await target.hover()
        await page.waitForTimeout(60)
      } catch (error) {
        underlineViolations.push(`${label} hover 失败：${String(error).slice(0, 60)}`)
        return
      }
      const state = await target.evaluate((el) => {
        const css = getComputedStyle(el)
        return { line: css.textDecorationLine || '', bottom: `${css.borderBottomStyle} ${css.borderBottomWidth}` }
      })
      const [bottomStyle, bottomWidth] = state.bottom.split(' ')
      if (/\bunderline\b/.test(state.line)) underlineViolations.push(`${label}：${state.line}`)
      if (bottomStyle !== 'none' && (parseFloat(bottomWidth) || 0) > 0) {
        underlineViolations.push(`${label}：border-bottom ${state.bottom}`)
      }
    }
    await page.goto(ORIGIN + '/', { waitUntil: 'networkidle' })
    await page.waitForSelector('.kb-item')
    await hoverUnderline('主面板报告标题', '.kb-item-open')
    await hoverUnderline('主面板标签', 'button.kb-tag')
    await page.goto(ORIGIN + '/wiki/', { waitUntil: 'networkidle' })
    await page.waitForSelector('.wiki-item .wi-title a')
    await hoverUnderline('Wiki 词条标题', '.wiki-item .wi-title a')
    await hoverUnderline('Wiki 目录', '.wiki-reader .toc a')
    const wikiArticleHref = await page.locator('.wiki-item .wi-title a').first().getAttribute('href')
    if (wikiArticleHref) {
      await page.goto(new URL(wikiArticleHref, ORIGIN + '/wiki/').href, { waitUntil: 'networkidle' })
      await page.waitForSelector('.wiki-reader')
      await hoverUnderline('Wiki 来源链接', '.wiki-reader .sources a')
      await hoverUnderline('Wiki 正文引用', '.wiki-body a')
    } else {
      underlineViolations.push('Wiki 词条链接缺失')
    }
    await page.goto(ORIGIN + '/graph/', { waitUntil: 'networkidle' })
    await page.waitForSelector('#kb-canvas')
    await hoverUnderline('图谱 toolrow 链接', '.vk-toolrow a')
    check('P15 全站文字链接 hover 无下划线（主面板 / Wiki / 图谱）',
      underlineViolations.length === 0, underlineViolations.slice(0, 5).join(' | '))

    check('主页面无 JS 报错 / console error', consoleErrors.length === 0, consoleErrors.slice(0, 3).join(' | '))
  } catch (error) {
    check('验收流程未抛异常', false,
      error && error.stack ? error.stack.split('\n').slice(0, 2).join(' | ').slice(0, 300) : String(error))
  } finally {
    try { if (browser) await browser.close() } catch {}
    await stopServer(child)
    if (DATA_DIR) rmSync(DATA_DIR, { recursive: true, force: true })
  }

  const passed = results.filter((item) => item.ok).length
  const failed = results.length - passed
  console.log(`\n${passed}/${results.length} passed; artifacts: ${OUT}`)
  for (const item of results.filter((entry) => !entry.ok)) console.log(`FAILED: ${item.name}${item.detail ? ` — ${item.detail}` : ''}`)
  process.exit(failed === 0 ? 0 : 1)
}

main().catch((error) => {
  console.error('[verify] 未捕获异常:', error)
  process.exit(1)
})
