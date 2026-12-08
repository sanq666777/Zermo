import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import { randomBytes } from 'node:crypto'

import { BrowserWindow, type Cookie, type Session } from 'electron'

import { platformUserAgent } from './zero-login-window'

/**
 * Hidden platform pages for the distribution service — the way the original Zero published.
 *
 * Xiaohongshu and 视频号 only accept a note or a post whose request was signed by their own page
 * script, so publishing needs a live platform page next to the fast direct upload. The service used
 * to open that page in its own automated Chromium, which the platforms flag (HeadlessChrome →
 * Xiaohongshu answers 461, a slider). Here the page lives in a hidden window of this app on the
 * account's own sign-in partition: the cookies, localStorage and browser identity the platform saw at
 * sign-in, no taskbar entry, nothing on screen.
 *
 * The service reaches it over loopback with a per-launch token written next to its data
 * (`<distribution>/page-bridge.json`). Only the three platforms' pages can be opened.
 */

const ALLOWED_HOSTS = /(^|\.)(douyin\.com|xiaohongshu\.com|weixin\.qq\.com|qq\.com)$/i
const IDLE_CLOSE_MS = 5 * 60_000
const LOAD_TIMEOUT_MS = 45_000

interface Entry {
  timer?: NodeJS.Timeout
  win: BrowserWindow
}

export interface ZeroPageBridgeOptions {
  distDir: string
  getSession: (accountId: string) => Session
  log: (message: string) => void
}

function allowedUrl(raw: unknown): string {
  const url = new URL(String(raw || ''))

  if (url.protocol !== 'https:' || !ALLOWED_HOSTS.test(url.hostname)) {
    throw new Error(`not a platform page: ${url.hostname}`)
  }

  return url.toString()
}

function readBody(req: http.IncomingMessage): Promise<Record<string, unknown>> {
  return new Promise((resolve, reject) => {
    let size = 0
    const chunks: Buffer[] = []

    req.on('data', chunk => {
      size += chunk.length

      if (size > 20 * 1024 * 1024) {
        reject(new Error('body too large'))
        req.destroy()

        return
      }

      chunks.push(chunk)
    })
    req.on('end', () => {
      try {
        resolve(JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}'))
      } catch (error) {
        reject(error)
      }
    })
    req.on('error', reject)
  })
}

function cookieView(cookie: Cookie) {
  return {
    domain: cookie.domain || '',
    expires: typeof cookie.expirationDate === 'number' ? cookie.expirationDate : -1,
    httpOnly: !!cookie.httpOnly,
    name: cookie.name,
    path: cookie.path || '/',
    secure: !!cookie.secure,
    value: cookie.value
  }
}

/** Stored cookies (Playwright storageState shape) → the partition, only when it has none of the
 *  platform's auth cookies yet (an account signed in before this bridge existed). A partition that
 *  already holds a session keeps it: those are the freshest cookies. */
async function seedIfEmpty(ses: Session, stored: unknown, authNames: string[]): Promise<void> {
  if (!Array.isArray(stored) || stored.length === 0) {
    return
  }

  const have = await ses.cookies.get({})

  if (authNames.length && have.some(c => authNames.includes(c.name))) {
    return
  }

  for (const raw of stored as Array<Record<string, unknown>>) {
    const name = String(raw.name || '')
    const domain = String(raw.domain || '')
    const cookiePath = String(raw.path || '/') || '/'

    if (!name || !domain) {
      continue
    }

    try {
      await ses.cookies.set({
        url: `https://${domain.replace(/^\./, '')}${cookiePath.startsWith('/') ? cookiePath : `/${cookiePath}`}`,
        name,
        value: String(raw.value || ''),
        domain,
        path: cookiePath,
        secure: !!raw.secure,
        httpOnly: !!raw.httpOnly,
        ...(typeof raw.expires === 'number' && raw.expires > 0 ? { expirationDate: raw.expires } : {}),
        sameSite: raw.sameSite === 'None' ? 'no_restriction' : raw.sameSite === 'Strict' ? 'strict' : 'lax'
      })
    } catch {
      // A cookie the jar refuses is one the page sets again on load.
    }
  }
}

export function startZeroPageBridge({ distDir, getSession, log }: ZeroPageBridgeOptions): () => void {
  const token = randomBytes(24).toString('hex')
  const pages = new Map<string, Entry>()

  const touch = (accountId: string, entry: Entry) => {
    if (entry.timer) {
      clearTimeout(entry.timer)
    }

    entry.timer = setTimeout(() => close(accountId), IDLE_CLOSE_MS)
    entry.timer.unref?.()
  }

  const close = (accountId: string) => {
    const entry = pages.get(accountId)

    pages.delete(accountId)

    if (entry?.timer) {
      clearTimeout(entry.timer)
    }

    if (entry && !entry.win.isDestroyed()) {
      entry.win.destroy()
    }
  }

  const load = async (win: BrowserWindow, url: string) => {
    await Promise.race([
      win.loadURL(url).catch(() => undefined),
      new Promise(resolve => setTimeout(resolve, LOAD_TIMEOUT_MS))
    ])
  }

  const pageFor = (accountId: string): BrowserWindow => {
    const existing = pages.get(accountId)

    if (existing && !existing.win.isDestroyed()) {
      touch(accountId, existing)

      return existing.win
    }

    const ses = getSession(accountId)

    ses.setUserAgent(platformUserAgent())
    ses.setPermissionRequestHandler((_contents, _permission, callback) => callback(false))

    // show:false + skipTaskbar: never on screen, never in the taskbar. backgroundThrottling off so
    // the platform's own timers (signing, upload callbacks) run at full speed while hidden.
    const win = new BrowserWindow({
      show: false,
      skipTaskbar: true,
      width: 1280,
      height: 900,
      webPreferences: {
        backgroundThrottling: false,
        contextIsolation: true,
        nodeIntegration: false,
        sandbox: true,
        session: ses,
        webSecurity: true
      }
    })

    win.webContents.setAudioMuted(true)
    win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
    const entry: Entry = { win }

    pages.set(accountId, entry)
    touch(accountId, entry)

    return win
  }

  const server = http.createServer(async (req, res) => {
    const reply = (status: number, body: unknown) => {
      res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' })
      res.end(JSON.stringify(body))
    }

    if (req.method !== 'POST' || req.headers['x-bridge-token'] !== token) {
      return reply(403, { ok: false, error: 'forbidden' })
    }

    try {
      const body = await readBody(req)
      const accountId = String(body.accountId || '')

      if (!/^[A-Za-z0-9_-]{1,64}$/.test(accountId)) {
        return reply(400, { ok: false, error: 'bad account id' })
      }

      const route = req.url || ''

      if (route === '/close') {
        close(accountId)

        return reply(200, { ok: true })
      }

      if (route === '/open' || route === '/goto') {
        const url = allowedUrl(body.url)
        const ses = getSession(accountId)

        if (route === '/open') {
          await seedIfEmpty(ses, body.cookies, Array.isArray(body.authNames) ? body.authNames.map(String) : [])
        }

        const win = pageFor(accountId)

        await load(win, url)

        return reply(200, { ok: true, url: win.webContents.getURL() })
      }

      const entry = pages.get(accountId)

      if (!entry || entry.win.isDestroyed()) {
        return reply(409, { ok: false, error: 'page not open' })
      }

      touch(accountId, entry)
      const { webContents } = entry.win

      if (route === '/url') {
        return reply(200, { ok: true, url: webContents.getURL() })
      }

      if (route === '/eval') {
        const value = await webContents.executeJavaScript(String(body.code || 'undefined'), true)

        return reply(200, { ok: true, value: value === undefined ? null : value, url: webContents.getURL() })
      }

      if (route === '/cookies') {
        const cookies = await entry.win.webContents.session.cookies.get({})

        return reply(200, { ok: true, cookies: cookies.map(cookieView) })
      }

      return reply(404, { ok: false, error: 'not found' })
    } catch (error) {
      return reply(200, { ok: false, error: String((error as Error)?.message || error) })
    }
  })

  server.requestTimeout = 0
  server.headersTimeout = 0
  server.listen(0, '127.0.0.1', () => {
    const address = server.address()
    const port = typeof address === 'object' && address ? address.port : 0

    try {
      fs.mkdirSync(distDir, { recursive: true })
      fs.writeFileSync(
        path.join(distDir, 'page-bridge.json'),
        JSON.stringify({ port, token, pid: process.pid }),
        { encoding: 'utf8', mode: 0o600 }
      )
      log(`zero page bridge on 127.0.0.1:${port}`)
    } catch (error) {
      log(`zero page bridge could not write its address: ${String(error)}`)
    }
  })

  return () => {
    for (const id of [...pages.keys()]) {
      close(id)
    }

    server.close()

    try {
      fs.rmSync(path.join(distDir, 'page-bridge.json'), { force: true })
    } catch {
      // best effort
    }
  }
}
