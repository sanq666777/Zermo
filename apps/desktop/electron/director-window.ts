/**
 * Zero fork — the director's console backend for the embedded Agent-page TV.
 *
 * The console is a local CozyClay studio (a separate program, AGPL-3.0, installed on first use
 * by `scripts/director/studio.mjs`). Its page is the "editor" that every agent's director tools
 * drive, so there is exactly one, owned here. The TV itself is NOT a window: the renderer embeds
 * the studio page in a TV frame on the Agent page, so this process only owns the studio (its
 * install / start / stop) and, when an agent asks for the console, BROADCASTS that request to
 * every window's renderer — the renderer navigates to the Agent page and lights the TV. Turning
 * the TV off calls `closeDirector` and stops the studio. Quitting Zermo calls `stop()` as a final
 * cleanup.
 */

import { spawn, spawnSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'

import { ipcMain } from 'electron'

interface DirectorOptions {
  hermesHome: string
  isQuitting: () => boolean
  log?: (line: string) => void
}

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
  let watcher: fs.FSWatcher | null = null
  let lastRequest = 0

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
    // The bridge starts a headless page only when this window never answered; with the TV embedded
    // in the renderer there is no window window to answer, so this cleans up any fallback a prior
    // layout left behind.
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

  const onRequest = () => {
    try {
      const request = JSON.parse(fs.readFileSync(requestFile, 'utf8')) as { at?: number }
      const at = Number(request.at) || 0

      if (at <= lastRequest) {
        return
      }

      lastRequest = at

      // An agent asked for the console: make sure the studio is running silently in the background.
      // No window is created, nothing is shown — the user opens the TV themselves from the Agent page.
      runStudio('ensure').catch(error => log(`agent open request failed: ${error}`))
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
          // Light the TV: make sure the studio is running (the renderer's TV then embeds its page).
          await runStudio('ensure')

          return { ok: true }
        } catch (error) {
          log(`open failed: ${error}`)

          return { ok: false, error: String(error instanceof Error ? error.message : error) }
        }
      })

      ipcMain.handle('hermes:director:close', async () => {
        try {
          stopHeadlessFallback()
          await runStudio('stop')

          return { ok: true }
        } catch (error) {
          log(`stop failed: ${error}`)

          return { ok: false, error: String(error instanceof Error ? error.message : error) }
        }
      })
    },
    stop() {
      watcher?.close()
      watcher = null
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
