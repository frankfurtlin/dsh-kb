#!/usr/bin/env node
/**
 * dsh-kb 在真实 DSH Web GUI 里的验收（Playwright + chromium headless）。
 *
 * 覆盖：侧栏「知识库」行 → 主面板 iframe /kb/ → 新 UI（左导航计数、卡片、搜索高亮、
 * 分类筛选、详情抽屉、自动已读）→ 本插件相关 console error 为空 → 截图留档。
 *
 * 用法：
 *   TOKEN=$(journalctl -u deepseek-harness --no-pager --since today | grep -o 'token=[A-Za-z0-9_-]*' | tail -1)
 *   node verification/verify-dsh.mjs --url "http://127.0.0.1:3080/?$TOKEN" --allow-writes
 *
 * 注意：本脚本会切换报告公开标记、触发已读、调用真实模型，只能对隔离 DSH 实例运行。
 * 没有 --allow-writes 会在启动浏览器前直接拒绝；只读真机检查用 verify-dsh-smoke.mjs。
 */
import { createRequire } from 'node:module'
import { existsSync, readdirSync } from 'node:fs'
import { mkdir } from 'node:fs/promises'
import { homedir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

// playwright 是本仓库的 devDependency（npm i 后装在 ./node_modules）。
// 解析顺序：DSH_KB_PLAYWRIGHT_MODULES（显式覆盖）→ 仓库自带 node_modules。
const HERE = dirname(fileURLToPath(import.meta.url))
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

const args = process.argv.slice(2)
function arg(name, fallback) {
  const index = args.indexOf(`--${name}`)
  return index === -1 ? fallback : args[index + 1] ?? fallback
}
const URL = arg('url')
if (!URL) {
  console.error('缺少 --url "http://127.0.0.1:3080/?token=..."')
  process.exit(2)
}
if (!args.includes('--allow-writes')) {
  console.error(
    '拒绝运行：verify-dsh.mjs 会修改知识库状态并调用模型，只能用于隔离 DSH 实例。\n' +
    '确认后加 --allow-writes；只读真机检查请用 verification/verify-dsh-smoke.mjs。'
  )
  process.exit(2)
}
const OUT = arg('out', join(dirname(fileURLToPath(import.meta.url)), 'shots'))
await mkdir(OUT, { recursive: true })

const results = []
function check(name, ok, detail = '') {
  results.push({ name, ok: Boolean(ok), detail })
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` — ${detail}` : ''}`)
}
const pluginErrorPattern = /(dsh-kb|\/kb\/)/i

const browser = await launchBrowser()
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const page = await context.newPage()
const consoleErrors = []
page.on('console', (message) => {
  if (message.type() !== 'error') return
  const location = message.location()?.url || ''
  if (pluginErrorPattern.test(location)) consoleErrors.push(`${message.text()} @ ${location}`)
})
page.on('requestfailed', (request) => {
  const reason = (request.failure() && request.failure().errorText) || ''
  // 导航/切面板会主动取消在途 fetch（net::ERR_ABORTED），不算插件错误
  if (reason.includes('ERR_ABORTED')) return
  if (pluginErrorPattern.test(request.url())) consoleErrors.push(`requestfailed ${request.url()} ${reason}`)
})

async function waitForFrame() {
  for (let attempt = 0; attempt < 60; attempt += 1) {
    const frame = page.frames().find((candidate) => candidate.url().includes('/kb/'))
    if (frame) {
      try {
        await frame.waitForSelector('.kb-item', { timeout: 1500 })
        return frame
      } catch {}
    }
    await page.waitForTimeout(250)
  }
  return null
}

try {
  check('匿名 /kb/ 被 DSH 拦下', (await context.request.get('http://127.0.0.1:3080/kb/')).status() === 401)

  await page.goto(URL, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(3000)
  await page.keyboard.press('Escape')
  await page.waitForTimeout(600)

  const kbRow = page.locator('[data-dsh-panel-entry="kb"], .sidebar-panel-row, button:has-text("知识库")').first()
  await kbRow.waitFor({ state: 'visible', timeout: 15_000 }).catch(() => {})
  check('侧栏出现「知识库」', await kbRow.isVisible().catch(() => false))
  await kbRow.click()
  await page.waitForTimeout(2000)

  const frameElement = page.locator('iframe[data-dsh-kb-frame]').first()
  check('主面板挂载 k b iframe',
    (await frameElement.count()) > 0 && (await frameElement.getAttribute('src')) === '/kb/',
    await frameElement.getAttribute('src'))

  const frame = await waitForFrame()
  check('iframe 内渲染知识库新 UI', Boolean(frame))
  if (frame) {
    check('iframe URL 为 /kb/ 前缀', frame.url().includes('/kb/'), frame.url())
    const cards = await frame.locator('.kb-item').count()
    const tree = await frame.evaluate(() => fetch('api/kb/tree').then((response) => response.json()))
    check('首屏卡片数与 total 一致', cards === Math.min(tree.total, 20), `cards=${cards} total=${tree.total}`)
    check('左导航计数渲染', (await frame.locator('#count-all').innerText()) === String(tree.total),
      await frame.locator('#count-all').innerText())
    const cats = await frame.locator('#kb-cats .kb-cat').count()
    check('分类列表渲染', cats === tree.categories.length + 1, `${cats} vs ${tree.categories.length + 1}`)

    await frame.fill('#kb-search', '铝业')
    // 首次混合检索会懒加载本地向量模型，给足时间（后续查询 <100ms）
    await frame.waitForFunction(
      () => document.querySelectorAll('.kb-item mark').length > 0,
      null,
      { timeout: 30000 },
    ).catch(() => {})
    const marks = await frame.locator('.kb-item mark').count()
    check('iframe 内搜索「铝业」并有高亮', marks > 0, `marks=${marks}`)
    await frame.fill('#kb-search', 'zzz-no-such-keyword')
    await frame.waitForFunction(
      () => document.querySelector('#kb-result')?.textContent?.includes('没有结果'),
      null,
      { timeout: 15000 },
    ).catch(() => {})
    const emptyLabel = await frame.locator('#kb-result').innerText()
    check('P0-1 真实面板：垃圾词返回「没有结果」', emptyLabel.includes('没有结果'), emptyLabel)
    await frame.click('#kb-search-clear')
    await page.waitForTimeout(600)

    await frame.click('#kb-cats .kb-cat[data-cat="个股分析"]')
    await page.waitForTimeout(700)
    const catCards = await frame.locator('.kb-item').count()
    check('iframe 内分类筛选「个股分析」', catCards > 0 && catCards <= 20, `cards=${catCards}`)
    await frame.click('#kb-cats .kb-cat[data-cat=""]')
    await page.waitForTimeout(600)

    const unreadBefore = Number(await frame.locator('#count-unread').innerText())
    await frame.click('.kb-item.is-unread .kb-item-open >> nth=0')
    await frame.waitForSelector('#kb-drawer:not(.bl-hidden)')
    await page.waitForTimeout(700)
    const drawerTitle = (await frame.locator('#kb-drawer-title').innerText()).trim()
    const drawerText = await frame.locator('#kb-drawer-body').innerText()
    check('iframe 内详情抽屉打开且有内容', drawerTitle.length > 0 && drawerText.length > 60,
      `${drawerTitle.slice(0, 20)} len=${drawerText.length}`)
    const unreadAfter = Number(await frame.locator('#count-unread').innerText())
    check('抽屉打开自动已读', unreadAfter === unreadBefore - 1, `${unreadBefore} → ${unreadAfter}`)
    // P1-1：iframe 内抽屉焦点陷阱
    let trapped = 0
    for (let i = 0; i < 20; i++) {
      await page.keyboard.press('Tab')
      const inside = await frame.evaluate(() => document.getElementById('kb-drawer').contains(document.activeElement))
      if (inside) trapped += 1
    }
    check('P1-1 iframe 内抽屉焦点不逃逸（20 次 Tab）', trapped === 20, `inside=${trapped}`)
    await page.screenshot({ path: join(OUT, '07-dsh-kb-panel.png'), fullPage: true })
    await page.keyboard.press('Escape')
    await page.waitForTimeout(300)
    check('P1-1 Esc 关闭抽屉', await frame.locator('#kb-drawer').evaluate((el) => el.classList.contains('bl-hidden')))

    // P6：公开分享（匿名只读外链）—— 状态自适应：按当前按钮 aria-pressed 决定断言方向
    await frame.click('.kb-item-open >> nth=0')
    await frame.waitForSelector('#kb-drawer:not(.bl-hidden)')
    await page.waitForTimeout(500)
    check('抽屉有公开分享按钮', (await frame.locator('#kb-drawer-public').count()) === 1)
    const pressed = (await frame.getAttribute('#kb-drawer-public', 'aria-pressed')) === 'true'
    if (pressed) {
      // 当前已公开：先取消，验证复制按钮消失
      await frame.click('#kb-drawer-public')
      await page.waitForTimeout(900)
      check('取消公开后复制按钮消失', (await frame.locator('#kb-drawer-copy').count()) === 0)
      await frame.click('#kb-drawer-public')
      await page.waitForTimeout(900)
    } else {
      await frame.click('#kb-drawer-public')
      await page.waitForTimeout(900)
    }
    check('公开后出现复制链接按钮', (await frame.locator('#kb-drawer-copy').count()) === 1)
    await page.screenshot({ path: join(OUT, '11-dsh-public.png'), fullPage: true })
    // 复位：取消公开，验证回到未公开态
    await frame.click('#kb-drawer-public')
    await page.waitForTimeout(900)
    check('取消公开后复制按钮消失', (await frame.locator('#kb-drawer-copy').count()) === 0)
    const kbApi = 'http://127.0.0.1:8816'
    const st = await (await fetch(kbApi + '/api/kb/public')).json()
    for (const path of st.paths || []) {
      await fetch(kbApi + '/api/kb/public', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path, public: false }),
      })
    }
    await frame.click('.kb-drawer-foot button')
    await page.waitForTimeout(300)
    const sideHint = await frame.locator('#kb-side-hint').innerText()
    check('P2-7 iframe 内显示索引时间', /索引于/.test(sideHint), sideHint)
    // P2-6：? 打开快捷键帮助、Esc 关闭、j 移动列表光标
    await frame.evaluate(() => document.body.dispatchEvent(new KeyboardEvent('keydown', { key: '?', bubbles: true })))
    await page.waitForTimeout(300)
    check('P2-6 iframe 内 ? 打开快捷键帮助', (await frame.locator('#kb-help').count()) === 1)
    await page.evaluate(() => window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })))
    await frame.evaluate(() => document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })))
    await page.waitForTimeout(200)
    check('P2-6 iframe 内 Esc 关闭快捷键帮助', (await frame.locator('#kb-help').count()) === 0)
    await frame.evaluate(() => document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'j', bubbles: true })))
    await page.waitForTimeout(200)
    check('P2-6 iframe 内 j 键移动列表光标', (await frame.locator('.kb-item.is-cursor').count()) === 1)
    await page.screenshot({ path: join(OUT, '29-dsh-help.png'), fullPage: true })

    // P3：AI 问答面板（iframe 内，真实调模型，较慢）
    // v0.27：右侧问答栏常驻，工具栏不再有「问 AI」按钮；窄屏是浮层，直接调用打开
    await frame.evaluate(() => kbAskOpen())
    await frame.waitForSelector('#kb-ask-input', { state: 'visible', timeout: 10000 })
    await frame.fill('#kb-ask-input', '最近市场全景报告里有哪些风险信号？')
    const askStarted = Date.now()
    await frame.click('#kb-ask-submit')
    // 流式：先出「资料速览」（引用已定），答案随后逐段到达
    await frame.waitForSelector('#kb-ask-result .kb-ask-brief', { timeout: 30000 })
    const briefMs = Date.now() - askStarted
    const briefCount = await frame.locator('#kb-ask-result .kb-ask-brief li').count()
    check('iframe 内 AI 问答先给出资料来源（<5s）', briefMs < 5000 && briefCount > 0,
      `brief=${briefMs}ms cites=${briefCount}`)
    await frame.waitForSelector('#kb-ask-result .kb-ask-answer, #kb-ask-result .kb-ask-error', { timeout: 150000 })
    await frame.waitForFunction(
      () => {
        const node = document.querySelector('#kb-ask-result .kb-ask-answer')
        return !!node && (node.textContent || '').trim().length > 80
      },
      null,
      { timeout: 150000 },
    )
    // 流式：最终态才有 .kb-ask-cites；流式过程中引用在「资料速览」里
    await frame.waitForFunction(
      () => document.querySelectorAll('#kb-ask-result .kb-ask-cites li').length > 0,
      null,
      { timeout: 150000 },
    )
    const askText = (await frame.locator('#kb-ask-result').innerText()).trim()
    const citeCount = await frame.locator('#kb-ask-result .kb-ask-cites li').count()
    const askHint = (await frame.locator('#kb-ask-hint').innerText()).trim()
    check('iframe 内 AI 问答流式返回答案与引用', askText.length > 80 && citeCount > 0 && /首字/.test(askHint),
      `len=${askText.length} cites=${citeCount} hint=${askHint.slice(0, 40)}`)
    await page.screenshot({ path: join(OUT, '10-dsh-ask.png'), fullPage: true })

    // P5：周报面板（iframe 内）
    await frame.click('#kb-digest-entry')
    await frame.waitForSelector('#kb-digest:not(.bl-hidden)', { timeout: 10000 })
    await frame.waitForSelector('#kb-digest-body .kb-digest-meta', { timeout: 120000 })
    const digestText = await frame.locator('#kb-digest-body').innerText()
    check('iframe 内周报面板展示概览', digestText.includes('篇报告'), digestText.slice(0, 50).replace(/\s+/g, ' '))
    check('P2-4 iframe 内周报显示新鲜度', /生成于|今天已生成|新增/.test(digestText), digestText.slice(0, 120).replace(/\s+/g, ' '))
    await page.screenshot({ path: join(OUT, '09-dsh-digest.png'), fullPage: true })
    await frame.click('#kb-digest .kb-ask-foot .kb-btn-primary')
    await page.waitForTimeout(300)
  }

  // P12：知识图谱与 LLM Wiki 是两个入口，分别验证（图谱可浏览；Wiki 为占位层）
  await frame.click('#kb-graph-entry')
  await page.waitForTimeout(1500)
  const graphFrame = page.frames().find((item) => item.url().includes('/kb/graph/'))
  const graphTitle = graphFrame ? await graphFrame.title() : ''
  const graphLinks = graphFrame ? await graphFrame.locator('a[href]').count() : 0
  check('iframe 内打开知识图谱页', Boolean(graphFrame) && graphTitle.includes('知识图谱') && graphLinks > 10,
    `title=${graphTitle} links=${graphLinks}`)
  await page.screenshot({ path: join(OUT, '20-dsh-graph.png'), fullPage: true })

  // P13+：图谱可视化画布
  if (graphFrame) {
    await graphFrame.goto(`${new globalThis.URL(URL).origin}/kb/graph/canvas`, { waitUntil: 'domcontentloaded' })
    await page.waitForTimeout(2200)
    const canvasEl = await graphFrame.locator('#kb-canvas').count()
    const canvasPainted = canvasEl
      ? await graphFrame.evaluate(() => {
          const el = document.getElementById('kb-canvas')
          if (!el || !el.width || !el.height) return 0
          return el.toDataURL('image/png').length
        })
      : 0
    const canvasMeta = canvasEl ? await graphFrame.locator('#kb-meta').innerText() : ''
    check('图谱画布渲染出节点与边', canvasPainted > 8000 && /个节点/.test(canvasMeta),
      `canvas=${canvasPainted} meta=${canvasMeta.slice(0, 40)}`)
    await page.screenshot({ path: join(OUT, '22-dsh-graph-canvas.png'), fullPage: true })
  } else {
    check('图谱画布渲染出节点与边', false, '知识图谱 iframe 未找到')
  }

  // P13：进入 LLM Wiki 文章层（uke 层已由后台/CLI 生成，验证卡片与文章页引用）
  if (graphFrame) {
    await graphFrame.goto(`${new globalThis.URL(URL).origin}/kb/`, { waitUntil: 'domcontentloaded' })
    await graphFrame.waitForSelector('#kb-wiki-entry', { timeout: 15000 })
    await graphFrame.click('#kb-wiki-entry')
    await page.waitForTimeout(1500)
    let wikiFrame = page.frames().find((item) => item.url().includes('/kb/wiki/'))
    if (!wikiFrame) {
      await graphFrame.goto(`${new globalThis.URL(URL).origin}/kb/wiki/`, { waitUntil: 'domcontentloaded' })
      wikiFrame = graphFrame
    }
    const cards = wikiFrame.locator('.card').count ? await wikiFrame.locator('.card').count() : 0
    const wikiText = await wikiFrame.locator('body').innerText()
    check('iframe 内 LLM Wiki 索引显示文章卡片', cards > 0 && wikiText.includes('LLM Wiki'),
      `cards=${cards}`)
    if (cards > 0) {
      await wikiFrame.locator('.card h3 a').first().click()
      await page.waitForTimeout(1200)
      const articleHtml = await wikiFrame.content()
      const cites = await wikiFrame.locator('sup.cite a').count()
      check('LLM Wiki 文章页带 [n] 引用与来源列表',
        articleHtml.includes('来源') && cites > 0, `cites=${cites}`)
      const tocLinks = await wikiFrame.locator('.toc a').count()
      const readbar = await wikiFrame.locator('#readbar-i').count()
      check('P2-3 文章页有目录与阅读进度条', tocLinks > 0 && readbar === 1, `toc=${tocLinks} bar=${readbar}`)
      await wikiFrame.evaluate(() => window.scrollTo(0, document.body.scrollHeight))
      await page.waitForTimeout(400)
      const barWidth = readbar ? await wikiFrame.locator('#readbar-i').evaluate((el) => el.style.width) : ''
      check('P2-3 滚动后阅读进度增长', /%$/.test(barWidth) && parseFloat(barWidth) > 0, `width=${barWidth}`)
      await page.screenshot({ path: join(OUT, '30-dsh-wiki-toc.png'), fullPage: false })
      await page.screenshot({ path: join(OUT, '21-dsh-wiki-article.png'), fullPage: true })
    } else {
      check('LLM Wiki 文章页带 [n] 引用与来源列表', false, '没有可点击的文章卡片')
      await page.screenshot({ path: join(OUT, '21-dsh-wiki-empty.png'), fullPage: true })
    }
  } else {
    check('iframe 内 LLM Wiki 索引显示文章卡片', false, '知识图谱 iframe 未找到，无法回到面板')
  }
  // P13+：检索结果里混排 LLM Wiki 文章
  if (graphFrame) {
    await graphFrame.goto(`${new globalThis.URL(URL).origin}/kb/`, { waitUntil: 'domcontentloaded' })
    await graphFrame.waitForSelector('#kb-search', { timeout: 15000 })
    await graphFrame.fill('#kb-search', '资金流向')
    // 搜索防抖 250ms + 混合检索（含文章/节点）；给足渲染时间，必要时重试一次
    let wikiCards = 0
    let articleCards = 0
    for (let attempt = 0; attempt < 3 && wikiCards + articleCards === 0; attempt++) {
      await page.waitForTimeout(2500)
      wikiCards = await graphFrame.locator('.kb-badge-wiki').count()
      articleCards = await graphFrame.locator('.kb-item-doc').count()
      if (wikiCards + articleCards === 0) {
        await graphFrame.fill('#kb-search', '')
        await graphFrame.fill('#kb-search', '资金流向')
      }
    }
    check('搜索混排 LLM Wiki 文章卡片', wikiCards > 0 || articleCards > 0,
      `wikiBadges=${wikiCards} docCards=${articleCards}`)
    await page.screenshot({ path: join(OUT, '23-dsh-search-wiki.png'), fullPage: true })
  } else {
    check('搜索混排 LLM Wiki 文章卡片', false, '知识图谱 iframe 未找到')
  }

  await page.goto(URL)
  await page.waitForTimeout(600)

  check('本插件相关 console error 为空', consoleErrors.length === 0, consoleErrors.slice(0, 3).join(' | '))
} catch (error) {
  check('验收流程未抛异常', false, error && error.stack ? error.stack.split('\n')[0] : String(error))
} finally {
  await browser.close()
}

const passed = results.filter((item) => item.ok).length
const failed = results.length - passed
console.log(`\n${passed}/${results.length} passed; artifacts: ${OUT}`)
for (const item of results.filter((entry) => !entry.ok)) console.log(`FAILED: ${item.name}${item.detail ? ` — ${item.detail}` : ''}`)
process.exit(failed === 0 ? 0 : 1)
