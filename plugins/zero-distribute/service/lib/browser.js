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

async function ensureBrowser(headless) {
  const key = headless ? 'headless' : 'headed'
  const existing = browsers.get(key)
  if (existing && existing.isConnected()) return existing
  const pw = resolvePlaywright()
  const b = await pw.chromium.launch({
    executablePath: resolveChromium(),
    headless,
    args: ['--disable-blink-features=AutomationControlled', '--no-sandbox']
  })
  browsers.set(key, b)
  return b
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
  const ctx = await browser.newContext({
    storageState: fs.existsSync(file) ? file : undefined,
    viewport: { width: 1280, height: 900 },
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai',
    acceptDownloads: true
  })
  const entry = { id: account.id, ctx, headless }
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

async function firstPage(ctx) {
  const pages = ctx.pages()
  if (pages.length) return pages[pages.length - 1]
  return await ctx.newPage()
}

async function readIdentity(page) {
  try {
    const v = await page.evaluate(() => {
      const sels = [
        '.account-name', '.user-name', '.nickname', '.finder-nickname', '.name',
        '[class*="nickname"]', '[class*="account-name"]', '[class*="userName"]'
      ]
      for (const s of sels) {
        const el = document.querySelector(s)
        const t = el && (el.textContent || '').trim()
        if (t && t.length <= 40) return t
      }
      const img = document.querySelector('img[class*="avatar"], .avatar img, [class*="avatar"] img')
      return { name: '', avatar: img ? img.src : '' }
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
