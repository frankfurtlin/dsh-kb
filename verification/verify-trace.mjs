#!/usr/bin/env node
/**
 * 检索追溯（/kb/trace）端到端验收：直连后端、临时数据目录、真实浏览器。
 *
 * 覆盖「检索结果连回原文」的整条链路：
 *   知识库主界面「追溯」入口 → 命中块列表 → 原文块流定位高亮 → SVG 光线
 *   → 深链（path/ord）落点 → 图谱画布按查询点亮节点。
 *
 * 关键约束：
 *  - 只监听 127.0.0.1:8917；临时 REPORTS_DIR / DATA_DIR，不碰生产索引库；
 *  - 关掉向量与 AI（KB_EMBED_ENABLED=0 / KB_AI_AUTO=0）：验收测的是「块级词法兜底」
 *    这条必须在模型缺席时也成立的路径，模型在不在不影响结论；
 *  - 退出前一定杀掉自己拉起的 uvicorn。
 *
 * 用法：node verification/verify-trace.mjs [--out shots]
 * 退出码：0 = 全部通过，1 = 有 FAIL，2 = 环境/启动失败。
 */

import { spawn } from 'node:child_process'
import { createRequire } from 'node:module'
import { existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from 'node:fs'
import { homedir, tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const SERVER_DIR = resolve(HERE, '..', 'server')
const PYTHON = process.env.DSH_KB_PYTHON || '/usr/bin/python3.11'
// playwright 是本仓库的 devDependency；解析顺序：显式覆盖 → 仓库 node_modules。
const MODULES_DIR = process.env.DSH_KB_PLAYWRIGHT_MODULES || join(resolve(HERE, '..'), 'node_modules')
const require = createRequire(join(MODULES_DIR, 'noop.js'))
let chromium
try {
  ({ chromium } = require('playwright'))
} catch (error) {
  console.error(
    '[playwright] 没找到 playwright。在仓库根目录跑一次：\n' +
    '  PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm i --registry=https://registry.npmjs.org'
  )
  throw error
}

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

async function launchBrowser() {
  // 只用 headless shell（不装完整 chromium，省 400MB）；浏览器二进制由 npx playwright install 提供。
  const options = { headless: true, args: ['--no-sandbox'] }
  if (process.env.KB_CHROMIUM) return chromium.launch({ ...options, executablePath: process.env.KB_CHROMIUM })
  try {
    return await chromium.launch(options)
  } catch (error) {
    if (!String(error).includes("Executable doesn't exist")) throw error
    const fallback = findCachedHeadlessShell()
    if (!fallback) throw error
    console.warn('[playwright] 回退到缓存里的 headless shell：' + fallback)
    return chromium.launch({ ...options, executablePath: fallback })
  }
}

function arg(name, fallback) {
  const index = process.argv.indexOf(`--${name}`)
  if (index === -1) return fallback
  const value = process.argv[index + 1]
  return value && !value.startsWith('--') ? value : fallback
}

const PORT = Number(arg('port', '8917'))
const ORIGIN = `http://127.0.0.1:${PORT}`
const OUT = resolve(arg('out', join(HERE, 'shots')))
const results = []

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
    await new Promise((done) => setTimeout(done, 250))
  }
  return false
}

async function stopServer(child) {
  if (!child || child.exitCode !== null) return
  child.kill('SIGTERM')
  await Promise.race([
    new Promise((done) => child.once('exit', done)),
    new Promise((done) => setTimeout(done, 4000)),
  ])
  if (child.exitCode === null) child.kill('SIGKILL')
}

// 给夹具补 AI sidecar（实体/标签），好让图谱有节点可点亮；与 verify-app 的 seedAi 同路数。
async function seedGraph(dataDir, root) {
  const { execFileSync } = await import('node:child_process')
  const script = `
import json
from app.services import kb_store, kb_graph
payload = {
    "summary_ai": "夹具报告：收盘概况与换手率中位数。",
    "key_points": ["上证指数 3612.44"],
    "entities": [{"name": "上证指数", "type": "指数"}, {"name": "换手率中位数", "type": "指标"}],
    "tags": ["换手率", "收盘"],
}
for path in kb_store.all_paths():
    kb_store.set_ai(path, payload, model="verify-stub")
print(json.dumps(kb_graph.build(), ensure_ascii=False))
`
  return execFileSync(process.env.DSH_KB_PYTHON || '/usr/bin/python3.11', ['-c', script], {
    cwd: SERVER_DIR,
    env: {
      ...process.env,
      KB_REPORTS_DIR: join(root, 'reports'),
      KB_DATA_DIR: dataDir,
      KB_BLOB_DIR: join(root, 'blobs'),
      KB_EMBED_ENABLED: '0',
      KB_AI_AUTO: '0',
      KB_AI_SECRET_FILE: join(root, 'no-ai-bridge-secret'),
      KB_GRAPH_DIR: join(root, 'graph'),
      KB_GRAPH_AUTO: '0',
      KB_WIKI_ARTICLES_DIR: join(root, 'wiki'),
      KB_WIKI_AUTO: '0',
      KB_COS_ENV: join(root, 'no-cos.env'),
    },
    encoding: 'utf8',
  })
}

async function api(path, options = undefined) {
  const response = await fetch(ORIGIN + path, options)
  const type = response.headers.get('content-type') || ''
  return { status: response.status, json: type.includes('json') ? await response.json() : null }
}

// ---------- 夹具：两篇带小节与表格的报告 ----------

const MARKET = `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
<title>A股市场全景分析报告 | 2026-01-02 收盘</title></head><body>
<h1>A股市场全景分析报告</h1>
<div class="kpi">数据时间：2026-01-02 收盘（15:00）</div>
<h3>一、市场概况</h3>
<table><thead><tr><th>指数</th><th>收盘</th><th>涨跌幅</th></tr></thead><tbody>
<tr><td>上证指数</td><td>3612.44</td><td>+0.86%</td></tr>
<tr><td>深证成指</td><td>11020.31</td><td>+1.02%</td></tr>
</tbody></table>
<p>两市成交额 1.42 万亿元，北向资金净流入 38 亿元，半导体与通信设备领涨。</p>
<h3>二、活跃度（换手率）</h3>
<div class="num">2.43%</div>
<h3>全市场换手率中位数</h3>
<p>基于 5230 只A股换手率排序取中位数，较上周回落 0.11 个百分点。</p>
</body></html>`

const NOTE = `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
<title>AI 写作工具实测笔记</title></head><body>
<h1>AI 写作工具实测</h1>
<h2>结论</h2>
<p>先用通用大模型打草稿，再用垂直工具做风格改写，最后人工核查事实。</p>
<ul><li>结构：长文先列骨架</li><li>核查：事实逐条回原文</li></ul>
</body></html>`

function seedReports(root) {
  const marketDir = join(root, '20260102')
  const noteDir = join(root, '20260115')
  mkdirSync(marketDir, { recursive: true })
  mkdirSync(noteDir, { recursive: true })
  writeFileSync(join(marketDir, 'a-share-market-overview-20260102.html'), MARKET, 'utf8')
  writeFileSync(join(noteDir, 'ai-writing-note.html'), NOTE, 'utf8')
}

async function main() {
  mkdirSync(OUT, { recursive: true })
  const root = mkdtempSync(join(tmpdir(), 'dsh-kb-trace-verify-'))
  const reportsDir = join(root, 'reports')
  const dataDir = join(root, 'data')
  seedReports(reportsDir)

  const child = spawn(
    PYTHON,
    ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(PORT), '--log-level', 'warning'],
    {
      cwd: SERVER_DIR,
      env: {
        ...process.env,
        KB_REPORTS_DIR: reportsDir,
        KB_DATA_DIR: dataDir,
        KB_BLOB_DIR: join(root, 'blobs'),
        KB_EMBED_ENABLED: '0',
        KB_AI_AUTO: '0',
        KB_AI_SECRET_FILE: join(root, 'no-ai-bridge-secret'),
        KB_GRAPH_DIR: join(root, 'graph'),
        KB_GRAPH_AUTO: '0',
        KB_WIKI_ARTICLES_DIR: join(root, 'wiki'),
        KB_WIKI_AUTO: '0',
        KB_COS_ENV: join(root, 'no-cos.env'),
        KB_TRACE_INTERVAL: '3600',
      },
      stdio: ['ignore', 'pipe', 'pipe'],
    },
  )
  let serverLog = ''
  child.stdout.on('data', (chunk) => { serverLog += chunk.toString() })
  child.stderr.on('data', (chunk) => { serverLog += chunk.toString() })

  let browser = null
  try {
    const up = await waitForServer(`${ORIGIN}/healthz`)
    check(`后端启动 (${ORIGIN})`, up, up ? '' : serverLog.slice(-400))
    if (!up) throw new Error('后端未启动')

    // ---------- 接口层 ----------
    const built = await api('/api/kb/trace/build?force=true', { method: 'POST' })
    check('POST /api/kb/trace/build 建出块索引',
      built.json?.ok === true && built.json?.built >= 2 && built.json?.blocks > 0,
      JSON.stringify({ built: built.json?.built, blocks: built.json?.blocks }))

    const stats = (await api('/api/kb/trace/stats')).json
    check('GET /api/kb/trace/stats 给出块数与覆盖率',
      stats?.blocks?.docs >= 2 && stats?.blocks?.blocks > 0 && stats?.blocks?.avg_coverage > 0.5,
      `docs=${stats?.blocks?.docs} blocks=${stats?.blocks?.blocks} cov=${stats?.blocks?.avg_coverage}`)

    const trace = (await api('/api/kb/trace?q=' + encodeURIComponent('换手率中位数'))).json
    const hit = trace?.hits?.[0]
    check('GET /api/kb/trace 命中到块（带 ord 与原文文本）',
      trace?.ok === true && trace?.hits?.length > 0 && Number.isInteger(hit?.ord) && (hit?.text || '').length > 0,
      `hits=${trace?.hits?.length} ord=${hit?.ord} kind=${hit?.kind} match=${hit?.match}`)
    check('命中块带来源文档分组',
      (trace?.docs || []).length > 0 && trace.docs[0].hits > 0,
      `docs=${trace?.docs?.length}`)

    const doc = (await api('/api/kb/trace/doc?path=' + encodeURIComponent(hit.path))).json
    check('GET /api/kb/trace/doc 返回整篇块流',
      doc?.ok === true && doc?.blocks?.length > 3 && doc.blocks[0].ord === 0,
      `blocks=${doc?.blocks?.length}`)

    // 图谱点亮需要节点：先给夹具补实体/标签并编译一次图。
    let graphSeed = ''
    try {
      graphSeed = await seedGraph(dataDir, root)
    } catch (error) {
      graphSeed = 'seed failed: ' + String(error).slice(0, 120)
    }
    console.log('      图谱编译：' + String(graphSeed).trim().slice(0, 100))

    const graphFocus = (await api('/api/kb/trace/graph?q=' + encodeURIComponent('换手率中位数'))).json
    check('GET /api/kb/trace/graph 把命中文档映射成图谱节点',
      graphFocus?.ok === true && (graphFocus?.paths || []).length > 0 && (graphFocus?.nodes || []).length > 0,
      `paths=${graphFocus?.paths?.length} nodes=${graphFocus?.nodes?.length}`)

    // ---------- 浏览器：主界面入口 ----------
    browser = await launchBrowser()
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
    const errors = []
    page.on('pageerror', (error) => errors.push(String(error)))
    page.on('console', (message) => { if (message.type() === 'error') errors.push(message.text()) })

    await page.goto(`${ORIGIN}/kb/`, { waitUntil: 'networkidle' })
    // v0.26 起「追溯」收进工具栏的 ⋯ 菜单：先展开菜单再点。
    await page.click('#kb-more-btn')
    await page.waitForSelector('#kb-menu-more:not(.bl-hidden)')
    const entry = page.locator('#kb-menu-more #kb-trace-btn')
    check('知识库主界面有「追溯」入口', (await entry.count()) === 1)

    await entry.click()
    await page.waitForURL(/\/kb\/trace/)
    check('点「追溯」原地进入追溯页', page.url().includes('/kb/trace'))

    // ---------- 浏览器：检索 → 命中 → 光线 ----------
    await page.fill('#tr-q', '换手率中位数')
    await page.press('#tr-q', 'Enter')
    await page.waitForSelector('.tr-hit', { timeout: 15000 })
    const cards = await page.locator('.tr-hit').count()
    check('查询后左列出现命中块卡片', cards > 0, `cards=${cards}`)

    const beams = await page.locator('#tr-beams path').count()
    check('命中卡片与原文之间画出光线', beams > 0, `paths=${beams}`)

    const targets = await page.locator('.tr-blk.is-target, .tr-row.is-target').count()
    check('右侧原文有块被定位高亮', targets === 1, `targets=${targets}`)
    await shot(page, 'trace-01-hits.png')

    // ---------- 仪表盘式版式：统计条 / 编号 / 底部来源标签 / 日志 ----------
    const statBlocks = await page.locator('#tr-stat-blocks').innerText()
    const statDocs = await page.locator('#tr-stat-docs').innerText()
    const statHits = await page.locator('#tr-stat-hits').innerText()
    check('顶部统计条显示块数/文档数/命中数',
      /[\d,]{2,}/.test(statBlocks) && /\d+/.test(statDocs) && /^\d+$/.test(statHits.trim()),
      `blocks=${statBlocks} docs=${statDocs} hits=${statHits}`)

    const firstNo = await page.locator('.tr-hit .tr-hit-no').first().innerText()
    const hasDot = (await page.locator('.tr-hit .tr-hit-dot').count()) > 0
    check('命中行带序号与分类色点', firstNo.trim() === '1' && hasDot, `no=${firstNo} dot=${hasDot}`)

    const badges = await page.locator('.tr-blk-no').count()
    const activeChipHits = await page.locator('.tr-hit.is-active').count()
    check('原文命中的块带编号徽标（与左列对应）', badges > 0, `badges=${badges}`)

    const srcChips = await page.locator('.tr-srcchip').count()
    const srcChipNo = await page.locator('.tr-srcchip .tr-srcchip-no').first().innerText()
    const badgeNos = await page.locator('.tr-blk-no').allInnerTexts()
    check('底部来源标签与原文徽标同一个编号',
      srcChips > 0 && badgeNos.includes(srcChipNo.trim()),
      `chips=${srcChips} chipNo=${srcChipNo} badges=${badgeNos.join(',')}`)

    const liveLines = await page.locator('#tr-live li').count()
    check('LIVE 日志记下了召回与打开动作', liveLines >= 1, `lines=${liveLines}`)

    const locateTab = page.locator('#tr-tab-locate')
    check('「原文定位」按钮存在', (await locateTab.count()) === 1)

    // 点第二张卡 → 阅读器滚到对应块
    const second = page.locator('.tr-hit').nth(1)
    const secondOrd = await second.getAttribute('data-ord')
    await second.click()
    await page.waitForTimeout(600)
    const activeOrd = await page.evaluate(() => {
      const node = document.querySelector('.tr-blk.is-target, .tr-row.is-target')
      return node ? node.getAttribute('data-ord') : ''
    })
    check('点命中卡片后阅读器定位到同一块', activeOrd === secondOrd, `want=${secondOrd} got=${activeOrd}`)

    const inView = await page.evaluate(() => {
      const node = document.querySelector('.tr-blk.is-target, .tr-row.is-target')
      if (!node) return false
      const box = node.getBoundingClientRect()
      return box.top >= 0 && box.bottom <= window.innerHeight
    })
    check('定位到的块滚动进可视区', inView === true)
    await shot(page, 'trace-02-focus.png')

    // ---------- 浏览器：带 q 首次加载就落到命中块 ----------
    await page.goto(`${ORIGIN}/kb/trace?q=${encodeURIComponent('换手率中位数')}`, { waitUntil: 'networkidle' })
    await page.waitForSelector('.tr-hit', { timeout: 15000 })
    await page.waitForTimeout(1200)
    const autoFocus = await page.evaluate(() => {
      const node = document.querySelector('.tr-blk.is-target, .tr-row.is-target')
      if (!node) return null
      const box = node.getBoundingClientRect()
      return { top: Math.round(box.top), bottom: Math.round(box.bottom), visible: box.top >= 0 && box.bottom <= window.innerHeight }
    })
    check('带 q 首次加载自动定位到命中块（不用再点一次）',
      autoFocus && autoFocus.visible === true, JSON.stringify(autoFocus))

    // ---------- 浏览器：深链 ----------
    const deepPath = hit.path
    const deepOrd = hit.ord
    await page.goto(`${ORIGIN}/kb/trace?q=${encodeURIComponent('换手率中位数')}&path=${encodeURIComponent(deepPath)}&ord=${deepOrd}`, { waitUntil: 'networkidle' })
    await page.waitForSelector('.tr-hit', { timeout: 15000 })
    const deepActive = await page.evaluate(() => {
      const card = document.querySelector('.tr-hit.is-active')
      return card ? { path: card.dataset.path, ord: card.dataset.ord } : null
    })
    check('深链 path/ord 直接落到指定块的卡片',
      deepActive && deepActive.path === deepPath && deepActive.ord === String(deepOrd),
      JSON.stringify(deepActive))
    await shot(page, 'trace-03-deeplink.png')

    // ---------- 浏览器：图谱点亮 ----------
    await page.goto(`${ORIGIN}/kb/graph/canvas?q=${encodeURIComponent('换手率中位数')}`, { waitUntil: 'networkidle' })
    await page.waitForTimeout(1200)
    const lit = await page.evaluate(() => (window.__KB_LIT__ || []).length)
    const banner = await page.locator('p.lead').first().innerText()
    check('图谱画布按查询点亮节点', lit > 0, `lit=${lit}`)
    check('画布顶部说明检索命中了几篇报告', /命中\s*\d+\s*篇报告/.test(banner), banner.slice(0, 60))
    await shot(page, 'trace-04-graph.png')

    // ---------- 移动端视口 ----------
    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto(`${ORIGIN}/kb/trace?q=${encodeURIComponent('换手率中位数')}`, { waitUntil: 'networkidle' })
    await page.waitForSelector('.tr-hit', { timeout: 15000 })
    const mobileCards = await page.locator('.tr-hit').count()
    const beamsHidden = await page.evaluate(() => {
      const svg = document.getElementById('tr-beams')
      return !svg || getComputedStyle(svg).display === 'none' || svg.innerHTML.trim() === ''
    })
    check('移动端仍能看到命中块、光线隐藏', mobileCards > 0 && beamsHidden === true, `cards=${mobileCards}`)
    await shot(page, 'trace-05-mobile.png', true)

    check('浏览器无 JS 报错', errors.length === 0, errors.slice(0, 2).join(' | '))
  } catch (error) {
    check('验收流程未抛异常', false, String(error))
  } finally {
    if (browser) await browser.close().catch(() => {})
    await stopServer(child)
    rmSync(root, { recursive: true, force: true })
  }

  const passed = results.filter((item) => item.ok).length
  console.log(`\n${passed}/${results.length} passed; artifacts: ${OUT}`)
  if (passed !== results.length) process.exitCode = 1
}

main().catch((error) => {
  console.error(error)
  process.exitCode = 2
})
