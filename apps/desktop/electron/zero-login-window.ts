import {
  type BrowserWindow,
  type BrowserWindowConstructorOptions,
  type Cookie,
  ipcMain,
  type Session
} from 'electron'

import { createWindowOpenHandler } from './window-open-policy'

/**
 * Platform sign-in for the distribution accounts, inside the app.
 *
 * The distribution service publishes through its own headless browser, but the
 * QR sign-in belongs to the user: it opens a Hermes window on a dedicated
 * partition (one per account, so two 视频号 accounts never share a jar), waits
 * for the platform's auth cookies, records the page localStorage the platforms
 * need for their request signatures, and hands both to the service so the
 * headless publisher can use the same identity. Nothing here talks to a
 * platform API; the page is the platform's own login page.
 */

export const ZERO_LOGIN_PARTITION_PREFIX = 'persist:hermes-zero-login-'

const SERVICE_URL = `http://127.0.0.1:${process.env.HERMES_DIST_PORT || 3781}`
const POLL_MS = 1500
const LOGIN_TIMEOUT_MS = 5 * 60_000

interface PlatformSpec {
  auth: readonly string[]
  backend: string
  label: string
  url: string
}

const PLATFORMS: Record<string, PlatformSpec> = {
  douyin: {
    auth: ['sessionid', 'sid_tt'],
    backend: 'https://creator.douyin.com/creator-micro/data-center/operation',
    label: '抖音',
    url: 'https://www.douyin.com/'
  },
  wechat_channels: {
    auth: ['sessionid', 'wxuin'],
    backend: 'https://channels.weixin.qq.com/platform/post/list',
    label: '视频号',
    url: 'https://channels.weixin.qq.com/login.html'
  },
  xiaohongshu: {
    auth: ['web_session'],
    backend: 'https://creator.xiaohongshu.com/creator/notemanage',
    label: '小红书',
    url: 'https://creator.xiaohongshu.com/login'
  }
}

export interface ZeroLoginRequest {
  accountId: string
  platform: string
}

export interface ZeroLoginResult {
  canceled?: boolean
  cookies?: number
  error?: string
  origins?: number
  ok: boolean
}

export interface ZeroLoginDependencies {
  createWindow: (options: BrowserWindowConstructorOptions) => BrowserWindow
  getParentWindow: (webContentsId: number) => BrowserWindow | null
  getSession: (accountId: string) => Session
  isReady: () => boolean
  log: (message: string) => void
  now?: () => number
}

interface StoredOrigin {
  localStorage: Array<{ name: string; value: string }>
  origin: string
}

function authCookies(cookies: Cookie[], auth: readonly string[]): boolean {
  return auth.some(name => cookies.some(cookie => cookie.name === name))
}

/** Electron's cookie jar → Playwright storageState, the shape the service reads. */
function toPlaywrightCookies(cookies: Cookie[]) {
  return cookies.map(cookie => ({
    domain: cookie.domain || '',
    expires: typeof cookie.expirationDate === 'number' ? cookie.expirationDate : -1,
    httpOnly: !!cookie.httpOnly,
    name: cookie.name,
    path: cookie.path || '/',
    sameSite:
      cookie.sameSite === 'strict'
        ? 'Strict'
        : cookie.sameSite === 'no_restriction'
          ? 'None'
          : cookie.sameSite === 'lax'
            ? 'Lax'
            : 'Lax',
    secure: !!cookie.secure,
    value: cookie.value
  }))
}

interface StoredCookie {
  domain?: string
  expires?: number
  httpOnly?: boolean
  name?: string
  path?: string
  sameSite?: string
  secure?: boolean
  value?: string
}

interface StoredState {
  cookies?: StoredCookie[]
}

async function fetchAccountState(accountId: string): Promise<StoredState | null> {
  const response = await fetch(`${SERVICE_URL}/account/state?id=${encodeURIComponent(accountId)}`)
  const body = await response.json().catch(() => null)

  if (!response.ok || body?.ok === false) {
    throw new Error(body?.error || '发布服务没有返回这个账号的登录状态')
  }

  return body?.storage || null
}

/** Playwright storageState cookies → this account's Electron jar. */
async function seedCookies(ses: Session, cookies: StoredCookie[]): Promise<void> {
  for (const cookie of cookies) {
    const name = String(cookie.name || '')
    const value = String(cookie.value || '')
    const domain = String(cookie.domain || '')
    const path = String(cookie.path || '/') || '/'

    if (!name || !domain) {
      continue
    }

    const host = domain.replace(/^\./, '')

    try {
      await ses.cookies.set({
        url: `https://${host}${path.startsWith('/') ? path : `/${path}`}`,
        name,
        value,
        domain,
        path,
        secure: !!cookie.secure,
        httpOnly: !!cookie.httpOnly,
        ...(typeof cookie.expires === 'number' && cookie.expires > 0 ? { expirationDate: cookie.expires } : {}),
        sameSite:
          cookie.sameSite === 'None'
            ? 'no_restriction'
            : cookie.sameSite === 'Strict'
              ? 'strict'
              : 'lax'
      })
    } catch {
      // A cookie the jar refuses is one the page can set again on load.
    }
  }
}

async function readLocalStorage(win: BrowserWindow, origin: string): Promise<Array<{ name: string; value: string }>> {
  try {
    const raw = await win.webContents.executeJavaScript(
      'JSON.stringify(Object.entries(localStorage))',
      true
    )

    const entries = JSON.parse(String(raw || '[]'))

    if (!Array.isArray(entries)) {
      return []
    }

    return entries
      .filter((entry): entry is [string, string] => Array.isArray(entry) && entry.length === 2)
      .map(([name, value]) => ({ name, value: String(value) }))
  } catch {
    return []
  }
}

interface PageIdentity {
  avatar: string
  nickname: string
}

type IdentityCheck = { kind: 'ok'; identity: PageIdentity } | { kind: 'none'; message: string } | { kind: 'wait' }

/**
 * 视频号: a WeChat scan sets `sessionid`/`wxuin` even when that WeChat has no 视频号 to manage, so the
 * cookies alone do not mean the account is signed in. Ask the page's own `auth/auth_data` (the call
 * the publisher makes first) for the finder account; no finder plus the "没有可登录的视频号" card means
 * this WeChat has nothing to sign in to.
 */
async function wechatChannelsIdentity(win: BrowserWindow): Promise<IdentityCheck> {
  try {
    const raw = await win.webContents.executeJavaScript(
      `(async () => {
        const text = String((document.body && document.body.innerText) || '')
        try {
          const r = await fetch('/cgi-bin/mmfinderassistant-bin/auth/auth_data', {
            method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ timestamp: String(Date.now()), _log_finder_uin: '', _log_finder_id: '', rawKeyBuff: null, pluginSessionId: null, scene: 7, reqScene: 7 })
          })
          const j = await r.json().catch(() => null)
          const u = j && j.data && j.data.finderUser
          return JSON.stringify({ text: text.slice(0, 4000), username: u && u.finderUsername || '', nickname: u && u.nickname || '',
            avatar: u && (u.headImgUrl || u.headUrl || u.avatarUrl || u.headImg) || '' })
        } catch (e) { return JSON.stringify({ text: text.slice(0, 4000) }) }
      })()`,
      true
    )

    const info = JSON.parse(String(raw || '{}'))

    if (info.username) {
      return { kind: 'ok', identity: { nickname: String(info.nickname || ''), avatar: String(info.avatar || '') } }
    }

    if (/没有可登录的视频号/.test(String(info.text || ''))) {
      return {
        kind: 'none',
        message: '扫码的这个微信下没有可登录的视频号。请用这个视频号的管理员或运营者微信扫码（视频号助手 → 设置 → 运营者管理可以加运营者）。'
      }
    }
  } catch {
    // The page is mid-navigation; the next poll asks again.
  }

  return { kind: 'wait' }
}

/**
 * A plain desktop-Chrome user agent for the platform windows. Electron's default UA carries
 * "Electron/x" and the app name; platforms read that as an embedded or automated client, and the
 * cookies they issue are tied to it. The publisher replays the same string, so the account keeps
 * one browser identity from sign-in to publish.
 */
export function platformUserAgent(): string {
  const major = String(process.versions.chrome || '').split('.')[0] || '130'

  return `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${major}.0.0.0 Safari/537.36`
}

function originOf(rawUrl: string): string {
  try {
    return new URL(rawUrl).origin
  } catch {
    return ''
  }
}

export function registerZeroLoginIpc(deps: ZeroLoginDependencies): void {
  const open = new Map<string, BrowserWindow>()

  ipcMain.handle('hermes:zero-login', async (event, payload: unknown): Promise<ZeroLoginResult> => {
    if (!deps.isReady()) {
      return { ok: false, error: '应用还没准备好' }
    }

    const request = payload as Partial<ZeroLoginRequest> | null
    const accountId = String(request?.accountId || '')
    const platform = String(request?.platform || '')
    const spec = PLATFORMS[platform]

    if (!/^[A-Za-z0-9_-]{1,64}$/.test(accountId) || !spec) {
      return { ok: false, error: '账号或平台不对' }
    }

    const existing = open.get(accountId)

    if (existing && !existing.isDestroyed()) {
      existing.focus()

      return { ok: false, error: '这个账号的登录窗口已经打开了' }
    }

    const ses = deps.getSession(accountId)

    ses.setPermissionRequestHandler((_contents, _permission, callback) => callback(false))
    ses.setUserAgent(platformUserAgent())

    const parent = deps.getParentWindow(event.sender.id)

    const win = deps.createWindow({
      width: 1220,
      height: 840,
      minWidth: 720,
      minHeight: 560,
      show: true,
      backgroundColor: '#0b0b0e',
      title: `登录${spec.label} · 爱马仕`,
      autoHideMenuBar: true,
      ...(parent && !parent.isDestroyed() ? { parent } : {}),
      webPreferences: {
        contextIsolation: true,
        nodeIntegration: false,
        sandbox: true,
        session: ses,
        webSecurity: true
      }
    })

    open.set(accountId, win)
    win.webContents.setWindowOpenHandler(createWindowOpenHandler())

    // Platform pages size themselves for a wide window and show Chromium's
    // light scrollbars on our narrower one; that edge is the "white frame"
    // the window would otherwise wear. Scrolling still works by wheel.
    win.webContents.on('did-finish-load', () => {
      void win.webContents.insertCSS(
        '::-webkit-scrollbar{width:0!important;height:0!important;display:none!important}html{scrollbar-width:none!important}'
      )
    })

    const origins = new Map<string, StoredOrigin>()
    let settled = false
    let noFinderNote = ''

    const rememberOrigin = async () => {
      const origin = originOf(win.webContents.getURL())

      if (!origin || origin === 'null') {
        return
      }

      const localStorage = await readLocalStorage(win, origin)

      if (localStorage.length > 0) {
        origins.set(origin, { localStorage, origin })
      }
    }

    win.webContents.on('did-navigate', () => {
      void rememberOrigin()
    })

    void win.loadURL(spec.url).catch(() => undefined)

    return await new Promise<ZeroLoginResult>(resolve => {
      const finish = (result: ZeroLoginResult) => {
        if (settled) {
          return
        }

        settled = true
        clearInterval(timer)
        open.delete(accountId)

        if (!win.isDestroyed()) {
          win.close()
        }

        resolve(result)
      }

      const timer = setInterval(() => {
        if (win.isDestroyed()) {
          finish(noFinderNote ? { ok: false, error: noFinderNote } : { ok: false, canceled: true })

          return
        }
        void (async () => {
          try {
            await rememberOrigin()

            const cookies = await ses.cookies.get({})

            if (!authCookies(cookies, spec.auth)) {
              return
            }

            let identity: PageIdentity | null = null

            if (platform === 'wechat_channels') {
              const check = await wechatChannelsIdentity(win)

              if (check.kind === 'none') {
                // Keep the window: the page's own "使用其他账号登录" lets them scan with the right
                // WeChat. Say why on top of the page instead of reporting a sign-in that has no account.
                void win.webContents
                  .executeJavaScript(
                    `(() => { if (document.getElementById('hermes-login-note')) return; const d = document.createElement('div');
                      d.id = 'hermes-login-note'; d.textContent = ${JSON.stringify(check.message)};
                      d.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:2147483647;padding:10px 16px;background:#c0392b;color:#fff;font-size:14px;line-height:1.5;text-align:center';
                      document.body.appendChild(d) })()`,
                    true
                  )
                  .catch(() => undefined)
                noFinderNote = check.message

                return
              }

              if (check.kind === 'wait') {
                return
              }

              identity = check.identity
            }

            // Login pages sometimes set a cookie before the redirect finishes;
            // give the landing page a moment to write its localStorage too.
            await new Promise(done => setTimeout(done, 1200))
            await rememberOrigin()

            const body = {
              id: accountId,
              cookies: toPlaywrightCookies(cookies),
              origins: [...origins.values()],
              userAgent: platformUserAgent(),
              ...(identity ? { identity } : {})
            }

            const response = await fetch(`${SERVICE_URL}/account/import`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(body)
            })

            const answer = await response.json().catch(() => null)

            if (!response.ok || answer?.ok === false) {
              finish({ ok: false, error: answer?.error || '发布服务没有接收登录状态' })

              return
            }

            deps.log(`zero login ok account=${accountId} platform=${platform} cookies=${body.cookies.length}`)
            finish({ ok: true, cookies: body.cookies.length, origins: body.origins.length })
          } catch (error) {
            finish({ ok: false, error: String((error as Error)?.message || error) })
          }
        })()
      }, POLL_MS)

      win.on('closed', () => {
        finish(noFinderNote ? { ok: false, error: noFinderNote } : { ok: false, canceled: true })
      })

      const deadline = setTimeout(
        () => finish({ ok: false, error: '登录等待超时，可以重新点登录' }),
        LOGIN_TIMEOUT_MS
      )

      deadline.unref?.()
      win.on('closed', () => clearTimeout(deadline))
    })
  })

  // "打开后台": the same per-account window, signed in with the service's
  // stored cookies, landing on the creator's own data page.
  const openedAccounts = new Map<string, BrowserWindow>()

  ipcMain.handle('hermes:zero-open-account', async (event, payload: unknown) => {
    if (!deps.isReady()) {
      return { ok: false, error: '应用还没准备好' }
    }

    const request = payload as Partial<ZeroLoginRequest> | null
    const accountId = String(request?.accountId || '')
    const platform = String(request?.platform || '')
    const spec = PLATFORMS[platform]

    if (!/^[A-Za-z0-9_-]{1,64}$/.test(accountId) || !spec) {
      return { ok: false, error: '账号或平台不对' }
    }

    const existing = openedAccounts.get(accountId)

    if (existing && !existing.isDestroyed()) {
      existing.focus()

      return { ok: true }
    }

    let state: StoredState | null = null

    try {
      state = await fetchAccountState(accountId)
    } catch (error) {
      return { ok: false, error: String((error as Error)?.message || error) }
    }

    const ses = deps.getSession(accountId)

    ses.setPermissionRequestHandler((_contents, _permission, callback) => callback(false))
    ses.setUserAgent(platformUserAgent())

    if (state?.cookies?.length) {
      await seedCookies(ses, state.cookies)
    }

    const parent = deps.getParentWindow(event.sender.id)

    const win = deps.createWindow({
      width: 1220,
      height: 840,
      minWidth: 720,
      minHeight: 560,
      show: true,
      backgroundColor: '#0b0b0e',
      title: `后台 · ${spec.label} · 爱马仕`,
      autoHideMenuBar: true,
      ...(parent && !parent.isDestroyed() ? { parent } : {}),
      webPreferences: {
        contextIsolation: true,
        nodeIntegration: false,
        sandbox: true,
        session: ses,
        webSecurity: true
      }
    })

    openedAccounts.set(accountId, win)
    win.on('closed', () => openedAccounts.delete(accountId))
    win.webContents.setWindowOpenHandler(createWindowOpenHandler())
    win.webContents.on('did-finish-load', () => {
      void win.webContents.insertCSS(
        '::-webkit-scrollbar{width:0!important;height:0!important;display:none!important}html{scrollbar-width:none!important}'
      )
    })

    void win.loadURL(spec.backend).catch(() => undefined)

    return { ok: true }
  })
}
