#!/usr/bin/env node
/**
 * 安全验收（无浏览器、无外部网络）：隔离临时库拉起真实 FastAPI，验证
 *   - `/reports/*.html` 与 `/kb-public/reports/*.html` 的 CSP/安全响应头；
 *   - URL 投喂/剪藏会拒绝回环/内网目标（不会真的发请求）。
 *
 * 不碰生产 `server/data`；SSRF 断言只指向本机临时服务，若校验失效会被拒绝断言捕获。
 *
 * 用法：node verification/verify-security.mjs
 * 退出码：0 = 全部通过，1 = 有 FAIL，2 = 环境/启动失败。
 */

import { spawn } from 'node:child_process'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:net'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const SERVER_DIR = resolve(HERE, '..', 'server')
const PYTHON = process.env.DSH_KB_PYTHON || '/usr/bin/python3.11'

const results = []
function check(name, ok, detail = '') {
  results.push({ name, ok, detail })
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` — ${detail}` : ''}`)
}

function freePort() {
  return new Promise((resolvePort, reject) => {
    const server = createServer()
    server.once('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address()
      server.close(() => resolvePort(port))
    })
  })
}

async function waitFor(url, timeoutMs = 20000) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(800) })
      if (response.status < 500) return true
    } catch {}
    await new Promise((done) => setTimeout(done, 200))
  }
  return false
}

async function stop(child) {
  if (!child || child.exitCode !== null) return
  child.kill('SIGTERM')
  const exited = await Promise.race([
    new Promise((done) => child.once('exit', () => done(true))),
    new Promise((done) => setTimeout(() => done(false), 4000)),
  ])
  if (!exited && child.exitCode === null) child.kill('SIGKILL')
}

function hasReportHeaders(headers) {
  const csp = headers.get('content-security-policy') || ''
  return (
    csp.includes("default-src 'self'") &&
    csp.includes("script-src 'self' 'unsafe-inline'") &&
    csp.includes("object-src 'none'") &&
    csp.includes("connect-src 'none'") &&
    headers.get('x-content-type-options') === 'nosniff' &&
    headers.get('referrer-policy') === 'no-referrer'
  )
}

async function main() {
  const root = mkdtempSync(join(tmpdir(), 'dsh-kb-security-'))
  const reports = join(root, 'reports')
  const data = join(root, 'data')
  mkdirSync(join(reports, '20260101'), { recursive: true })
  mkdirSync(join(reports, '20260102'), { recursive: true })
  mkdirSync(data, { recursive: true })
  writeFileSync(
    join(reports, '20260101', 'sample.html'),
    '<!doctype html><html><head><title>安全样例</title></head>' +
      '<body><h1>安全样例</h1><a href="/20260102/next.html">next</a>' +
      '<script>window.__ok = true</script></body></html>',
    'utf8',
  )
  writeFileSync(
    join(reports, '20260102', 'next.html'),
    '<!doctype html><html><head><title>下一页</title></head><body>ok</body></html>',
    'utf8',
  )

  const port = await freePort()
  const child = spawn(
    PYTHON,
    ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(port), '--log-level', 'warning'],
    {
      cwd: SERVER_DIR,
      stdio: ['ignore', 'pipe', 'pipe'],
      env: {
        ...process.env,
        PYTHONUNBUFFERED: '1',
        KB_REPORTS_DIR: reports,
        KB_DATA_DIR: data,
        KB_BLOB_DIR: join(root, 'blobs'),
        KB_BLOB_KEY_FILE: join(root, 'kb-blob.key'),
        KB_COS_ENV: join(root, 'no-cos.env'),
        KB_AI_SECRET_FILE: join(root, 'no-ai-secret'),
        KB_GRAPH_DIR: join(root, 'graph'),
        KB_GRAPH_AUTO: '0',
        KB_WIKI_DIR: join(root, 'wiki'),
        KB_WIKI_ARTICLES_DIR: join(root, 'wiki'),
        KB_WIKI_AUTO: '0',
        KB_AI_AUTO: '0',
        KB_CLASSIFY_AUTO: '0',
        KB_EMBED_ENABLED: '0',
        KB_SYNC_ENABLED: '0',
        KB_TRACE_ENABLED: '0',
        KB_AI_ON_INGEST: '0',
        KB_WIKI_ON_INGEST: '0',
        KB_INGEST_ALLOW_PRIVATE_URLS: '0',
        DSH_KB_UPSTREAM_PORT: String(port),
      },
    },
  )
  let log = ''
  child.stdout.on('data', (chunk) => { log += chunk.toString() })
  child.stderr.on('data', (chunk) => { log += chunk.toString() })

  try {
    if (!(await waitFor(`http://127.0.0.1:${port}/healthz`))) {
      console.error('[verify-security] 后端启动失败：\n' + log)
      process.exit(2)
    }
    const base = `http://127.0.0.1:${port}`

    const privateReport = await fetch(base + '/reports/20260101/sample.html')
    const privateText = await privateReport.text()
    check(
      '私有报告页带 CSP/nosniff/Referrer-Policy',
      privateReport.status === 200 && hasReportHeaders(privateReport.headers),
      `status=${privateReport.status}`,
    )
    check('私有报告内页脚本内容不被剥离', privateText.includes('window.__ok = true'))

    const pub = await fetch(base + '/api/kb/public', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: '20260101/sample.html', public: true }),
    })
    check('公开报告设置成功', pub.status === 200 && (await pub.json()).ok === true)

    const publicReport = await fetch(base + '/kb-public/reports/20260101/sample.html')
    const publicText = await publicReport.text()
    check(
      '公开报告页带 CSP/nosniff/Referrer-Policy',
      publicReport.status === 200 && hasReportHeaders(publicReport.headers),
      `status=${publicReport.status}`,
    )
    check('公开报告仍有 noindex 头', publicReport.headers.get('x-robots-tag') === 'noindex, nofollow')
    check('公开报告内链改写仍生效', publicText.includes('href="/kb-public/reports/20260102/next.html"'))

    const publicIndex = await fetch(base + '/kb-public/')
    check(
      '公开目录页带 CSP/nosniff/Referrer-Policy',
      publicIndex.status === 200 && hasReportHeaders(publicIndex.headers),
      `status=${publicIndex.status}`,
    )

    const ingest = await fetch(base + '/api/kb/ingest', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url: `http://127.0.0.1:${port}/healthz` }),
    })
    const ingestBody = await ingest.json()
    check(
      'URL 投喂拒绝回环目标',
      ingest.status === 400 && ingestBody.ok === false && String(ingestBody.error).includes('127.0.0.1'),
      `status=${ingest.status} error=${ingestBody.error}`,
    )

    const clip = await fetch(base + '/api/kb/clip', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: `内网链接 http://10.0.0.1:8080/secret 不要抓` }),
    })
    const clipBody = await clip.json()
    const clipItem = clipBody.items?.[0] || {}
    check(
      '剪藏拒绝内网目标',
      clip.status === 200 && clipBody.ok === false && clipItem.ok === false && Boolean(clipItem.error),
      `status=${clip.status} error=${clipItem.error}`,
    )
  } catch (error) {
    check('安全验收流程未抛异常', false, error && error.stack ? error.stack.split('\n')[0] : String(error))
  } finally {
    await stop(child)
    rmSync(root, { recursive: true, force: true })
  }

  const passed = results.filter((item) => item.ok).length
  console.log(`\n${passed}/${results.length} passed`)
  for (const item of results.filter((entry) => !entry.ok)) console.log(`FAILED: ${item.name}${item.detail ? ` — ${item.detail}` : ''}`)
  process.exit(results.every((item) => item.ok) ? 0 : 1)
}

main().catch((error) => {
  console.error('[verify-security] 未捕获异常:', error)
  process.exit(1)
})
