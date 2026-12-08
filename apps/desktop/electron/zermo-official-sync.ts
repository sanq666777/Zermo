/**
 * Zermo: "official update" in Settings → About.
 *
 * Zermo is a fork that keeps its own changes, so the stock updater (swap the whole package for
 * the official build) would wipe them. Instead the About page asks here how far the official
 * Hermes Agent main is ahead of this install's source (a read-only `git fetch` into
 * `refs/upstream-check/main`, nothing pushed), and the Update button runs the same
 * `zermo/sync-official.ps1 -Build -Relaunch` a user can double-click: merge on a side branch,
 * stop on conflicts with zero/main untouched, otherwise build, install and reopen Zermo.
 *
 * The script runs in its own console window, detached from this process, because installing
 * closes Zermo partway through.
 */
import { execFile, spawn } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'

import { ipcMain } from 'electron'

const OFFICIAL_URL = 'https://github.com/NousResearch/hermes-agent.git'
const CHECK_REF = 'refs/upstream-check/main'
const MAIN_BRANCH = 'zero/main'

export interface OfficialSyncStatus {
  ok: boolean
  /** False when this install has no source checkout to merge into (e.g. a copied release). */
  available: boolean
  behind?: number
  officialSha?: string
  currentSha?: string
  /** Newest stable official release, e.g. "0.23.6" (null when the tags could not be read). */
  officialVersion?: null | string
  /** The version this install's source says it is, e.g. "0.23.5". */
  localVersion?: null | string
  checkedAt?: number
  error?: string
}

interface Options {
  /** Folder holding Zermo.exe; the source checkout is `<its parent>/app`. */
  releaseDir: string
  resourcesDir: string
  log?: (message: string) => void
}

function sourceDir(releaseDir: string): null | string {
  const candidates = [process.env.ZERMO_SOURCE_DIR, path.join(path.dirname(releaseDir), 'app')]

  for (const dir of candidates) {
    if (dir && fs.existsSync(path.join(dir, '.git')) && fs.existsSync(path.join(dir, 'zermo', 'sync-official.ps1'))) {
      return dir
    }
  }

  return null
}

// The payload ships a portable Git; fall back to one on PATH for dev runs.
function gitBinary(resourcesDir: string): string {
  const tools = path.join(resourcesDir, 'agent-payload', 'tools')

  try {
    for (const entry of fs.readdirSync(tools)) {
      if (entry.startsWith('git-')) {
        const exe = path.join(tools, entry, 'cmd', 'git.exe')

        if (fs.existsSync(exe)) {
          return exe
        }
      }
    }
  } catch {
    // no bundled tools dir
  }

  return 'git'
}

function runGit(git: string, cwd: string, args: string[], timeout = 30_000): Promise<string> {
  return new Promise((resolve, reject) => {
    execFile(git, ['-C', cwd, ...args], { timeout, windowsHide: true, maxBuffer: 4 * 1024 * 1024 }, (error, stdout, stderr) => {
      if (error) {
        reject(new Error((stderr || error.message).trim().split('\n').slice(-3).join('\n')))
      } else {
        resolve(stdout.trim())
      }
    })
  })
}

function compareVersions(a: number[], b: number[]): number {
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    const diff = (a[i] ?? 0) - (b[i] ?? 0)

    if (diff !== 0) {
      return diff
    }
  }

  return 0
}

/** The newest stable official release (`v0.23.6`), read from the official repo's tags. Official
 *  main's pyproject always says 0.0.0 — the version only exists on release tags — and canary
 *  builds (`+canary.…`) are skipped. */
async function latestOfficialRelease(git: string, cwd: string): Promise<null | string> {
  try {
    const out = await runGit(git, cwd, ['ls-remote', '--tags', '--refs', OFFICIAL_URL, 'v*'], 60_000)
    let best: null | { text: string; parts: number[] } = null

    for (const line of out.split('\n')) {
      const tag = line.split('refs/tags/')[1]?.trim()
      const match = tag && /^v(\d+)\.(\d+)\.(\d+)$/.exec(tag)

      if (match) {
        const parts = match.slice(1).map(Number)

        if (!best || compareVersions(parts, best.parts) > 0) {
          best = { text: tag.slice(1), parts }
        }
      }
    }

    return best?.text ?? null
  } catch {
    return null
  }
}

export function registerZermoOfficialSync({ releaseDir, resourcesDir, log }: Options) {
  let inflight: null | Promise<OfficialSyncStatus> = null

  async function check(): Promise<OfficialSyncStatus> {
    const app = sourceDir(releaseDir)

    if (!app) {
      return { ok: true, available: false }
    }

    const git = gitBinary(resourcesDir)

    try {
      await runGit(git, app, ['fetch', '--no-tags', OFFICIAL_URL, `+main:${CHECK_REF}`], 240_000)
      const [behind, officialSha, currentSha] = await Promise.all([
        runGit(git, app, ['rev-list', '--count', `${MAIN_BRANCH}..${CHECK_REF}`]),
        runGit(git, app, ['rev-parse', CHECK_REF]),
        runGit(git, app, ['rev-parse', MAIN_BRANCH])
      ])

      const [officialVersion, localVersion] = await Promise.all([
        latestOfficialRelease(git, app),
        runGit(git, app, ['show', `${MAIN_BRANCH}:pyproject.toml`])
          .then(text => /^version\s*=\s*"([^"]+)"/m.exec(text)?.[1] ?? null)
          .catch(() => null)
      ])

      return {
        ok: true,
        available: true,
        behind: Number.parseInt(behind, 10) || 0,
        officialSha,
        currentSha,
        officialVersion,
        localVersion,
        checkedAt: Date.now()
      }
    } catch (error) {
      log?.(`[zermo-official] check failed: ${String(error)}`)

      return { ok: false, available: true, error: error instanceof Error ? error.message : String(error) }
    }
  }

  ipcMain.handle('zermo:official:check', async () => {
    inflight ??= check().finally(() => {
      inflight = null
    })

    return inflight
  })

  ipcMain.handle('zermo:official:update', async () => {
    const app = sourceDir(releaseDir)

    if (!app) {
      return { ok: false, error: '这个安装旁边没有源码目录（app），没法合并官方更新。' }
    }

    try {
      const script = path.join(app, 'zermo', 'sync-official.ps1')
      // detached on Windows gives the child its own console window, so the owner can watch the
      // merge and build, and it keeps running after the installer closes Zermo.
      const child = spawn(
        'powershell.exe',
        ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', script, '-Build', '-Relaunch'],
        { cwd: app, detached: true, stdio: 'ignore', windowsHide: false }
      )

      child.unref()
      log?.(`[zermo-official] started ${script}`)

      return { ok: true }
    } catch (error) {
      return { ok: false, error: error instanceof Error ? error.message : String(error) }
    }
  })
}
