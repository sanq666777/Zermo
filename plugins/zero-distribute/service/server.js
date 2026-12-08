'use strict'

const http = require('http')
const fs = require('fs')
const path = require('path')

const store = require('./lib/store')
const browser = require('./lib/browser')
const platforms = require('./lib/platforms')
const publisher = require('./lib/publisher')

const PORT = Number(process.env.HERMES_DIST_PORT || 3781)
const HOST = '127.0.0.1'
const VERSION = '0.2.2'

store.init()
process.env.HERMES_DIST_DATA = store.DIST

const LOG = path.join(store.DIST, 'service.log')
function log(...args) {
  const line = new Date().toISOString() + ' ' + args.map((x) => (typeof x === 'string' ? x : JSON.stringify(x))).join(' ')
  try {
    fs.appendFileSync(LOG, line + '\n')
  } catch {}
  console.log(line)
}

const logins = new Map()

const CORS = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
  'Access-Control-Allow-Headers': 'Content-Type, Accept'
}

function json(res, code, obj) {
  const body = JSON.stringify(obj)
  res.writeHead(code, { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': Buffer.byteLength(body), ...CORS })
  res.end(body)
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let raw = ''
    req.on('data', (c) => {
      raw += c
      if (raw.length > 4_000_000) {
        reject(new Error('body too large'))
        req.destroy()
      }
    })
    req.on('end', () => {
      if (!raw) return resolve({})
      try {
        resolve(JSON.parse(raw))
      } catch (e) {
        reject(new Error('bad json'))
      }
    })
    req.on('error', reject)
  })
}

function accountById(id) {
  return store.readAccounts().find((a) => a.id === id)
}

function accountsWithStatus(mode) {
  return Promise.all(
    store.readAccounts().map(async (acc) => {
      const view = store.publicAccount(acc)
      let st = platforms.shallowStatus(acc)
      if (mode === 'deep') {
        const deep = await platforms.deepStatus(acc)
        st = { ...st, ...deep }
      }
      return { ...view, ...st }
    })
  )
}

// Identity follows the platform: re-read the name and avatar after a passing check when they are
// missing or older than this, so a rename or new avatar on the platform shows up in the list.
const IDENTITY_REFRESH_MS = 6 * 3600 * 1000

function identityStale(acc) {
  if (!acc.avatar || !acc.nickname || acc.name === '待登录') return true
  const at = Date.parse(acc.identityAt || '')
  return !Number.isFinite(at) || Date.now() - at > IDENTITY_REFRESH_MS
}

async function directHealth(acc) {
  const result = await directHealthCheck(acc)
  if (result && result.ok && identityStale(acc)) {
    const fresh = accountById(acc.id) || acc
    setImmediate(() => platforms.refreshIdentity(fresh).catch(() => null))
  }
  return result
}

async function directHealthCheck(acc) {
  const ctx = await platforms.prepare(acc)
  if (!ctx.ok) return { ok: false, needLogin: !!ctx.needLogin, error: ctx.error || '' }
  try {
    if (acc.platform === 'douyin') {
      const r = await require('./vendor/douyin-direct.cjs').selfCheck({ cookie: ctx.cookie })
      return { ok: !!r.ok, detail: r }
    }
    if (acc.platform === 'xiaohongshu') {
      const p = await require('./vendor/xhs-direct.cjs')._internal.getPermit(ctx.cookie, 'video')
      return { ok: !!p.ok, stage: p.ok ? '' : 'permit', error: p.ok ? '' : p.error }
    }
    const accInfo = await require('./vendor/channels-direct.cjs')._internal.getAccount(ctx)
    return { ok: !!accInfo.ok, detail: accInfo }
  } catch (e) {
    return { ok: false, error: String((e && e.message) || e) }
  }
}

async function route(req, res, url) {
  const p = url.pathname
  const q = url.searchParams

  if (req.method === 'OPTIONS') {
    res.writeHead(204, CORS)
    res.end()
    return
  }

  if (req.method === 'GET' && p === '/health') {
    return json(res, 200, {
      ok: true,
      service: 'hermes-distribute',
      version: VERSION,
      accounts: store.readAccounts().length,
      chromium: (() => {
        try {
          return browser.resolveChromium()
        } catch (e) {
          return 'missing: ' + e.message
        }
      })(),
      data: store.DIST
    })
  }

  if (req.method === 'GET' && p === '/accounts') {
    const mode = q.get('status') === 'deep' ? 'deep' : 'shallow'
    const accounts = await accountsWithStatus(mode)
    if (mode === 'shallow') {
      // Cookie presence alone used to show 已登录 on accounts that could not
      // publish at all. Keep the instant answer, but never call it a success.
      for (const acc of accounts) {
        if (acc.loggedIn && (!acc.nickname || !acc.avatar)) acc.loginUnverified = true
      }
    }
    return json(res, 200, { ok: true, accounts })
  }

  if (req.method === 'POST' && p === '/accounts/add') {
    const body = await readBody(req)
    if (!platforms.PLATFORMS[body.platform]) return json(res, 400, { ok: false, error: '不支持的平台：' + body.platform })
    const acc = store.addAccount({ platform: body.platform, name: body.name })
    return json(res, 200, { ok: true, account: store.publicAccount(acc) })
  }

  if (req.method === 'POST' && p === '/accounts/remove') {
    const body = await readBody(req)
    const ok = store.removeAccount(String(body.id || ''))
    return json(res, ok ? 200 : 404, { ok })
  }

  if (req.method === 'POST' && p === '/accounts/rename') {
    const body = await readBody(req)
    const acc = store.updateAccount(String(body.id || ''), { name: String(body.name || '').trim() })
    return json(res, acc ? 200 : 404, acc ? { ok: true, account: store.publicAccount(acc) } : { ok: false })
  }

  if (req.method === 'POST' && p === '/login/start') {
    const body = await readBody(req)
    const acc = accountById(String(body.id || ''))
    if (!acc) return json(res, 404, { ok: false, error: '没有这个账号' })
    for (const [id, item] of logins) {
      if (item.accountId === acc.id && item.state === 'waiting') {
        return json(res, 200, { ok: true, loginId: id, state: 'waiting', reused: true })
      }
    }
    const loginId = 'login_' + Date.now().toString(36)
    logins.set(loginId, { accountId: acc.id, state: 'waiting', startedAt: Date.now(), result: null })
    const timeoutMs = Math.max(60000, Math.min(600000, Number(body.timeoutMs) || 300000))
    log('login start', acc.id, acc.platform)
    platforms
      .login(acc, { timeoutMs })
      .then((r) => {
        logins.set(loginId, { accountId: acc.id, state: r.ok ? 'done' : 'failed', result: r, startedAt: Date.now() })
        log('login', acc.id, r.ok ? 'ok' : 'failed', r.error || '')
      })
      .catch((e) => {
        logins.set(loginId, {
          accountId: acc.id,
          state: 'failed',
          result: { ok: false, error: String((e && e.message) || e) },
          startedAt: Date.now()
        })
        log('login error', acc.id, e.message)
      })
    return json(res, 200, { ok: true, loginId, state: 'waiting', account: store.publicAccount(acc) })
  }

  if (req.method === 'GET' && p === '/login/status') {
    const item = logins.get(String(q.get('loginId') || ''))
    if (!item) return json(res, 404, { ok: false, error: '没有这个登录任务' })
    return json(res, 200, {
      ok: true,
      state: item.state,
      accountId: item.accountId,
      elapsed: Math.round((Date.now() - item.startedAt) / 1000),
      result: item.result
    })
  }

  if (req.method === 'POST' && p === '/logout') {
    const body = await readBody(req)
    const acc = accountById(String(body.id || ''))
    if (!acc) return json(res, 404, { ok: false, error: '没有这个账号' })
    await platforms.logout(acc)
    return json(res, 200, { ok: true })
  }

  if (req.method === 'POST' && p === '/status') {
    const body = await readBody(req)
    if (body.id) {
      const acc = accountById(String(body.id))
      if (!acc) return json(res, 404, { ok: false, error: '没有这个账号' })
      const st = body.deep ? await platforms.deepStatus(acc) : platforms.shallowStatus(acc)
      return json(res, 200, { ok: true, account: { ...store.publicAccount(acc), ...st } })
    }
    return json(res, 200, { ok: true, accounts: await accountsWithStatus(body.deep ? 'deep' : 'shallow') })
  }

  // The Hermes sign-in window owns the human part of login; it posts the
  // cookies (and page localStorage) here so the headless publisher shares
  // the same identity.
  if (req.method === 'POST' && p === '/account/import') {
    const body = await readBody(req)
    const acc = accountById(String(body.id || ''))
    if (!acc) return json(res, 404, { ok: false, error: '没有这个账号' })
    const cookies = Array.isArray(body.cookies)
      ? body.cookies.filter(
          (c) => c && typeof c.name === 'string' && typeof c.value === 'string' && typeof c.domain === 'string'
        )
      : []
    const origins = Array.isArray(body.origins)
      ? body.origins
          .filter(
            (o) =>
              o &&
              typeof o.origin === 'string' &&
              /^https?:\/\//.test(o.origin) &&
              Array.isArray(o.localStorage)
          )
          .map((o) => ({
            origin: o.origin,
            localStorage: o.localStorage
              .filter((e) => e && typeof e.name === 'string')
              .map((e) => ({ name: e.name, value: String(e.value ?? '') }))
          }))
      : []
    if (!cookies.length) return json(res, 400, { ok: false, error: '没有拿到登录 cookie' })
    await browser.closeAccount(acc.id)
    store.writeJson(store.storageFile(acc.id), { cookies, origins })
    // The login window read the platform's own account record (视频号 auth_data); use it at once so
    // the row shows the real name and avatar without waiting for the page scrape below.
    const seen = body.identity && typeof body.identity === 'object' ? body.identity : null
    if (seen) platforms.applyIdentity(acc, { name: seen.nickname, avatar: seen.avatar })
    // The browser identity the platform issued these cookies to; the publisher reuses it.
    const ua = typeof body.userAgent === 'string' ? body.userAgent.trim() : ''
    if (/^Mozilla\/5\.0 .*Chrome\/\d+/.test(ua) && !/Headless|Electron/i.test(ua)) store.updateAccount(acc.id, { userAgent: ua })
    try {
      await Promise.race([
        platforms.refreshIdentity(acc),
        new Promise((resolve) => setTimeout(resolve, 20000))
      ])
    } catch {}
    log('account import', acc.id, acc.platform, 'cookies=' + cookies.length, 'origins=' + origins.length)
    const fresh = accountById(acc.id)
    return json(res, 200, { ok: true, account: fresh ? store.publicAccount(fresh) : null, cookies: cookies.length, origins: origins.length })
  }

  // The in-app account window seeds its jar from the service's storageState,
  // so opening a creator backend shows the same signed-in account the
  // publisher uses.
  if (req.method === 'GET' && p === '/account/state') {
    const acc = accountById(String(q.get('id') || ''))
    if (!acc) return json(res, 404, { ok: false, error: '没有这个账号' })
    const state = store.readJson(store.storageFile(acc.id), { cookies: [], origins: [] })
    return json(res, 200, { ok: true, account: store.publicAccount(acc), storage: state })
  }

  if (req.method === 'POST' && p === '/direct-health') {
    const body = await readBody(req)
    const acc = accountById(String(body.id || ''))
    if (!acc) return json(res, 404, { ok: false, error: '没有这个账号' })
    return json(res, 200, await directHealth(acc))
  }

  if (req.method === 'POST' && p === '/publish') {
    const body = await readBody(req)
    const result = await publisher.createJob(body)
    if (!result.ok) return json(res, 400, result)
    return json(res, 200, { ok: true, job: publisher.summary(result.job) })
  }

  if (req.method === 'GET' && p === '/stats') {
    const jobs = store.listJobs(100000)
    let okPushes = 0
    let failedPushes = 0
    for (const job of jobs) {
      for (const t of job.targets || []) {
        if (t.status === 'published') okPushes += 1
        else if (t.status === 'failed' || t.status === 'need_login') failedPushes += 1
      }
    }
    const total = okPushes + failedPushes
    return json(res, 200, {
      ok: true,
      stats: {
        totalJobs: jobs.length,
        okPushes,
        failedPushes,
        successRate: total ? Math.round((okPushes / total) * 100) : 0
      }
    })
  }

  if (req.method === 'GET' && p === '/jobs') {
    const limit = Math.max(1, Math.min(50, Number(q.get('limit')) || 10))
    return json(res, 200, { ok: true, jobs: store.listJobs(limit).map(publisher.summary) })
  }

  if (req.method === 'GET' && p === '/job') {
    const job = store.readJob(String(q.get('id') || ''))
    if (!job) return json(res, 404, { ok: false, error: '没有这个任务' })
    return json(res, 200, { ok: true, job: publisher.summary(job) })
  }

  if (req.method === 'POST' && p === '/probe') {
    const body = await readBody(req)
    return json(res, 200, await publisher.probeMedia(String(body.videoPath || '')))
  }

  return json(res, 404, { ok: false, error: 'not found: ' + p })
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', 'http://' + HOST + ':' + PORT)
  route(req, res, url).catch((e) => {
    log('error', req.method, url.pathname, e.message)
    json(res, 500, { ok: false, error: String((e && e.message) || e) })
  })
})

server.requestTimeout = 0
server.headersTimeout = 0
server.listen(PORT, HOST, () => {
  log('listening on http://' + HOST + ':' + PORT, 'home=' + store.HOME, 'data=' + store.DIST)
})

async function shutdown() {
  try {
    await browser.closeAll()
  } catch {}
  server.close(() => process.exit(0))
  setTimeout(() => process.exit(0), 3000).unref()
}
process.on('SIGINT', shutdown)
process.on('SIGTERM', shutdown)

// Parent-process watchdog. The plugin starts this node as its child, so the
// gateway process is our parent. The official `gateway stop` path can exit the
// gateway without running the plugin's atexit cleanup, leaving this node
// holding the port and files forever. Poll the parent every 10s and shut
// down when it is gone — the next gateway start respawns us via the health
// check. Set HERMES_DIST_WATCH_PARENT=0 to opt out (standalone runs).
const PARENT_PID = Number(process.env.HERMES_DIST_WATCH_PARENT) === 0 ? null : process.ppid
if (PARENT_PID) {
  log('watching parent pid', PARENT_PID)
  const timer = setInterval(() => {
    try {
      process.kill(PARENT_PID, 0)
    } catch (err) {
      // ESRCH/ENOENT = no such process (parent gone); EPERM = exists but not
      // ours, keep watching.
      if (err && (err.code === 'ESRCH' || err.code === 'ENOENT')) {
        log('parent gone, shutting down')
        clearInterval(timer)
        shutdown()
      }
    }
  }, 10000)
  timer.unref()
}
