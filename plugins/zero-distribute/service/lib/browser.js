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

async function ensureContext(account, { headless = true } = {}) {
  const existing = contexts.get(account.id)
  if (existing && existing.headless === headless) {
    touch(existing)
    return existing.ctx
  }
  if (existing) await closeAccount(account.id)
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
