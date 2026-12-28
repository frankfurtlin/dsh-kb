#!/usr/bin/env node
/**
 * Wiki v3 真实页面验收（直连隔离 uvicorn；浏览器用 CHROME_PATH / Playwright）。
 * 用临时 KB 数据目录启动，不碰生产索引库；可配合 remote-browser-run.sh 在 tencentOS 跑。
 *
 *   node verification/verify-wiki-v3.mjs
 */

import { execFileSync, spawn } from 'node:child_process'
import { createRequire } from 'node:module'
import { existsSync, mkdirSync, mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = resolve(HERE, '..')
const SERVER_DIR = join(REPO_ROOT, 'server')
const PYTHON = process.env.DSH_KB_PYTHON
  || (existsSync(join(REPO_ROOT, '.venv/bin/python')) ? join(REPO_ROOT, '.venv/bin/python') : '/usr/bin/python3.11')
const PORT = Number(process.env.KB_WIKI_V3_PORT || 8917)

let require
try {
  require = createRequire(join(REPO_ROOT, 'node_modules', 'noop.js'))
  require('playwright')
} catch (error) {
  console.error('[wiki-v3] playwright missing in node_modules')
  throw error
}
const { chromium } = require('playwright')

const results = []
function check(name, ok, detail = '') {
  results.push({ name, ok, detail })
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` — ${detail}` : ''}`)
}

function envFor(root) {
  return {
    ...process.env,
    KB_REPORTS_DIR: join(root, 'reports'),
    KB_DATA_DIR: join(root, 'data'),
    KB_WIKI_DIR: join(root, 'wiki'),
    KB_WIKI_ARTICLES_DIR: join(root, 'wiki'),
    KB_GRAPH_DIR: join(root, 'graph'),
    KB_BLOB_DIR: join(root, 'blobs'),
    KB_BLOB_KEY_FILE: join(root, 'kb-blob.key'),
    KB_COS_ENV: join(root, 'no-cos.env'),
    KB_AI_SECRET_FILE: join(root, 'no-ai-secret'),
    KB_PUBLIC_BASE_URL: 'https://example.test/kb-public',
    KB_AI_AUTO: '0',
    KB_AI_ON_INGEST: '0',
    KB_WIKI_AUTO: '0',
    KB_WIKI_ON_INGEST: '0',
    KB_GRAPH_AUTO: '0',
    KB_EMBED_ENABLED: '0',
    KB_SYNC_ENABLED: '0',
    KB_GRAPH_TOPIC_MIN_REPORTS: '2',
  }
}

async function waitForServer(url, timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(1000) })
      if (response.status === 200) return true
    } catch {}
    await new Promise((resolve) => setTimeout(resolve, 250))
  }
  return false
}

async function main() {
  const root = mkdtempSync(join(tmpdir(), 'dsh-kb-wiki-v3-'))
  const env = envFor(root)
  let server = null
  let browser = null
  try {
    const seed = execFileSync(PYTHON, [join(HERE, 'seed_wiki_v3.py'), '--root', root], {
      cwd: REPO_ROOT,
      env,
      encoding: 'utf8',
    }).trim()
    console.log('[wiki-v3] seed:', seed)
    server = spawn(
      PYTHON,
      ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(PORT), '--log-level', 'warning'],
      { cwd: SERVER_DIR, env, stdio: ['ignore', 'pipe', 'pipe'] },
    )
    let serverLog = ''
    server.stdout.on('data', (chunk) => { serverLog += chunk.toString() })
    server.stderr.on('data', (chunk) => { serverLog += chunk.toString() })
    const base = `http://127.0.0.1:${PORT}/kb`
    if (!(await waitForServer(`${base}/api/wiki/stats`))) {
      throw new Error(`server did not start: ${serverLog.slice(-800)}`)
    }

    browser = await chromium.launch({
      headless: true,
      executablePath: process.env.CHROME_PATH || process.env.KB_CHROMIUM || undefined,
      args: ['--no-sandbox', '--disable-dev-shm-usage'],
    })
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const page = await context.newPage()
    const consoleErrors = []
    page.on('pageerror', (error) => consoleErrors.push(String(error)))
    page.on('console', (message) => {
      if (message.type() === 'error') consoleErrors.push(message.text())
    })

    const slug = 'topic-两融余额'
    await page.goto(`${base}/wiki/`, { waitUntil: 'networkidle' })
    await page.waitForSelector('#wiki-items')
    const indexText = await page.locator('body').innerText()
    check('索引页加载', indexText.includes('两融余额观察'), indexText.slice(0, 80))
    check('索引页有「待处理」入口', indexText.includes('待处理'))

    await page.goto(`${base}/wiki/${encodeURIComponent(slug)}`, { waitUntil: 'networkidle' })
    const articleText = await page.locator('body').innerText()
    for (const token of ['两融余额观察', '当前活跃事实', '2.18', '事实历史', '冲突', '缺口与未决问题', '回验当前词条']) {
      check(`词条页包含「${token}」`, articleText.includes(token))
    }
    check('语法/控制台无错误', consoleErrors.length === 0, consoleErrors.slice(0, 2).join(' | '))
    const shots = join(REPO_ROOT, 'verification', 'shots', 'wiki-v3')
    mkdirSync(shots, { recursive: true })
    await page.screenshot({ path: join(shots, 'desktop-article.png'), fullPage: true })

    await page.goto(`${base}/wiki/escalations`, { waitUntil: 'networkidle' })
    const escText = await page.locator('body').innerText()
    for (const token of ['未解决冲突', '未决问题', '批量回验 3 篇', '消解 5 个缺口', '整理 3 篇来源笔记', '两融余额']) {
      check(`待处理页包含「${token}」`, escText.includes(token))
    }
    await page.screenshot({ path: join(shots, 'desktop-escalations.png'), fullPage: true })

    const api = await page.evaluate(async (baseUrl) => {
      const facts = await fetch(`${baseUrl}/api/wiki/facts/${encodeURIComponent('topic-两融余额')}`).then((r) => r.json())
      const esc = await fetch(`${baseUrl}/api/wiki/escalations`).then((r) => r.json())
      return {
        facts: facts.facts?.length || 0,
        history: facts.fact_history?.length || 0,
        questions: facts.questions?.length || 0,
        conflicts: facts.conflicts?.length || 0,
        verification: Boolean(facts.verification),
        escalations: esc.counts || {},
      }
    }, base)
    check('facts API 有 active + history', api.facts >= 1 && api.history >= 2, JSON.stringify(api))
    check('facts API 有缺口/冲突/回验', api.questions >= 2 && api.conflicts >= 1 && api.verification)
    check('escalations API 有计数', api.escalations.conflicts >= 1 && api.escalations.questions >= 2, JSON.stringify(api.escalations))

    const mobile = await browser.newContext({ viewport: { width: 390, height: 844 } })
    const mobilePage = await mobile.newPage()
    await mobilePage.goto(`${base}/wiki/${encodeURIComponent(slug)}`, { waitUntil: 'networkidle' })
    const overflow = await mobilePage.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
    check('移动端无横向溢出', overflow <= 2, `overflow=${overflow}px`)
    await mobilePage.screenshot({ path: join(shots, 'mobile-article.png'), fullPage: true })
    await mobile.close()
  } catch (error) {
    check('验收流程未抛异常', false, error && error.message ? error.message : String(error))
  } finally {
    if (browser) await browser.close().catch(() => {})
    if (server) {
      server.kill('SIGTERM')
      await new Promise((resolve) => setTimeout(resolve, 400))
      if (server.exitCode === null) server.kill('SIGKILL')
    }
    rmSync(root, { recursive: true, force: true })
  }
  const passed = results.filter((item) => item.ok).length
  console.log(`\n${passed}/${results.length} passed`)
  for (const item of results.filter((entry) => !entry.ok)) console.log(`FAILED: ${item.name}${item.detail ? ` — ${item.detail}` : ''}`)
  process.exit(results.every((item) => item.ok) ? 0 : 1)
}

main().catch((error) => {
  console.error('[wiki-v3] fatal:', error)
  process.exit(1)
})
