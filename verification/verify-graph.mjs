#!/usr/bin/env node
/**
 * 图谱画布验收：外观 + 「灵敏度」回归。
 *
 * 这一页被用户点名两个问题：不好看、太灵敏。好看没法断言，灵敏度可以：
 *   1. 输入过滤只压暗、不重排 —— 过滤前后节点屏幕坐标必须完全一致；
 *   2. 滚轮缩放夹住幅度 —— 一次巨大的 deltaY 不能把镜头甩飞（旧版 1.12^n 会）；
 *   3. 拖拽有 4px 阈值 —— 手抖不算拖动，节点照样能点开；
 *   4. 空闲不跑 rAF —— 页面静置后不再持续重绘（旧版 hover 会一直转）。
 *
 * 用法：node verification/verify-graph.mjs [--port 8918]
 * 退出码：0 = 全部通过，1 = 有 FAIL，2 = 环境/启动失败。
 */

import { spawn, execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import { existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from 'node:fs'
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


function findCachedHeadlessShell() {
  const cacheRoot = process.env.PLAYWRIGHT_BROWSERS_PATH || join(homedir(), '.cache', 'ms-playwright')
  let names
  try { names = readdirSync(cacheRoot) } catch { return '' }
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
    return chromium.launch({ ...options, executablePath: fallback })
  }
}

function arg(name, fallback) {
  const index = process.argv.indexOf(`--${name}`)
  if (index === -1) return fallback
  const value = process.argv[index + 1]
  return value && !value.startsWith('--') ? value : fallback
}

const PORT = Number(arg('port', '8918'))
const ORIGIN = `http://127.0.0.1:${PORT}`
const OUT = resolve(arg('out', join(HERE, 'shots')))
const results = []

function check(name, ok, detail = '') {
  results.push({ name, ok, detail })
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` — ${detail}` : ''}`)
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

const REPORTS = {
  '20260102/a-share-market-overview-20260102.html': `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
<title>A股市场全景分析报告 | 2026-01-02 收盘</title></head><body>
<h1>A股市场全景分析报告</h1><h3>一、市场概况</h3>
<table><tr><td>上证指数</td><td>3612.44</td></tr><tr><td>深证成指</td><td>11020.31</td></tr></tbody></table>
<p>两市成交额 1.42 万亿元，北向资金净流入 38 亿元，半导体与通信设备领涨。</p>
<h3>二、活跃度（换手率）</h3><p>全市场换手率中位数 2.43%。</p>
</body></html>`,
  '20260103/tech-note.html': `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
<title>技术演示记录</title></head><body>
<h1>技术演示记录</h1><p>本地知识库的块级检索与追溯演示，记录换手率与成交额的取值口径。</p>
</body></html>`,
}

function seed(root) {
  for (const [rel, html] of Object.entries(REPORTS)) {
    const path = join(root, 'reports', rel)
    mkdirSync(dirname(path), { recursive: true })
    writeFileSync(path, html, 'utf8')
  }
}

// 给两篇报告塞实体/标签，编译出图谱节点（与 verify-trace 同一个 seedGraph 路数）
function seedGraph(root) {
  const script = `
import json
from app.services import kb_store, kb_graph
payload = {
    "summary_ai": "夹具：收盘概况与换手率。",
    "key_points": ["上证指数 3612.44"],
    "entities": [{"name": "上证指数", "type": "指数"}, {"name": "换手率", "type": "指标"}, {"name": "半导体", "type": "主题"}],
    "tags": ["换手率", "收盘"],
}
for path in kb_store.all_paths():
    kb_store.set_ai(path, payload, model="verify-stub")
print(json.dumps(kb_graph.build(), ensure_ascii=False))
`
  return execFileSync(PYTHON, ['-c', script], {
    cwd: SERVER_DIR,
    env: {
      ...process.env,
      KB_REPORTS_DIR: join(root, 'reports'),
      KB_DATA_DIR: join(root, 'data'),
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

async function main() {
  mkdirSync(OUT, { recursive: true })
  const root = mkdtempSync(join(tmpdir(), 'dsh-kb-graph-verify-'))
  seed(root)
  const child = spawn(
    PYTHON,
    ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(PORT), '--log-level', 'warning'],
    {
      cwd: SERVER_DIR,
      env: {
        ...process.env,
        KB_REPORTS_DIR: join(root, 'reports'),
        KB_DATA_DIR: join(root, 'data'),
        KB_BLOB_DIR: join(root, 'blobs'),
        KB_EMBED_ENABLED: '0',
        KB_AI_AUTO: '0',
        KB_AI_SECRET_FILE: join(root, 'no-ai-bridge-secret'),
        KB_GRAPH_DIR: join(root, 'graph'),
        KB_GRAPH_AUTO: '0',
        KB_GRAPH_EDGES_MIN_WEIGHT: '1',
        KB_WIKI_ARTICLES_DIR: join(root, 'wiki'),
        KB_WIKI_AUTO: '0',
        KB_COS_ENV: join(root, 'no-cos.env'),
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
    check(`后端启动 (${ORIGIN})`, up, up ? '' : serverLog.slice(-300))
    if (!up) throw new Error('后端未启动')

    let graphSeed = ''
    try { graphSeed = seedGraph(root) } catch (error) { graphSeed = 'seed failed: ' + String(error).slice(0, 100) }
    console.log('      图谱编译：' + String(graphSeed).trim().slice(0, 90))

    browser = await launchBrowser()
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } })
    const errors = []
    page.on('pageerror', (error) => errors.push(String(error)))

    await page.goto(`${ORIGIN}/kb/graph/canvas`, { waitUntil: 'networkidle' })
    await page.waitForFunction(() => window.__KG_NODES && window.__KG_NODES.length > 0, { timeout: 20000 })
    await page.waitForTimeout(800)

    const pixels = await page.evaluate(() => document.getElementById('kb-canvas').toDataURL().length)
    check('画布真的画了东西（非空白）', pixels > 5000, `dataURL=${pixels}`)

    const cam = await page.evaluate(() => window.__KG || null)
    check('渲染器暴露了有效镜头（scale 在合理区间）',
      cam && cam.scale >= 0.3 && cam.scale <= 1.6, JSON.stringify(cam))

    const nodes = await page.evaluate(() => window.__KG_NODES.length)
    check('节点投影表可用', nodes >= 3, `nodes=${nodes}`)

    // ---------- 灵敏度 1：过滤只压暗不重排 ----------
    const before = await page.evaluate(() => ({ nodes: window.__KG_NODES.map(n => [n.slug, n.x, n.y]), cam: window.__KG }))
    await page.fill('#kb-search', '上证')
    await page.waitForTimeout(400)
    const after = await page.evaluate(() => ({ nodes: window.__KG_NODES.map(n => [n.slug, n.x, n.y]), cam: window.__KG }))
    const samePositions = JSON.stringify(before.nodes) === JSON.stringify(after.nodes)
    check('输入过滤不重排（节点坐标与镜头都不变）',
      samePositions && before.cam.scale === after.cam.scale,
      `positions=${samePositions ? 'same' : 'moved'} scale ${before.cam.scale.toFixed(2)}→${after.cam.scale.toFixed(2)}`)
    await page.fill('#kb-search', '')
    await page.waitForTimeout(350)

    // ---------- 灵敏度 2：滚轮缩放夹住幅度 ----------
    const box = await page.locator('#kb-canvas').boundingBox()
    const scale0 = await page.evaluate(() => window.__KG.scale)
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
    await page.mouse.wheel(0, -1000)
    await page.waitForTimeout(200)
    const scale1 = await page.evaluate(() => window.__KG ? window.__KG.scale : null)
    // 旧版 1.12^N 会把 scale 直接顶到上限；现在单次事件最多放大约 9%
    check('一次巨大滚轮只放大约一成、不甩飞',
      scale1 !== null && scale1 > scale0 && scale1 / scale0 < 1.15,
      `scale ${scale0.toFixed(3)}→${(scale1 ?? 0).toFixed(3)}`)

    for (let i = 0; i < 40; i++) await page.mouse.wheel(0, -600)
    await page.waitForTimeout(200)
    const scaleMax = await page.evaluate(() => window.__KG.scale)
    check('连续狂滚也停在缩放上限内', scaleMax <= 3.21, `scale=${scaleMax.toFixed(2)}`)

    // ---------- 灵敏度 3：拖拽阈值 ----------
    const node = await page.evaluate(() => {
      const list = window.__KG_NODES.slice().sort((a, b) => b.r - a.r)
      return list[0]
    })
    // 先把镜头恢复（前面的缩放会改变投影），重新读一次坐标
    await page.locator('#kb-refit').click()
    await page.waitForTimeout(2600)
    const target = await page.evaluate(() => {
      const list = window.__KG_NODES.slice().sort((a, b) => b.r - a.r)
      return list[0]
    })
    const bx = await page.locator('#kb-canvas').boundingBox()
    await page.mouse.move(bx.x + target.x, bx.y + target.y)
    await page.mouse.down()
    await page.mouse.move(bx.x + target.x + 2, bx.y + target.y + 1) // 抖动 2px，不该算拖动
    await page.mouse.up()
    await page.waitForTimeout(700)
    const panelText = await page.locator('#kb-panel').innerText()
    check('2px 手抖不算拖动，节点照常打开',
      panelText.includes(target.title) || panelText.includes('篇报告提及'),
      panelText.slice(0, 40).replace(/\n/g, ' '))

    // ---------- v0.37：节点侧栏「来源报告」走统一来源片段抽屉 ----------
    await page.waitForSelector('#kb-panel .vk-source-row a[data-kb-source]', { timeout: 5000 }).catch(() => {})
    const sourceLink = page.locator('#kb-panel .vk-source-row a[data-kb-source]').first()
    const hasSourceLink = await sourceLink.count()
    if (hasSourceLink) {
      await sourceLink.click()
      await page.waitForSelector('.kb-src-layer:not([hidden]) .kb-src-title', { timeout: 5000 })
      const sourcePanel = (await page.locator('.kb-src-layer').innerText()).replace(/\s+/g, ' ')
      check('图谱节点侧栏来源打开统一来源片段抽屉',
        sourcePanel.length > 10 && sourcePanel.includes('来源片段') && sourcePanel.includes('关闭'),
        sourcePanel.slice(0, 100))
      await page.screenshot({ path: join(OUT, 'graph-02-source.png') })
      await page.keyboard.press('Escape')
      await page.waitForFunction(() => document.querySelector('.kb-src-layer')?.hidden === true)
      check('关闭来源抽屉后节点侧栏仍在', (await page.locator('#kb-panel .vk-source-row').count()) >= 1)
    } else {
      check('图谱节点侧栏来源打开统一来源片段抽屉', false, '节点面板没有来源行')
    }

    // ---------- 灵敏度 4：空闲不重绘 ----------
    // 先等点击触发的 760ms 流光跑完，再量空闲帧（否则量到的是流光本身）
    await page.waitForTimeout(1100)
    const frames = await page.evaluate(async () => {
      let count = 0
      const orig = window.requestAnimationFrame
      window.requestAnimationFrame = function (cb) { count++; return orig.call(window, cb) }
      await new Promise((r) => setTimeout(r, 1200))
      window.requestAnimationFrame = orig
      return count
    })
    check('静置 1.2 秒不再持续重绘', frames <= 2, `rAF=${frames}`)

    check('浏览器无 JS 报错', errors.length === 0, errors.slice(0, 2).join(' | '))
    await page.screenshot({ path: join(OUT, 'graph-01-canvas.png') })
  } catch (error) {
    check('验收流程未抛异常', false, String(error))
  } finally {
    if (browser) await browser.close().catch(() => {})
    if (child.exitCode === null) {
      child.kill('SIGTERM')
      await new Promise((done) => setTimeout(done, 1500))
      if (child.exitCode === null) child.kill('SIGKILL')
    }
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
