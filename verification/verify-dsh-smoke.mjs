#!/usr/bin/env node
/**
 * 真实 DSH 面板只读冒烟（可选，需要运行中的 DSH 与登录 token）。
 *
 * 只做：登录 → 侧栏「知识库」→ /kb iframe → 嵌入 Wiki 加载。不点报告、不保存、
 * 不提问，不改变知识库状态；用于验证宿主反代、登录闸门和 iframe 嵌入在真实 DSH
 * 页面里可达。完整 UI 回归仍以 verify-app.mjs 为准。
 *
 * 用法：
 *   node verification/verify-dsh-smoke.mjs --url "https://<host>/?token=..." [--out D]
 *   node verification/verify-dsh-smoke.mjs --url-file verification/.dsh-url [--out D]
 *   （--url-file 可避免 token 出现在命令行/日志里；该文件不要提交。）
 *
 * 环境：KB_CHROMIUM 或 CHROME_PATH 指向 Chromium；依赖仓库 node_modules 里的 playwright。
 */

import { createRequire } from 'node:module'
import { existsSync, mkdirSync, readFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const REPO = resolve(HERE, '..')
const MODULES_DIR = process.env.DSH_KB_PLAYWRIGHT_MODULES || join(REPO, 'node_modules')
let require
try {
  require = createRequire(join(MODULES_DIR, 'noop.js'))
  require('playwright')
} catch {
  console.error('没找到 playwright：先在仓库根目录安装依赖（见 docs/verify.md）')
  process.exit(2)
}
const { chromium } = require('playwright')

const args = process.argv.slice(2)
function arg(name, fallback = '') {
  const index = args.indexOf(`--${name}`)
  return index === -1 ? fallback : args[index + 1] ?? fallback
}

function sanitize(value) {
  return String(value ?? '').replace(/token=[A-Za-z0-9_-]+/g, 'token=<redacted>')
}

const results = []
function check(name, ok, detail = '') {
  results.push({ name, ok: !!ok })
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` — ${sanitize(detail)}` : ''}`)
}

async function main() {
  let url = arg('url')
  const urlFile = arg('url-file')
  if (!url && urlFile) {
    const path = resolve(process.cwd(), urlFile)
    try {
      url = readFileSync(path, 'utf8').trim()
    } catch {
      check('读取登录 URL 文件', false, path)
      process.exitCode = 2
      return
    }
  }
  if (!url) {
    check('提供 --url 或 --url-file', false)
    process.exitCode = 2
    return
  }
  try {
    const parsed = new URL(url)
    if (!/^https?:$/.test(parsed.protocol)) throw new Error('protocol')
  } catch {
    check('登录 URL 合法', false, '必须是 http(s) URL')
    process.exitCode = 2
    return
  }
  const outDir = arg('out')
  if (outDir) mkdirSync(outDir, { recursive: true })
  const executablePath = process.env.KB_CHROMIUM || process.env.CHROME_PATH || ''
  if (executablePath && !existsSync(executablePath)) {
    check('Chromium 可执行文件存在', false, executablePath)
    process.exitCode = 2
    return
  }
  const launchOptions = { headless: true, args: ['--no-sandbox'] }
  if (executablePath) launchOptions.executablePath = executablePath
  let browser = null
  try {
    browser = await chromium.launch(launchOptions)
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const page = await context.newPage()
    const pluginErrors = []
    page.on('console', (message) => {
      if (message.type() !== 'error') return
      const location = message.location()?.url || ''
      if (/\/kb\//.test(location) || /dsh-kb/i.test(message.text())) {
        pluginErrors.push(sanitize(`${message.text()} @ ${location}`))
      }
    })
    page.on('pageerror', (error) => {
      const text = String(error?.stack || error?.message || '')
      if (/\/kb\//.test(text) || /dsh-kb/i.test(text)) {
        pluginErrors.push(sanitize(`pageerror: ${error.message}`))
      }
    })
    page.on('requestfailed', (request) => {
      if (!/\/kb\//.test(request.url())) return
      const reason = (request.failure() && request.failure().errorText) || ''
      if (!reason.includes('ERR_ABORTED')) pluginErrors.push(sanitize(`requestfailed ${request.url()} ${reason}`))
    })

    await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 60000 })
    await page.waitForTimeout(2500)
    await page.keyboard.press('Escape')
    await page.waitForTimeout(500)

    let entryVisible = false
    let kbEntry = page.locator('[data-dsh-panel-entry="kb"]').first()
    try {
      await kbEntry.waitFor({ state: 'visible', timeout: 30000 })
      entryVisible = true
    } catch {
      kbEntry = page.locator('button:has-text("知识库"), .sidebar-panel-row:has-text("知识库")').first()
      try {
        await kbEntry.waitFor({ state: 'visible', timeout: 5000 })
        entryVisible = true
      } catch {}
    }
    check('侧栏出现「知识库」入口', entryVisible)
    if (!entryVisible) {
      if (outDir) await page.screenshot({ path: join(outDir, 'dsh-panel-failed.png') }).catch(() => {})
      throw new Error('找不到知识库侧栏入口')
    }
    await kbEntry.click()

    const frameHandle = await page.waitForSelector('iframe[data-dsh-kb-frame]', { timeout: 30000 })
    const frameAttr = await frameHandle.getAttribute('src')
    const frame = await frameHandle.contentFrame()
    check('主面板挂载 /kb/ iframe', frameAttr === '/kb/' && !!frame, frameAttr || 'no-frame')
    if (!frame) throw new Error('iframe 不可访问')
    await frame.waitForSelector('#kb-search', { state: 'visible', timeout: 30000 })
    // 列表由前端异步拉取；等首屏卡片出来再断言，避免把加载中误判成空库/鉴权失败。
    await frame.waitForSelector('#kb-list .kb-item', { state: 'attached', timeout: 30000 }).catch(() => {})
    const kbState = await frame.evaluate(() => ({
      path: location.pathname,
      cards: document.querySelectorAll('.kb-item').length,
      version: document.getElementById('kb-side-version')?.textContent || '',
      text: (document.body.innerText || '').slice(0, 300),
    }))
    check('iframe 内加载知识库 UI（非鉴权错误页）',
      kbState.path.startsWith('/kb/') && kbState.cards > 0 &&
      !/authentication required|unauthorized/i.test(kbState.text),
      `cards=${kbState.cards} version=${kbState.version}`)
    check('iframe 内渲染知识库版本', /^v\d+\.\d+\.\d+$/.test(kbState.version.trim()), kbState.version)

    await frame.click('#kb-wiki-entry')
    await frame.waitForSelector('#kb-explore-view:not(.bl-hidden)', { timeout: 15000 })
    const exploreHandle = await frame.waitForSelector('#kb-explore-frame', { timeout: 15000 })
    const exploreFrame = await exploreHandle.contentFrame()
    if (exploreFrame) await exploreFrame.waitForSelector('#wiki-items', { timeout: 30000 })
    const wiki = exploreFrame
      ? await exploreFrame.evaluate(() => ({
        path: location.pathname,
        cards: document.querySelectorAll('.wiki-item').length,
        embedded: document.documentElement.classList.contains('vk-embedded'),
      }))
      : null
    check('真实 DSH 内嵌 Wiki 可加载', !!wiki && wiki.path.includes('/wiki/') && wiki.cards > 0 && wiki.embedded,
      wiki ? JSON.stringify(wiki) : 'no-frame')

    if (outDir) {
      await page.screenshot({ path: join(outDir, 'dsh-panel-smoke.png'), fullPage: false })
    }
    check('插件相关 console / request 错误为空', pluginErrors.length === 0, pluginErrors.slice(0, 3).join(' | '))
  } catch (error) {
    check('只读宿主冒烟未抛异常', false, error?.message ? sanitize(error.message) : 'unknown')
  } finally {
    try { if (browser) await browser.close() } catch {}
  }

  const passed = results.filter((item) => item.ok).length
  const failed = results.length - passed
  console.log(`\n${passed}/${results.length} passed`)
  if (failed) process.exitCode = 1
}

main().catch((error) => {
  console.error(sanitize(error?.message || error))
  process.exitCode = 2
})
