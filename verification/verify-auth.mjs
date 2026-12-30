#!/usr/bin/env node
/**
 * dsh-kb host 半鉴权闸门（`rejectUnprivileged`）的隔离单测。
 *
 * 不启动 DSH、后端或浏览器：用 fake ctx / req / res 直接驱动闸门，覆盖
 * 旧版 `requestRejection` 路径，以及新版的 `isTrustedRequest` + 登录服务
 * （0.4+ `connection:authentication`、0.3 / 0.2.3 `connection.authentication`）路径，
 * 重点是 fail-closed 分支。
 *
 * 用法：node verification/verify-auth.mjs
 */
import { rejectUnprivileged } from '../lib/index.js'

const results = []
function check(name, ok, detail = '') {
  results.push({ name, ok, detail })
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` — ${detail}` : ''}`)
}

function makeRes() {
  return {
    headersSent: false,
    status: null,
    body: '',
    ended: false,
    writeHead(status) {
      this.status = status
      this.headersSent = true
    },
    end(text = '') {
      this.body += String(text)
      this.ended = true
    },
  }
}

/** fake ctx：`auth` 可以是对象，也可以是每次调用返回当前服务的函数。 */
function makeCtx({ connection, auth, authKey = 'connection:authentication' } = {}) {
  let authReads = 0
  return {
    authReads: () => authReads,
    get(name) {
      if (name === 'connection') return connection
      if (name === authKey) {
        authReads += 1
        return typeof auth === 'function' ? auth() : auth
      }
      return undefined
    },
  }
}

const deny401 = { blocked: true, status: 401, bodyIncludes: 'authentication required' }
const deny403 = { blocked: true, status: 403, bodyIncludes: '信任列表' }
const allow = { blocked: false }

function expectGate(label, ctx, expectation) {
  const res = makeRes()
  const req = { headers: {}, url: '/kb/api/kb' }
  let blocked
  let thrown
  try {
    blocked = rejectUnprivileged(ctx, req, res)
  } catch (error) {
    thrown = error
  }
  let ok = !thrown && blocked === expectation.blocked
  if (ok && expectation.status !== undefined) ok = res.status === expectation.status && res.ended
  if (ok && expectation.bodyIncludes) ok = res.body.includes(expectation.bodyIncludes)
  if (ok && expectation.blocked === false) ok = res.status === null && !res.ended
  const detail = thrown
    ? `threw ${thrown.message}`
    : `blocked=${blocked} status=${res.status} body=${JSON.stringify(res.body.slice(0, 48))}`
  check(label, ok, ok ? '' : detail)
}

/** 构造仅带 0.4+ 接口的 connection。 */
function connection04(trusted) {
  return { isTrustedRequest: () => trusted }
}

// —— 旧版：requestRejection ——
expectGate('旧版 requestRejection 401 拒绝', makeCtx({ connection: { requestRejection: () => 401 } }), deny401)
expectGate('旧版 requestRejection 403 拒绝', makeCtx({ connection: { requestRejection: () => 403 } }), deny403)
expectGate('旧版 requestRejection undefined 放行', makeCtx({ connection: { requestRejection: () => undefined } }), allow)
expectGate(
  '旧版 requestRejection 抛错 → 401',
  makeCtx({
    connection: {
      requestRejection: () => {
        throw new Error('boom')
      },
    },
  }),
  deny401,
)
expectGate(
  '旧版 requestRejection 优先于新版接口',
  makeCtx({
    connection: {
      requestRejection: () => undefined,
      isTrustedRequest: () => false,
      admit: () => ({ peer: {} }),
    },
    auth: { authenticate: () => ({ rejection: 401 }) },
  }),
  allow,
)

// —— DSH 0.4+：信任检查 + 登录态 ——
expectGate(
  '0.4 可信 + { peer } 放行',
  makeCtx({ connection: connection04(true), auth: { authenticate: () => ({ peer: { id: 'u1' } }) } }),
  allow,
)
expectGate(
  '0.3 点号 connection.authentication 服务放行',
  makeCtx({
    connection: connection04(true),
    auth: { authenticate: () => ({ peer: { id: 'u1' } }) },
    authKey: 'connection.authentication',
  }),
  allow,
)
expectGate(
  '0.3 点号服务拒绝 → 401',
  makeCtx({
    connection: connection04(true),
    auth: { authenticate: () => ({ rejection: 401 }) },
    authKey: 'connection.authentication',
  }),
  deny401,
)
expectGate(
  '0.4 不可信 → 403（即使 auth 有 peer）',
  makeCtx({ connection: connection04(false), auth: { authenticate: () => ({ peer: { id: 'u1' } }) } }),
  deny403,
)
expectGate(
  '0.4 isTrustedRequest 返回非布尔真值 → 403',
  makeCtx({ connection: connection04('true'), auth: { authenticate: () => ({ peer: {} }) } }),
  deny403,
)
expectGate(
  '0.4 isTrustedRequest 返回 undefined → 403',
  makeCtx({ connection: connection04(undefined), auth: { authenticate: () => ({ peer: {} }) } }),
  deny403,
)
expectGate(
  '0.4 缺 isTrustedRequest → 401（不因 admit 放行）',
  makeCtx({
    connection: { admit: () => ({ peer: {} }) },
    auth: { authenticate: () => ({ peer: {} }) },
  }),
  deny401,
)
expectGate('0.4 缺 connection → 401', makeCtx({ auth: { authenticate: () => ({ peer: {} }) } }), deny401)
expectGate(
  '0.4 isTrustedRequest 抛错 → 401',
  makeCtx({
    connection: {
      isTrustedRequest: () => {
        throw new Error('boom')
      },
    },
    auth: { authenticate: () => ({ peer: {} }) },
  }),
  deny401,
)
expectGate(
  '0.4 ctx.get 抛错 → 401',
  {
    get() {
      throw new Error('boom')
    },
  },
  deny401,
)
expectGate(
  '0.4 缺 auth 服务 → 401',
  makeCtx({ connection: connection04(true) }),
  deny401,
)
expectGate(
  '0.4 auth 服务无 authenticate → 401',
  makeCtx({ connection: connection04(true), auth: {} }),
  deny401,
)
expectGate(
  '0.4 authenticate 非函数 → 401',
  makeCtx({ connection: connection04(true), auth: { authenticate: 'nope' } }),
  deny401,
)
expectGate(
  '0.4 authenticate 抛错 → 401',
  makeCtx({
    connection: connection04(true),
    auth: {
      authenticate: () => {
        throw new Error('boom')
      },
    },
  }),
  deny401,
)
expectGate(
  '0.4 authenticate 返回 undefined → 401',
  makeCtx({ connection: connection04(true), auth: { authenticate: () => undefined } }),
  deny401,
)
expectGate(
  '0.4 authenticate 返回 null → 401',
  makeCtx({ connection: connection04(true), auth: { authenticate: () => null } }),
  deny401,
)
expectGate(
  '0.4 authenticate 返回 {} → 401',
  makeCtx({ connection: connection04(true), auth: { authenticate: () => ({}) } }),
  deny401,
)
expectGate(
  '0.4 authenticate 返回 Promise → 401',
  makeCtx({
    connection: connection04(true),
    auth: { authenticate: () => Promise.resolve({ peer: { id: 'u1' } }) },
  }),
  deny401,
)
expectGate(
  '0.4 authenticate 返回字符串 → 401',
  makeCtx({ connection: connection04(true), auth: { authenticate: () => 'ok' } }),
  deny401,
)
expectGate(
  '0.4 authenticate 返回数字 → 401',
  makeCtx({ connection: connection04(true), auth: { authenticate: () => 42 } }),
  deny401,
)
expectGate(
  '0.4 authenticate 返回数组 → 401',
  makeCtx({ connection: connection04(true), auth: { authenticate: () => [] } }),
  deny401,
)
expectGate(
  '0.4 { rejection: 401 } → 401',
  makeCtx({ connection: connection04(true), auth: { authenticate: () => ({ rejection: 401 }) } }),
  deny401,
)
expectGate(
  '0.4 { rejection: 403 } → 403',
  makeCtx({ connection: connection04(true), auth: { authenticate: () => ({ rejection: 403 }) } }),
  deny403,
)
expectGate(
  '0.4 { rejection: 503 } → 503',
  makeCtx({ connection: connection04(true), auth: { authenticate: () => ({ rejection: 503 }) } }),
  { blocked: true, status: 503 },
)
expectGate(
  '0.4 非数值 rejection → 401',
  makeCtx({
    connection: connection04(true),
    auth: { authenticate: () => ({ rejection: '401' }) },
  }),
  deny401,
)
expectGate(
  '0.4 { rejection: null } 且无 peer → 401',
  makeCtx({
    connection: connection04(true),
    auth: { authenticate: () => ({ rejection: null }) },
  }),
  deny401,
)
expectGate(
  '0.4 { rejection: 401, peer } → 401',
  makeCtx({
    connection: connection04(true),
    auth: { authenticate: () => ({ rejection: 401, peer: { id: 'u1' } }) },
  }),
  deny401,
)
expectGate(
  '0.4 { peer: null } → 401（没有真实 peer）',
  makeCtx({ connection: connection04(true), auth: { authenticate: () => ({ peer: null }) } }),
  deny401,
)

// —— 每请求惰性读取 connection:authentication ——
let authService = { authenticate: () => ({ peer: { id: 'u1' } }) }
const lazyCtx = makeCtx({ connection: connection04(true), auth: () => authService })
expectGate('0.4 首个请求 peer 放行', lazyCtx, allow)
authService = undefined
expectGate('0.4 服务消失后下一请求 → 401（每请求读取）', lazyCtx, deny401)
check('0.4 每请求读取 connection:authentication', lazyCtx.authReads() === 2, `reads=${lazyCtx.authReads()}`)

const passed = results.filter((item) => item.ok).length
console.log(`\n${passed}/${results.length} passed`)
for (const item of results.filter((entry) => !entry.ok)) {
  console.log(`FAILED: ${item.name}${item.detail ? ` — ${item.detail}` : ''}`)
}
process.exit(results.every((item) => item.ok) ? 0 : 1)
