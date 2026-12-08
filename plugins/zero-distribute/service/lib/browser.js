'use strict'

const fs = require('fs')
const path = require('path')
const os = require('os')

const store = require('./store')

let playwrightModule = null
let chromiumExe = null

function firstExisting(list) {
  for (const p of list) {
    try {
      if (p && fs.existsSync(p)) return p
    } catch {}
  }
  return ''
}

function resolvePlaywright() {
  if (playwrightModule) return playwrightModule
  const candidates = []
  if (process.env.HERMES_PLAYWRIGHT) candidates.push(process.env.HERMES_PLAYWRIGHT)
  // 便携包自带一份 playwright-core（service/vendor），不依赖 HERMES_HOME 里装过什么。
  candidates.push(path.join(__dirname, '..', 'vendor', 'playwright-core'))
  const nm = path.join(store.HOME, 'hermes-agent', 'node_modules')
  candidates.push(path.join(nm, 'playwright'))
  try {
    const pnpm = path.join(nm, '.pnpm')
    for (const d of fs.readdirSync(pnpm)) {
      if (d.startsWith('playwright@')) candidates.push(path.join(pnpm, d, 'node_modules', 'playwright'))
    }
  } catch {}
  const found = firstExisting(candidates.map((p) => path.join(p, 'package.json')))
  if (!found) throw new Error('找不到 Playwright（' + candidates[0] + '）')
  playwrightModule = require(path.dirname(found))
  return playwrightModule
}

function resolveChromium() {
  if (chromiumExe) return chromiumExe
  const candidates = []
  if (process.env.HERMES_CHROMIUM) candidates.push(process.env.HERMES_CHROMIUM)
  const tools = path.join(store.HOME, 'tools')
  try {
    for (const d of fs.readdirSync(tools)) {
      if (d.startsWith('chromium-')) {
        candidates.push(path.join(tools, d, 'chrome-win64', 'chrome.exe'))
        candidates.push(path.join(tools, d, 'chrome-win', 'chrome.exe'))
      }
    }
  } catch {}
  const local = process.env.LOCALAPPDATA || path.join(os.homedir(), 'AppData', 'Local')
  try {
    for (const d of fs.readdirSync(path.join(local, 'ms-playwright'))) {
      if (d.startsWith('chromium-')) {
        candidates.push(path.join(local, 'ms-playwright', d, 'chrome-win64', 'chrome.exe'))
        candidates.push(path.join(local, 'ms-playwright', d, 'chrome-win', 'chrome.exe'))
      }
    }
  } catch {}
  chromiumExe = firstExisting(candidates)
  if (!chromiumExe) throw new Error('找不到 Chromium（Hermes 的 tools/chromium-* 或 ms-playwright）')
  return chromiumExe
}

function toolBinary(name) {
  const tools = path.join(store.HOME, 'tools')
  try {
    for (const d of fs.readdirSync(tools)) {
      if (d.startsWith('ffmpeg-')) {
        const p = path.join(tools, d, 'bin', name + '.exe')
        if (fs.existsSync(p)) return p
      }
    }
  } catch {}
  return name
}

const browsers = new Map() // 'headless' | 'headed' -> browser
const contexts = new Map() // account id -> { id, ctx, headless, timer }

// The platforms' risk control (Xiaohongshu answers HTTP 461 = slider check) flags headless Chromium:
// its user agent says "HeadlessChrome" and its client hints carry the same brand. The "background"
// browser is therefore a normal windowed Chromium parked off-screen, so to the platform it is an
// ordinary desktop browser, and nobody sees a window.
// Background publishing must never show a window (an off-screen window still sits in the taskbar),
// so it stays truly headless; the headless tells are removed per page instead (see disguise()).
async function ensureBrowser(headless) {
  const key = headless ? 'headless' : 'headed'
  const existing = browsers.get(key)
  if (existing && existing.isConnected()) return existing
  const pw = resolvePlaywright()
  const b = await pw.chromium.launch({
    executablePath: resolveChromium(),
    headless,
    args: ['--disable-blink-features=AutomationControlled', '--no-sandbox', '--mute-audio']
  })
  browsers.set(key, b)
  return b
}

// Headless Chromium announces itself twice: "HeadlessChrome" in the user agent, and a
// "HeadlessChrome" brand in the client hints (navigator.userAgentData and the Sec-CH-UA headers).
// Xiaohongshu's risk control answers that with HTTP 461 (slider). Override both on every page
// before it loads anything, so the platform sees the same desktop Chrome the account signed in with.
async function disguise(ctx, page, userAgent) {
  const major = (/Chrome\/(\d+)/.exec(userAgent) || [])[1] || '130'
  const brands = [
    { brand: 'Chromium', version: major },
    { brand: 'Google Chrome', version: major },
    { brand: 'Not.A/Brand', version: '24' }
  ]
  try {
    const cdp = await ctx.newCDPSession(page)
    await cdp.send('Network.setUserAgentOverride', {
      userAgent,
      acceptLanguage: 'zh-CN,zh;q=0.9',
      platform: 'Win32',
      userAgentMetadata: {
        brands,
        fullVersionList: brands.map((b) => ({ brand: b.brand, version: b.brand === 'Not.A/Brand' ? '24.0.0.0' : major + '.0.0.0' })),
        fullVersion: major + '.0.0.0',
        platform: 'Windows',
        platformVersion: '10.0.0',
        architecture: 'x86',
        bitness: '64',
        model: '',
        mobile: false,
        wow64: false
      }
    })
  } catch {}
}

// One stable desktop-Chrome user agent per account: the one the in-app login window used when the
// platform issued the cookies (stored as account.userAgent), else the engine's own UA without the
// "Headless" token. A session that changes browser identity between login and publish is what the
// platforms challenge.
function accountUserAgent(account, b) {
  const own = String((account && account.userAgent) || '').trim()
  if (own) return own
  const major = String((b && b.version && b.version()) || '').split('.')[0] || '130'
  return `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${major}.0.0.0 Safari/537.36`
}

function touch(entry) {
  if (entry.timer) clearTimeout(entry.timer)
  entry.timer = setTimeout(() => {
    closeAccount(entry.id).catch(() => {})
  }, 5 * 60 * 1000)
  entry.timer.unref?.()
}

function storageCookies(id) {
  const state = store.readJson(store.storageFile(id), null)
  const now = Date.now() / 1000
  return ((state && state.cookies) || []).filter((c) => !c.expires || c.expires < 0 || c.expires > now)
}

async function ensureContext(account, { headless = true, authNames = null } = {}) {
  const existing = contexts.get(account.id)
  if (existing && existing.headless === headless) {
    touch(existing)
    return existing.ctx
  }
  if (existing) await closeAccount(account.id)
  const info = headless ? bridgeInfo() : null
  if (info && (await bridgeAlive(info))) {
    const ctx = makeBridgeContext(info, account, authNames || [])
    const entry = { id: account.id, ctx, headless, bridge: true }
    contexts.set(account.id, entry)
    touch(entry)
    return ctx
  }
  const browser = await ensureBrowser(headless)
  const file = store.storageFile(account.id)
  const fresh = store.readAccounts().find((a) => a.id === account.id) || account
  const userAgent = accountUserAgent(fresh, browser)
  const ctx = await browser.newContext({
    storageState: fs.existsSync(file) ? file : undefined,
    userAgent,
    viewport: { width: 1280, height: 900 },
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai',
    acceptDownloads: true
  })
  // Popups and pages the platform opens on its own get the same disguise.
  ctx.on('page', (p) => { if (!disguised.has(p)) disguised.set(p, disguise(ctx, p, userAgent)) })
  const entry = { id: account.id, ctx, headless, userAgent }
  contexts.set(account.id, entry)
  touch(entry)
  return ctx
}

async function closeAccount(id) {
  const entry = contexts.get(id)
  if (!entry) return
  contexts.delete(id)
  if (entry.timer) clearTimeout(entry.timer)
  try {
    await entry.ctx.storageState({ path: store.storageFile(id) })
  } catch {}
  try {
    await entry.ctx.close()
  } catch {}
}

async function closeAll() {
  await Promise.all([...contexts.keys()].map((id) => closeAccount(id)))
  for (const b of browsers.values()) {
    try {
      await b.close()
    } catch {}
  }
  browsers.clear()
}

/* ---------------- 应用内隐藏窗口（和以前的 Zero 一样） ----------------
 * Zermo 桌面端在自己进程里开一个看不见、不进任务栏的窗口来承载平台页面，用的是这个账号登录时的
 * 同一个分区（同一份 cookie、localStorage 和浏览器身份）。它把地址和口令写在数据目录的
 * page-bridge.json 里。拿得到就用它；拿不到（比如服务单独跑）才退回自带的无头浏览器。 */

function bridgeInfo() {
  const info = store.readJson(path.join(store.paths().dist, 'page-bridge.json'), null)
  return info && info.port && info.token ? info : null
}

function bridgeCall(info, route, body) {
  const http = require('http')
  const data = Buffer.from(JSON.stringify(body || {}), 'utf8')
  return new Promise((resolve, reject) => {
    const req = http.request(
      { host: '127.0.0.1', port: info.port, path: route, method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Content-Length': data.length, 'x-bridge-token': info.token } },
      (res) => {
        const chunks = []
        res.on('data', (c) => chunks.push(c))
        res.on('end', () => {
          try { resolve(JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}')) } catch (e) { reject(e) }
        })
      }
    )
    req.on('error', reject)
    req.setTimeout(240000, () => req.destroy(new Error('应用内页面没有响应')))
    req.end(data)
  })
}

async function bridgeAlive(info) {
  try {
    const r = await bridgeCall(info, '/url', { accountId: 'probe' })
    return !!r && (r.ok === true || r.error === 'page not open')
  } catch {
    return false
  }
}

function makeBridgePage(info, accountId, authNames) {
  let currentUrl = 'about:blank'
  let opened = false
  const call = async (route, body) => {
    const r = await bridgeCall(info, route, Object.assign({ accountId }, body || {}))
    if (r && r.url) currentUrl = r.url
    if (!r || r.ok === false) throw new Error((r && r.error) || '应用内页面出错')
    return r
  }
  return {
    __bridge: true,
    async goto(url) {
      if (!opened) {
        const state = store.readJson(store.storageFile(accountId), { cookies: [], origins: [] })
        await call('/open', { url, cookies: state.cookies || [], authNames })
        opened = true
        // Fill in localStorage the partition is missing (Douyin keeps its request-signing keys,
        // security-sdk/*, there). Only absent keys are written; the page's own values win.
        let origin = ''
        try { origin = new URL(currentUrl).origin } catch {}
        const saved = (state.origins || []).find((o) => o && o.origin === origin)
        if (saved && Array.isArray(saved.localStorage) && saved.localStorage.length) {
          const entries = saved.localStorage.map((e) => [String(e.name), String(e.value)])
          const r = await call('/eval', { code: `(() => { let n = 0; for (const [k, v] of ${JSON.stringify(entries)}) { if (localStorage.getItem(k) === null) { localStorage.setItem(k, v); n++ } } return n })()` }).catch(() => null)
          if (r && r.value > 0) await call('/goto', { url })
        }
      } else {
        await call('/goto', { url })
      }
      return null
    },
    url() { return currentUrl },
    async waitForTimeout(ms) {
      await new Promise((r) => setTimeout(r, ms))
      if (opened) await call('/url').catch(() => {})
    },
    async evaluate(fnOrCode) {
      const code = typeof fnOrCode === 'function' ? '(' + fnOrCode.toString() + ')()' : String(fnOrCode)
      return (await call('/eval', { code })).value
    },
    async waitForFunction(expr, opts = {}) {
      const end = Date.now() + Number(opts.timeout || 30000)
      const code = typeof expr === 'function' ? '(' + expr.toString() + ')()' : String(expr)
      while (Date.now() < end) {
        try { if ((await call('/eval', { code: '!!(' + code + ')' })).value) return true } catch {}
        await new Promise((r) => setTimeout(r, 500))
      }
      throw new Error('waitForFunction timeout')
    },
    async bringToFront() {},
    async close() { await bridgeCall(info, '/close', { accountId }).catch(() => {}) }
  }
}

function makeBridgeContext(info, account, authNames) {
  const page = makeBridgePage(info, account.id, authNames)
  return {
    __bridge: true,
    pages() { return [page] },
    async newPage() { return page },
    async cookies() {
      const r = await bridgeCall(info, '/cookies', { accountId: account.id })
      return (r && r.ok && r.cookies) || []
    },
    // The partition is the source of truth; mirror it into the service's storage so the other
    // paths (shallow status, "打开后台") see the same session.
    async storageState({ path: file } = {}) {
      const cookies = await this.cookies().catch(() => [])
      if (file && cookies.length) {
        const prev = store.readJson(file, { origins: [] })
        store.writeJson(file, { cookies, origins: prev.origins || [] })
      }
    },
    async close() { await page.close() },
    browser() { return null },
    on() {}
  }
}

function domainHit(domain, domains) {
  const d = String(domain || '').replace(/^\./, '').toLowerCase()
  return domains.some((x) => d === x || d.endsWith('.' + x))
}

async function cookieString(ctx, domains) {
  const all = await ctx.cookies()
  return all
    .filter((c) => domainHit(c.domain, domains))
    .map((c) => c.name + '=' + c.value)
    .join('; ')
}

async function cookieNames(ctx, domains) {
  const all = await ctx.cookies()
  return all.filter((c) => domainHit(c.domain, domains)).map((c) => c.name)
}

async function waitFor(cond, timeoutMs, everyMs = 1500) {
  const end = Date.now() + timeoutMs
  while (Date.now() < end) {
    if (await cond()) return true
    await new Promise((r) => setTimeout(r, everyMs))
  }
  return false
}

const disguised = new WeakMap() // page -> the override promise

async function firstPage(ctx) {
  if (ctx && ctx.__bridge) return ctx.pages()[0]
  const pages = ctx.pages()
  const page = pages.length ? pages[pages.length - 1] : await ctx.newPage()
  // Await the override before the caller navigates: the first request must already look normal.
  if (!disguised.has(page)) {
    const entry = [...contexts.values()].find((e) => e.ctx === ctx)
    disguised.set(page, disguise(ctx, page, (entry && entry.userAgent) || accountUserAgent(null, ctx.browser())))
  }
  await disguised.get(page)
  return page
}

async function readIdentity(page) {
  try {
    const v = await page.evaluate(() => {
      const clean = (text) =>
        String(text || '')
          .replace(/\s+/g, ' ')
          .trim()
      const plausible = (text) => {
        const t = clean(text)
        return t && t.length <= 40 && !/^(登录|登陆|扫码|下载客户端|创作者中心|首页|发布视频|内容管理)$/.test(t)
      }
      const nameSels = [
        '.account-name', '.user-name', '.nickname', '.finder-nickname',
        '[class*="nickname"]', '[class*="account-name"]', '[class*="userName"]',
        '[class*="user-name"]', '[data-e2e*="nickname"]', '[title]'
      ]
      let name = ''
      for (const s of nameSels) {
        for (const el of Array.from(document.querySelectorAll(s)).slice(0, 30)) {
          const text = clean(el.textContent || el.getAttribute('title') || '')
          if (plausible(text)) {
            name = text
            break
          }
        }
        if (name) break
      }
      if (!name && document.title) {
        const title = clean(document.title)
        const parts = title.split(/[|｜·—-]/).map(clean).filter(plausible)
        name = parts[0] || ''
      }
      const avatarSels = [
        'img[class*="avatar"]', '.avatar img', '[class*="avatar"] img',
        '[class*="head"] img', '[class*="user"] img', '[data-e2e*="avatar"] img'
      ]
      let avatar = ''
      for (const s of avatarSels) {
        const img = document.querySelector(s)
        const src = img && (img.currentSrc || img.src || img.getAttribute('data-src') || '')
        if (src) {
          avatar = src
          break
        }
      }
      return { name, avatar }
    })
    if (typeof v === 'string') return { name: v, avatar: '' }
    return { name: (v && v.name) || '', avatar: (v && v.avatar) || '' }
  } catch {
    return { name: '', avatar: '' }
  }
}

module.exports = {
  resolvePlaywright,
  resolveChromium,
  toolBinary,
  ensureContext,
  closeAccount,
  closeAll,
  cookieString,
  cookieNames,
  storageCookies,
  waitFor,
  firstPage,
  readIdentity,
  domainHit,
  contexts
}
