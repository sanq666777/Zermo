'use strict'

/**
 * 把旧 Zero 分区里的 localStorage 搬进 Hermes 的 Playwright storageState。
 *
 * 抖音直连签名要用的 security-sdk 私钥只存在 localStorage 里，不在 cookie 里。
 * Electron 分区把 profile 直接放在分区根目录；普通 Chromium 用 Default/ 子目录，
 * 所以先拷到临时 profile 的 Default/Local Storage，再用 Chromium 自己读出来。
 */

const fs = require('fs')
const os = require('os')
const path = require('path')

const store = require('../lib/store')
const browser = require('../lib/browser')

const ORIGINS = {
  douyin: 'https://creator.douyin.com',
  xiaohongshu: 'https://creator.xiaohongshu.com',
  wechat_channels: 'https://channels.weixin.qq.com'
}

async function dump(account, partitionDir, tmpRoot) {
  const origin = ORIGINS[account.platform]
  if (!origin) return null
  const src = path.join(partitionDir, 'Local Storage')
  if (!fs.existsSync(src)) return null
  const dir = path.join(tmpRoot, account.id)
  fs.rmSync(dir, { recursive: true, force: true })
  fs.mkdirSync(path.join(dir, 'Default'), { recursive: true })
  fs.cpSync(src, path.join(dir, 'Default', 'Local Storage'), { recursive: true })

  const pw = browser.resolvePlaywright()
  const ctx = await pw.chromium.launchPersistentContext(dir, {
    executablePath: browser.resolveChromium(),
    headless: true,
    viewport: { width: 1280, height: 900 },
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai',
    args: ['--disable-blink-features=AutomationControlled', '--no-sandbox']
  })
  try {
    const stateFile = store.storageFile(account.id)
    if (fs.existsSync(stateFile)) {
      const state = store.readJson(stateFile, null)
      if (state && Array.isArray(state.cookies) && state.cookies.length) {
        try {
          await ctx.addCookies(state.cookies)
        } catch {}
      }
    }
    const page = ctx.pages()[0] || (await ctx.newPage())
    try {
      await page.goto(origin + '/', { waitUntil: 'domcontentloaded', timeout: 45000 })
      await page.waitForTimeout(3500)
    } catch {}
    const entries = await page.evaluate(() =>
      Object.keys(localStorage).map((k) => ({ name: k, value: String(localStorage.getItem(k) || '') }))
    )
    return { origin, entries }
  } finally {
    try {
      await ctx.close()
    } catch {}
    fs.rmSync(dir, { recursive: true, force: true })
  }
}

async function main() {
  const zeroPartitions = path.join(process.env.APPDATA || '', 'zero', 'Partitions')
  const accounts = store.readAccounts()
  const tmpRoot = path.join(store.DIST, 'tmp', 'migrate')
  fs.mkdirSync(tmpRoot, { recursive: true })
  for (const account of accounts) {
    const pdir = path.join(zeroPartitions, 'zero-acct-' + account.id)
    if (!fs.existsSync(pdir)) {
      console.log(account.id, account.platform, 'skip: no partition')
      continue
    }
    let got
    try {
      got = await dump(account, pdir, tmpRoot)
    } catch (e) {
      console.log(account.id, account.platform, 'ERR', e.message)
      continue
    }
    if (!got) {
      console.log(account.id, account.platform, 'skip: no local storage')
      continue
    }
    const state = store.readJson(store.storageFile(account.id), { cookies: [], origins: [] })
    state.origins = (state.origins || []).filter((o) => o.origin !== got.origin)
    state.origins.push({ origin: got.origin, localStorage: got.entries })
    store.writeJson(store.storageFile(account.id), state)
    console.log(account.id, account.platform, 'localStorage entries=', got.entries.length)
  }
}

main().catch((e) => {
  console.error(e)
  process.exit(1)
})
