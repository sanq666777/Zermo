/**
 * Zero fork — the director's console backend for the embedded Agent-page TV.
 *
 * The console is a local CozyClay studio (a separate program, AGPL-3.0, installed on first use
 * by `scripts/director/studio.mjs`). Its page is the "editor" that every agent's director tools
 * drive, so there is exactly one, owned here. The renderer embeds that page in a TV frame; turning
 * the TV off calls `close()` and stops the studio and its headless fallback. Quitting Zermo calls
 * `stop()` as a final cleanup.
 */

import { spawn, spawnSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'

import { BrowserWindow, ipcMain, shell } from 'electron'

interface DirectorOptions {
  hermesHome: string
  getIconPath?: () => string | undefined
  isQuitting: () => boolean
  log?: (line: string) => void
}

const STUDIO_URL = 'http://127.0.0.1:5180/app/'

function payloadRoot(): string {
  return path.join(process.resourcesPath, 'agent-payload')
}

function findNode(): string | null {
  const tools = path.join(payloadRoot(), 'tools')

  try {
    for (const name of fs.readdirSync(tools)) {
      if (name.startsWith('node-')) {
        const exe = path.join(tools, name, process.platform === 'win32' ? 'node.exe' : 'bin/node')

        if (fs.existsSync(exe)) {
          return exe
        }
      }
    }
  } catch {
    // Not a bundled install: fall back to PATH below.
  }

  return 'node'
}

export function createDirectorWindow(options: DirectorOptions) {
  const home = path.join(options.hermesHome, 'director')
  const requestFile = path.join(home, 'open-request.json')
  const studioScript = path.join(payloadRoot(), 'hermes-agent', 'scripts', 'director', 'studio.mjs')
  const log = (line: string) => options.log?.(`[director] ${line}`)
  let win: BrowserWindow | null = null
  let starting: Promise<void> | null = null
  let watcher: fs.FSWatcher | null = null
  let lastRequest = 0
  let tvOff = false

  const runStudio = (verb: 'ensure' | 'install' | 'status' | 'stop') =>
    new Promise<string>((resolve, reject) => {
      const child = spawn(findNode() ?? 'node', [studioScript, verb], {
        env: { ...process.env, ZERMO_DIRECTOR_HOME: home },
        stdio: ['ignore', 'pipe', 'pipe'],
        windowsHide: true
      })

      let err = ''
      let out = ''
      child.stdout.on('data', d => (out += d))
      child.stderr.on('data', d => (err += d))
      child.on('error', reject)
      child.on('close', code => (code === 0 ? resolve(out) : reject(new Error(err.trim() || `studio ${verb} exited ${code}`))))
    })

  const stopHeadlessFallback = () => {
    // The bridge starts a headless page only when this window never answered; once the real
    // window is up, two editors would split the set.
    const pidFile = path.join(home, 'headless.pid')

    try {
      const pid = Number(fs.readFileSync(pidFile, 'utf8'))
      fs.rmSync(pidFile, { force: true })

      if (pid) {
        if (process.platform === 'win32') {
          spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], { stdio: 'ignore', windowsHide: true })
        } else {
          process.kill(pid)
        }
      }
    } catch {
      // No fallback running.
    }
  }

  const createWindow = (show: boolean) => {
    const created = new BrowserWindow({
      width: 1480,
      height: 920,
      minWidth: 900,
      minHeight: 600,
      show,
      title: '导演台',
      icon: options.getIconPath?.(),
      autoHideMenuBar: true,
      backgroundColor: '#1b1b1f',
      webPreferences: {
        // Agents stage the set while the window is hidden; a throttled page would stall them.
        backgroundThrottling: false,
        contextIsolation: true,
        nodeIntegration: false,
        sandbox: true
      }
    })

    created.on('page-title-updated', event => event.preventDefault())
    created.on('close', event => {
      if (!options.isQuitting()) {
        event.preventDefault()
        created.hide()
      }
    })
    created.on('closed', () => {
      if (win === created) {
        win = null
      }
    })
    created.webContents.setWindowOpenHandler(({ url }) => {
      if (/^https?:\/\//.test(url) && !url.startsWith('http://127.0.0.1:5180/')) {
        void shell.openExternal(url)
      }

      return { action: 'deny' }
    })
    void created.loadURL(STUDIO_URL)

    return created
  }

  const open = async (show: boolean) => {
    tvOff = false
    if (!starting) {
      starting = runStudio('ensure')
        .then(() => undefined)
        .finally(() => {
          starting = null
        })
    }

    await starting

    if (!win || win.isDestroyed()) {
      win = createWindow(show)
      stopHeadlessFallback()
    } else if (win.webContents.getURL() === '' || win.webContents.isCrashed()) {
      void win.loadURL(STUDIO_URL)
    }

    if (show) {
      if (win.isMinimized()) {
        win.restore()
      }

      win.show()
      win.focus()
    }
  }

  const close = async () => {
    // A TV that is off stays off: an agent writing open-request.json must not restart the studio
    // behind the person's back. The request timestamp is still advanced so it cannot pile up.
    tvOff = true
    win?.destroy()
    win = null
    stopHeadlessFallback()

    try {
      await runStudio('stop')
    } catch (error) {
      log(`stop failed: ${error}`)
      throw error
    }
  }

  const onRequest = () => {
    try {
      const request = JSON.parse(fs.readFileSync(requestFile, 'utf8')) as { at?: number; show?: boolean }
      const at = Number(request.at) || 0

      if (at <= lastRequest) {
        return
      }

      lastRequest = at
      if (tvOff) {
        return
      }
      void open(Boolean(request.show)).catch(error => log(`open failed: ${error}`))
    } catch {
      // Partially written or removed; the next change event reads it again.
    }
  }

  return {
    start() {
      fs.mkdirSync(home, { recursive: true })
      // A request written while Zermo was closed is stale.
      lastRequest = Date.now()

      try {
        watcher = fs.watch(home, (_event, name) => {
          if (String(name) === 'open-request.json') {
            onRequest()
          }
        })
      } catch (error) {
        log(`cannot watch ${home}: ${error}`)
      }

      let installing: Promise<string> | null = null

      ipcMain.handle('hermes:director:status', async () => {
        try {
          const lines = (await runStudio('status')).trim().split(/\r?\n/)
          const status = JSON.parse(lines[lines.length - 1] || '{}')

          return { ok: true, installing: Boolean(installing), ...status }
        } catch (error) {
          return { ok: false, installing: Boolean(installing), error: String(error instanceof Error ? error.message : error) }
        }
      })

      ipcMain.handle('hermes:director:install', async () => {
        // The person pressed 一键安装; a second press joins the running install.
        installing ??= runStudio('install').finally(() => {
          installing = null
        })

        try {
          await installing

          return { ok: true }
        } catch (error) {
          log(`install failed: ${error}`)

          return { ok: false, error: String(error instanceof Error ? error.message : error) }
        }
      })

      ipcMain.handle('hermes:director:open', async () => {
        try {
          await open(true)

          return { ok: true }
        } catch (error) {
          log(`open failed: ${error}`)

          return { ok: false, error: String(error instanceof Error ? error.message : error) }
        }
      })

      ipcMain.handle('hermes:director:close', async () => {
        try {
          await close()

          return { ok: true }
        } catch (error) {
          return { ok: false, error: String(error instanceof Error ? error.message : error) }
        }
      })
    },
    stop() {
      watcher?.close()
      watcher = null
      win?.destroy()
      win = null
      stopHeadlessFallback()
      // Quit is the last cleanup and cannot await: keep the synchronous stop here.
      spawnSync(findNode() ?? 'node', [studioScript, 'stop'], {
        env: { ...process.env, ZERMO_DIRECTOR_HOME: home },
        stdio: 'ignore',
        windowsHide: true,
        timeout: 10_000
      })
    }
  }
}
