'use strict'

const fs = require('fs')

const store = require('./store')
const browser = require('./browser')

const PLATFORMS = {
  douyin: {
    id: 'douyin',
    label: '抖音',
    loginUrl: 'https://creator.douyin.com/',
    uploadUrl: 'https://creator.douyin.com/creator-micro/content/upload',
    dataUrl: 'https://creator.douyin.com/creator-micro/content/manage',
    cookieDomains: ['douyin.com', 'creator.douyin.com'],
    authCookies: ['sessionid', 'sessionid_ss', 'sid_tt', 'sid_guard'],
    loggedInUrlRe: /creator\.douyin\.com\/creator-micro\//i,
    loginPageUrlRe: /login|passport/i,
    titleMax: 30
  },
  wechat_channels: {
    id: 'wechat_channels',
    label: '微信视频号',
    loginUrl: 'https://channels.weixin.qq.com/login.html',
    uploadUrl: 'https://channels.weixin.qq.com/platform/post/create',
    dataUrl: 'https://channels.weixin.qq.com/platform/post/list',
    cookieDomains: ['channels.weixin.qq.com', 'weixin.qq.com'],
    authCookies: ['sessionid', 'pass_ticket', 'wxuin', 'wxtokenkey'],
    loggedInUrlRe: /channels\.weixin\.qq\.com\/platform\//i,
    loginPageUrlRe: /\/login/i,
    titleMax: 16
  },
  xiaohongshu: {
    id: 'xiaohongshu',
    label: '小红书',
    loginUrl: 'https://creator.xiaohongshu.com/login',
    uploadUrl: 'https://creator.xiaohongshu.com/publish/publish',
    dataUrl: 'https://creator.xiaohongshu.com/creator/notemanage',
    cookieDomains: ['xiaohongshu.com', 'creator.xiaohongshu.com'],
    authCookies: [
      'web_session',
      'customer-sso-sid',
      'access-token-creator.xiaohongshu.com',
      'x-user-id-creator.xiaohongshu.com',
      'galaxy_creator_session_id'
    ],
    loggedInUrlRe: /creator\.xiaohongshu\.com\/(new\/home|publish|creator|new)/i,
    loginPageUrlRe: /\/login/i,
    titleMax: 20
  }
}

function spec(platform) {
  const s = PLATFORMS[platform]
  if (!s) throw new Error('不支持的平台：' + platform)
  return s
}

function authSignals(names, s) {
  return s.authCookies.filter((n) => names.includes(n))
}

function shallowStatus(account) {
  const s = spec(account.platform)
  const cookies = browser.storageCookies(account.id)
  const names = cookies.filter((c) => browser.domainHit(c.domain, s.cookieDomains)).map((c) => c.name)
  const signals = authSignals(names, s)
  return {
    loggedIn: signals.length > 0,
    authSignals: signals,
    cookieCount: names.length,
    checked: 'cookies'
  }
}

async function login(account, { timeoutMs = 300000 } = {}) {
  const s = spec(account.platform)
  const ctx = await browser.ensureContext(account, { headless: false })
  const page = await browser.firstPage(ctx)
  try {
    await page.goto(s.loginUrl, { waitUntil: 'domcontentloaded', timeout: 45000 })
  } catch {}
  let seenUrl = page.url()
  const ok = await browser.waitFor(async () => {
    const names = await browser.cookieNames(ctx, s.cookieDomains)
    const url = page.url()
    seenUrl = url
    const has = authSignals(names, s).length > 0
    if (!has) return false
    if (s.loginPageUrlRe.test(url)) return false
    return s.loggedInUrlRe.test(url) || !/login/i.test(url)
  }, timeoutMs, 2000)
  if (!ok) {
    return { ok: false, needLogin: true, error: '等待扫码超时（' + Math.round(timeoutMs / 1000) + ' 秒），窗口还开着可以继续扫', url: seenUrl }
  }
  await browser.closeAccount(account.id)
  const fresh = store.readAccounts().find((a) => a.id === account.id) || account
  const patch = await refreshIdentity(fresh)
  return { ok: true, ...shallowStatus({ ...fresh, ...(patch || {}) }), nickname: (patch && patch.nickname) || fresh.nickname || '', avatar: (patch && patch.avatar) || fresh.avatar || '', url: seenUrl }
}

async function logout(account) {
  await browser.closeAccount(account.id)
  try {
    fs.rmSync(store.storageFile(account.id), { force: true })
  } catch {}
  try {
    fs.rmSync(store.profileDir(account.id), { recursive: true, force: true })
  } catch {}
  return { ok: true }
}

async function openPage(account, url, { headless = true } = {}) {
  const ctx = await browser.ensureContext(account, { headless, authNames: spec(account.platform).authCookies })
  const page = await browser.firstPage(ctx)
  try {
    await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 45000 })
  } catch {}
  return { ctx, page }
}

async function douyinContext(account) {
  const s = spec('douyin')
  const { ctx, page } = await openPage(account, s.uploadUrl)
  const url = page.url()
  if (s.loginPageUrlRe.test(url) || !s.loggedInUrlRe.test(url)) {
    await page.waitForTimeout(1500)
  }
  let cookie = await browser.cookieString(ctx, s.cookieDomains)
  if (!/sid_tt=|sessionid=/.test(cookie)) {
    return { ok: false, needLogin: true, error: '抖音登录态没了，请重新扫码' }
  }
  let ls = {}
  const readLs = async () => {
    const raw = await page.evaluate(() =>
      JSON.stringify({
        crypt: localStorage.getItem('security-sdk/s_sdk_crypt_sdk'),
        sign: localStorage.getItem('security-sdk/s_sdk_sign_data_key/web_protect')
      })
    )
    return JSON.parse(raw || '{}') || {}
  }
  for (let i = 0; i < 20; i++) {
    try {
      ls = await readLs()
    } catch {}
    if (ls.crypt && ls.sign) break
    await page.waitForTimeout(1000)
  }
  if (!ls.crypt || !ls.sign) {
    return { ok: false, needLogin: true, error: '账号信息缺失：页面里没有 security-sdk 数据，登录态可能失效，请重新扫码' }
  }
  cookie +=
    ';security-sdk/s_sdk_crypt_sdk=' + encodeURIComponent(ls.crypt) +
    ';security-sdk/s_sdk_sign_data_key/web_protect=' + encodeURIComponent(ls.sign)
  return { ok: true, cookie, page, ctx }
}

const XHS_POST_NOTE_JS = (slot, bodyJSON, headed = false) => `(() => {
  const K = ${JSON.stringify(slot)};
  const body = ${JSON.stringify(bodyJSON)};
  window[K] = { pending: true, at: Date.now() };
  const safe = (v) => { try { return JSON.stringify(v, (k, x) => (k === 'request' || k === 'config' || k === 'socket' ? undefined : x)); } catch (e) { return String(v); } };
  try {
    window.webpackChunkugc.push([[Symbol('xhs-note')], {}, function (r) {
      try {
        let api = null, url = '';
        for (const id of Object.keys(r.m || {})) {
          const src = String(r.m[id] || '');
          try {
            if (!url && src.includes('POST_NOTE')) {
              const m = r(id);
              if (m && m.S && typeof m.S.POST_NOTE === 'string' && m.S.POST_NOTE.includes('web_api/sns/v2/note')) url = m.S.POST_NOTE;
            }
            if (!api && (src.includes('LV:') || src.includes('LV,'))) {
              const m = r(id);
              if (m && m.LV && typeof m.LV.post === 'function') api = m.LV;
            }
          } catch (e) {}
          if (api && url) break;
        }
        if (!api) { const m = r(21069); if (m && m.LV) api = m.LV; }
        if (!url) { const m = r(89775); if (m && m.S && m.S.POST_NOTE) url = m.S.POST_NOTE; }
        if (!api || !url) { window[K] = { ok: false, error: '页面里没找到发布接口（小红书改版了）' }; return; }
        api.post(url, body, { transform: false, extractData: false, timeout: ${headed ? 180000 : 30000}, headers: { 'Content-Type': 'application/json;charset=UTF-8' } }).then(
          (res) => { window[K] = { ok: true, resJson: safe(res && res.data !== undefined ? res.data : res) }; },
          (e) => {
            // The page's interceptors reject with their own error objects: the platform's answer may sit
            // on e.response.data, e.data or the error itself. Keep all of it so a failure says why.
            const resp = (e && e.response && e.response.data) || (e && e.data) || null;
            window[K] = { ok: false, error: String((e && (e.msg || e.message || e)) || e),
              httpStatus: (e && e.response && e.response.status) || (e && e.status) || 0,
              code: e && (e.code !== undefined ? e.code : (resp && resp.code)),
              respJson: safe(resp || { msg: e && e.msg, code: e && e.code, success: e && e.success, keys: e ? Object.keys(e).slice(0, 12) : [] }) };
          }
        );
      } catch (e) { window[K] = { ok: false, error: '页面签名调用失败：' + String((e && e.message) || e) }; }
    }]);
  } catch (e) { window[K] = { ok: false, error: '页面签名注入失败：' + String((e && e.message) || e) }; }
  return true;
})()`

async function xhsContext(account, { headed = false } = {}) {
  const s = spec('xiaohongshu')
  const { ctx, page } = await openPage(account, s.uploadUrl, { headless: !headed })
  if (headed) {
    try { await page.bringToFront() } catch {}
  }
  await page.waitForTimeout(1500)
  const url = page.url()
  if (s.loginPageUrlRe.test(url) || !s.loggedInUrlRe.test(url)) {
    return { ok: false, needLogin: true, error: '小红书登录态没了，请重新扫码' }
  }
  const cookie = await browser.cookieString(ctx, s.cookieDomains)
  if (!/web_session=|customer-sso-sid=|access-token-creator/.test(cookie)) {
    return { ok: false, needLogin: true, error: '小红书登录态没了，请重新扫码' }
  }
  const sign = async (bodyJSON) => {
    await page.waitForFunction('typeof window._webmsxyw === "function"', { timeout: 30000 }).catch(() => {})
    const raw = await page.evaluate(
      `(() => { try { const r = window._webmsxyw('/web_api/sns/v2/note', ${JSON.stringify(bodyJSON)}); return JSON.stringify(r); } catch (e) { return JSON.stringify({ error: String((e && e.message) || e) }); } })()`
    )
    let o = {}
    try {
      o = JSON.parse(raw || '{}')
    } catch {}
    if (o.error) throw new Error(o.error)
    return { xs: o['X-s'], xt: o['X-t'] }
  }
  let postSeq = 0
  const postNote = async (bodyJSON) => {
    const slot = '__hermesXhsNote' + Date.now() + '_' + ++postSeq
    try {
      await page.evaluate(XHS_POST_NOTE_JS(slot, bodyJSON, headed))
    } catch (e) {
      return { ok: false, error: '页面里发起发布失败：' + String((e && e.message) || e) }
    }
    // A visible window may be waiting on the owner to pass the platform's slider check.
    const polls = headed ? 360 : 70
    for (let i = 0; i < polls; i++) {
      await page.waitForTimeout(500)
      let st = null
      try {
        st = await page.evaluate(`JSON.stringify(window['${slot}'] || null)`)
      } catch {}
      let o = null
      try {
        o = JSON.parse(st || 'null')
      } catch {}
      if (!o) continue
      if (o.pending) continue
      delete o.pending
      if (o.resJson) {
        try {
          o.res = JSON.parse(o.resJson)
        } catch {}
      }
      if (o.respJson) {
        try {
          o.resp = JSON.parse(o.respJson)
        } catch {}
      }
      return o
    }
    return { ok: false, timedOut: true }
  }
  return { ok: true, cookie, sign, postNote, page, ctx }
}

async function wechatContext(account) {
  const s = spec('wechat_channels')
  const { ctx, page } = await openPage(account, s.dataUrl)
  await page.waitForTimeout(1500)
  const url = page.url()
  if (s.loginPageUrlRe.test(url)) {
    return { ok: false, needLogin: true, error: '视频号登录态过期，请重新扫码登录' }
  }
  const cookie = await browser.cookieString(ctx, s.cookieDomains)
  if (cookie.length < 20) {
    return { ok: false, needLogin: true, error: '视频号登录态没了，请重新扫码' }
  }
  const apiPost = async (p, bodyObj) => {
    const raw = await page.evaluate(
      `(async () => {
        try {
          const r = await fetch('/cgi-bin/mmfinderassistant-bin${p}', {
            method: 'POST', credentials: 'include',
            headers: { 'Content-Type': 'application/json' },
            body: ${JSON.stringify(JSON.stringify(bodyObj || {}))}
          });
          return JSON.stringify({ status: r.status, text: (await r.text()).slice(0, 400000) });
        } catch (e) { return JSON.stringify({ status: 0, text: String((e && e.message) || e) }); }
      })()`
    )
    let o = {}
    try {
      o = JSON.parse(raw || '{}')
    } catch {}
    let json = null
    try {
      json = JSON.parse(o.text)
    } catch {}
    if (!o.status && /login(\.html)?/i.test(String(page.url() || ''))) {
      return { status: 401, text: 'NEED_LOGIN', json: { errCode: 300330, errMsg: '视频号登录态过期，请重新扫码' } }
    }
    return { status: o.status || 0, text: String(o.text || ''), json }
  }
  return { ok: true, cookie, apiPost, page, ctx }
}

async function prepare(account) {
  if (account.platform === 'douyin') return douyinContext(account)
  if (account.platform === 'xiaohongshu') return xhsContext(account)
  if (account.platform === 'wechat_channels') return wechatContext(account)
  return { ok: false, error: '不支持的平台：' + account.platform }
}

async function deepStatus(account) {
  try {
    const ctx = await prepare(account)
    if (!ctx.ok) return { loggedIn: false, needLogin: !!ctx.needLogin, error: ctx.error || '', checked: 'page' }
    return { loggedIn: true, needLogin: false, checked: 'page' }
  } catch (e) {
    return { loggedIn: false, error: String((e && e.message) || e), checked: 'page' }
  }
}

// A freshly signed-in account carries the platform's own name and avatar.
// Accounts are added without naming them, so this fills in the identity the
// platforms give us and replaces a placeholder name, never a user rename.
// Writes a platform-reported identity onto the account: nickname and avatar always follow the
// platform (they change when the owner renames there); `name` only replaces the placeholder.
function applyIdentity(account, identity) {
  const name = String((identity && identity.name) || '').trim()
  const avatar = String((identity && identity.avatar) || '').trim()
  const patch = {}
  if (name) patch.nickname = name
  if (avatar) patch.avatar = avatar
  if (name && (!account.name || account.name === '待登录')) patch.name = name
  if (Object.keys(patch).length) {
    patch.identityAt = new Date().toISOString()
    store.updateAccount(account.id, patch)
  }
  return patch
}

async function wechatIdentity(ctx) {
  const r = await ctx.apiPost('/auth/auth_data', {
    timestamp: Date.now().toString(), _log_finder_uin: '', _log_finder_id: '', rawKeyBuff: null,
    pluginSessionId: null, scene: 7, reqScene: 7
  })
  const u = r && r.json && r.json.data && r.json.data.finderUser
  if (!u || !u.finderUsername) return null
  return { name: u.nickname || '', avatar: u.headImgUrl || u.headUrl || u.avatarUrl || u.headImg || '' }
}

async function refreshIdentity(account) {
  const s = spec(account.platform)
  try {
    const ctx = await prepare(account)
    if (!ctx.ok) return null
    if (account.platform === 'wechat_channels' && ctx.apiPost) {
      const found = await wechatIdentity(ctx).catch(() => null)
      if (found && (found.name || found.avatar)) return applyIdentity(account, found)
    }
    const page = await browser.firstPage(ctx)
    const identity = { name: '', avatar: '' }
    const identityUrls = [s.dataUrl, s.uploadUrl].filter(Boolean)
    for (const target of identityUrls) {
      try { await page.goto(target, { waitUntil: 'domcontentloaded', timeout: 30000 }) } catch {}
      for (let i = 0; i < 6; i++) {
        await page.waitForTimeout(700)
        const found = await browser.readIdentity(page)
        identity.name = identity.name || found.name
        identity.avatar = identity.avatar || found.avatar
        if (identity.name && identity.avatar) break
      }
      if (identity.name && identity.avatar) break
    }
    return applyIdentity(account, identity)
  } catch {
    return null
  }
}

module.exports = {
  PLATFORMS,
  spec,
  shallowStatus,
  deepStatus,
  refreshIdentity,
  applyIdentity,
  login,
  logout,
  prepare,
  douyinContext,
  xhsContext,
  wechatContext
}
