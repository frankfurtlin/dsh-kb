#!/usr/bin/env node
/**
 * dsh-kb 真实 AI 链路冒烟（可选，不跑在 CI / 默认验收里）。
 *
 * 单测和浏览器验收都把模型 stub 掉；本脚本用临时索引 + 临时报告目录拉起
 * 一个后端，通过宿主 AI 桥真实提问一次，再验证同问缓存命中与轮次落库。
 * 不写生产索引、不碰生产报告，不打印密钥。
 *
 * 前提：
 *  - DSH Web 正在运行（默认 http://127.0.0.1:3080）且 AI 桥可用；
 *  - `server/.ai-secret` 存在（可用 KB_AI_SECRET_FILE 覆盖）；
 *  - 仓库依赖已安装（`.venv` 与 node_modules/playwright 不需要，Playwright 本脚本不用）。
 *
 * 用法：node verification/verify-live.mjs
 * 可选环境变量：DSH_KB_PYTHON、KB_AI_URL、KB_AI_SECRET_FILE、KB_LIVE_PORT。
 * 退出码：0 全部通过，1 有 FAIL，2 环境未准备/启动失败。
 */

import { spawn } from 'node:child_process'
import { existsSync, mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const REPO = resolve(HERE, '..')
const SERVER_DIR = join(REPO, 'server')
const PYTHON = process.env.DSH_KB_PYTHON || join(REPO, '.venv', 'bin', 'python')
const PORT = Number(process.env.KB_LIVE_PORT || 8919)
const ORIGIN = `http://127.0.0.1:${PORT}`
const SECRET_FILE = process.env.KB_AI_SECRET_FILE || join(SERVER_DIR, '.ai-secret')
const AI_URL = process.env.KB_AI_URL || 'http://127.0.0.1:3080/kb/_internal/ai'
const ASK_TIMEOUT_MS = 200_000

const results = []
let serverLog = ''

function check(name, ok, detail = '') {
  results.push({ name, ok: !!ok })
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` — ${detail}` : ''}`)
}

function fail(name, detail) {
  results.push({ name, ok: false })
  console.log(`FAIL ${name}${detail ? ` — ${detail}` : ''}`)
}

async function waitForServer(url, timeoutMs = 30_000) {
  const started = Date.now()
  while (Date.now() - started < timeoutMs) {
    try {
      const response = await fetch(url)
      if (response.ok) return true
    } catch {}
    await new Promise((resolvePromise) => setTimeout(resolvePromise, 250))
  }
  return false
}

async function api(path, options = {}) {
  const response = await fetch(ORIGIN + path, options)
  let data = null
  try { data = await response.json() } catch {}
  return { status: response.status, data }
}

function parseSse(text) {
  const events = []
  for (const frame of String(text || '').split('\n\n')) {
    let kind = ''
    let data = ''
    for (const line of frame.split('\n')) {
      if (line.startsWith('event: ')) kind = line.slice(7).trim()
      else if (line.startsWith('data: ')) data += line.slice(6)
    }
    if (!kind || !data) continue
    try { events.push({ kind, data: JSON.parse(data) }) } catch { events.push({ kind, data: null }) }
  }
  return events
}

function writeReports(root) {
  const dir = join(root, '20261230')
  mkdirSync(dir, { recursive: true })
  writeFileSync(join(dir, 'live-mars.html'), `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
<title>实时验收：火星采样返回计划</title></head><body>
<h1>火星采样返回计划</h1>
<p>火星采样返回计划在哪一年把样本送回地球？公开计划表显示，火星采样返回任务的样本返回舱预计在 2031 年抵达地球，任务总预算为 120 亿美元。</p>
<p>项目由三台探测器协同完成，采样工作预计在 2029 年开始。</p>
</body></html>`, 'utf8')
  writeFileSync(join(dir, 'live-ocean.html'), `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
<title>实时验收：深海观测网络</title></head><body>
<h1>深海观测网络二期</h1>
<p>深海观测网络二期计划在 2027 年完成 24 个观测站部署，覆盖三个海盆。</p>
</body></html>`, 'utf8')
}

async function main() {
  if (!existsSync(PYTHON)) {
    fail('后端解释器存在', `${PYTHON} 不存在`)
    process.exitCode = 2
    return
  }
  if (!existsSync(SECRET_FILE)) {
    fail('AI 桥密钥存在', `未找到 ${SECRET_FILE}；请先用 DSH 加载过 dsh-kb`)
    process.exitCode = 2
    return
  }
  const temp = mkdtempSync(join(tmpdir(), 'dsh-kb-live-'))
  const reportsDir = join(temp, 'reports')
  writeReports(reportsDir)
  const env = {
    ...process.env,
    KB_DATA_DIR: join(temp, 'data'),
    KB_REPORTS_DIR: reportsDir,
    KB_GRAPH_DIR: join(temp, 'graph'),
    KB_WIKI_DIR: join(temp, 'wiki'),
    KB_WIKI_ARTICLES_DIR: join(temp, 'wiki'),
    KB_BLOB_DIR: join(temp, 'blobs'),
    KB_BLOB_KEY_FILE: join(temp, 'kb-blob.key'),
    KB_COS_ENV: join(temp, 'no-cos.env'),
    KB_EMBED_ENABLED: '0',
    KB_AI_AUTO: '0',
    KB_AI_ON_INGEST: '0',
    KB_AI_URL: AI_URL,
    KB_AI_SECRET_FILE: SECRET_FILE,
    KB_GRAPH_AUTO: '0',
    KB_WIKI_AUTO: '0',
    KB_GRAPH_MIN_REPORTS: '1',
    KB_WIKI_MIN_REPORTS: '2',
  }
  const child = spawn(
    PYTHON,
    ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(PORT), '--log-level', 'warning'],
    { cwd: SERVER_DIR, env, stdio: ['ignore', 'pipe', 'pipe'] },
  )
  child.stdout.on('data', (chunk) => { serverLog += chunk.toString() })
  child.stderr.on('data', (chunk) => { serverLog += chunk.toString() })
  try {
    const up = await waitForServer(ORIGIN + '/healthz')
    check('临时后端启动', up, up ? ORIGIN : serverLog.slice(-400))
    if (!up) {
      process.exitCode = 2
      return
    }

    const question = '火星采样返回计划在哪一年把样本送回地球？'
    const firstSession = `live-${Date.now()}-a`
    const request = {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ question, scope: 'all', session_id: firstSession }),
      signal: AbortSignal.timeout(ASK_TIMEOUT_MS),
    }
    let events = []
    const response = await fetch(ORIGIN + '/api/kb/ask/stream', request)
    const text = await response.text()
    if (response.ok) {
      events = parseSse(text)
    } else {
      check('真实模型 SSE 请求返回 200', false, `HTTP ${response.status} ${text.slice(0, 200)}`)
    }
    const done = events.filter((item) => item.kind === 'done').pop()
    const errorEvent = events.filter((item) => item.kind === 'error').pop()
    const doneData = done?.data || null
    check(
      '真实模型 SSE 完成（无 error / 有非空答案）',
      !errorEvent && !!doneData?.answer && String(doneData.answer).trim().length > 0,
      errorEvent ? String(errorEvent.data?.error || '') : (doneData?.answer || text).slice(0, 120),
    )
    const citationsEvent = events.filter((item) => item.kind === 'citations').pop()?.data
    const citations = doneData?.citations || citationsEvent?.citations || []
    const trace = doneData?.trace || {}
    check(
      '真实模型回答带引用与四步检索轨迹',
      Array.isArray(citations) && citations.length >= 1 &&
      Array.isArray(trace.steps) && trace.steps.length >= 4 &&
      trace.source === 'model' &&
      doneData?.citation_check && Array.isArray(doneData.citation_check.cited),
      `citations=${Array.isArray(citations) ? citations.length : '?'} steps=${trace.steps?.length || 0} cited=${JSON.stringify(doneData?.citation_check?.cited || [])}`,
    )
    check('真实模型依据临时报告事实作答', String(doneData?.answer || '').includes('2031'),
      String(doneData?.answer || '').slice(0, 120))

    if (doneData?.turn_id) {
      const turns = await api(`/api/kb/qa/turns?session_id=${encodeURIComponent(firstSession)}`)
      const rows = turns.data?.turns || []
      check('真实问答轮次落库', rows.length === 1 && rows[0].id === doneData.turn_id &&
        rows[0].trace?.source === 'model', `turn_id=${doneData.turn_id} rows=${rows.length}`)
    } else {
      fail('真实问答轮次落库', 'done 事件没有 turn_id')
    }

    const secondSession = `live-${Date.now()}-b`
    const cached = await api('/api/kb/ask', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ question, scope: 'all', session_id: secondSession }),
      signal: AbortSignal.timeout(ASK_TIMEOUT_MS),
    })
    const cachedData = cached.data || {}
    check('同问新会话命中自动缓存（不调用模型）',
      cached.status === 200 && cachedData.ok === true && cachedData.cached === true &&
      cachedData.cache_kind === 'cache' && cachedData.model === '' &&
      cachedData.answer === doneData?.answer,
      `cached=${cachedData.cached} kind=${cachedData.cache_kind} model=${JSON.stringify(cachedData.model)}`)
  } catch (error) {
    fail('真实模型冒烟未抛异常', String(error?.message || error).slice(0, 300))
  } finally {
    try { child.kill('SIGTERM') } catch {}
    await new Promise((resolvePromise) => {
      if (child.exitCode !== null || child.signalCode !== null) return resolvePromise()
      const timer = setTimeout(() => { try { child.kill('SIGKILL') } catch {} resolvePromise() }, 3000)
      child.once('exit', () => { clearTimeout(timer); resolvePromise() })
    })
    rmSync(temp, { recursive: true, force: true })
  }

  const passed = results.filter((item) => item.ok).length
  const failed = results.length - passed
  console.log(`\n${passed}/${results.length} passed; real AI bridge: ${AI_URL}`)
  if (failed) {
    process.exitCode = 1
    if (serverLog) console.log('[backend log tail]\n' + serverLog.slice(-1200))
  }
}

main().catch((error) => {
  console.error(error)
  process.exitCode = 2
})
