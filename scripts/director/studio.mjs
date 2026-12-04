// Zermo director's console: install the CozyClay studio on first use and keep it running.
//
// CozyClay (https://github.com/HaD0Yun/CozyClay, AGPL-3.0) is a separate program. This file
// only installs the published npm package into the director home and starts it as its own
// process; no CozyClay code is copied into or linked with Zermo.
//
//   node studio.mjs ensure     install if needed, start the studio, print {"url": ...}
//   node studio.mjs stop       stop the studio this home started

import { spawn, spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, openSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

export const COZYCLAY_VERSION = '3.3.5'
export const STUDIO_PORT = Number(process.env.ZERMO_DIRECTOR_PORT || 5180)
export const STUDIO_URL = `http://127.0.0.1:${STUDIO_PORT}/app/`

export function directorHome() {
  const home = process.env.ZERMO_DIRECTOR_HOME
  if (!home) throw new Error('ZERMO_DIRECTOR_HOME is not set')
  mkdirSync(home, { recursive: true })
  return resolve(home)
}

export function packageDir(home = directorHome()) {
  return join(home, 'node_modules', 'cozyclay')
}

export function projectsDir(home = directorHome()) {
  const dir = join(home, 'projects')
  mkdirSync(dir, { recursive: true })
  return dir
}

export function cozyclayBin(home = directorHome()) {
  return join(packageDir(home), 'bin', 'cozyclay.mjs')
}

/** Environment every CozyClay process gets: telemetry off, config kept inside the director
 *  home (the live hub publishes its token there, so all callers must agree on it), and the
 *  node that runs us first on PATH so CozyClay's own `npm ci` finds a working npm. */
export function cozyclayEnv(home = directorHome()) {
  const nodeDir = dirname(process.execPath)
  const path = [nodeDir, ...npmDirs(nodeDir), process.env.PATH || process.env.Path || ''].join(
    process.platform === 'win32' ? ';' : ':'
  )
  return {
    ...process.env,
    PATH: path,
    Path: path,
    XDG_CONFIG_HOME: join(home, 'config'),
    // save_project / open_project only touch files under this folder.
    COZYCLAY_PROJECT_ROOT: projectsDir(home),
    COZYCLAY_TELEMETRY: '0',
    DO_NOT_TRACK: '1'
  }
}

function npmDirs(nodeDir) {
  // The sealed payload ships npm next to node (tools/npm-*); a normal Node install has it built in.
  const tools = dirname(nodeDir)
  try {
    return readdirSync(tools)
      .filter(name => name.startsWith('npm-'))
      .map(name => join(tools, name))
  } catch {
    return []
  }
}

function npmCli(nodeDir) {
  for (const dir of [nodeDir, ...npmDirs(nodeDir)]) {
    const cli = join(dir, 'node_modules', 'npm', 'bin', 'npm-cli.js')
    if (existsSync(cli)) return cli
  }
  return null
}

export function installedVersion(home = directorHome()) {
  try {
    return JSON.parse(readFileSync(join(packageDir(home), 'package.json'), 'utf8')).version
  } catch {
    return null
  }
}

export function ensureInstalled(home = directorHome()) {
  if (installedVersion(home) === COZYCLAY_VERSION && existsSync(cozyclayBin(home))) return
  const cli = npmCli(dirname(process.execPath))
  if (!cli) throw new Error('npm was not found next to node; cannot install CozyClay')
  if (!existsSync(join(home, 'package.json'))) {
    writeFileSync(join(home, 'package.json'), JSON.stringify({ name: 'zermo-director', private: true }, null, 2))
  }
  const result = spawnSync(
    process.execPath,
    [cli, 'install', `cozyclay@${COZYCLAY_VERSION}`, '--no-audit', '--no-fund', '--ignore-scripts', '--prefix', home],
    { cwd: home, env: cozyclayEnv(home), stdio: ['ignore', 'pipe', 'pipe'], encoding: 'utf8', timeout: 15 * 60_000 }
  )
  if (result.status !== 0 || installedVersion(home) !== COZYCLAY_VERSION) {
    throw new Error(`installing CozyClay failed: ${(result.stderr || result.stdout || String(result.error || '')).slice(-600)}`)
  }
}

export async function studioUp() {
  try {
    const res = await fetch(STUDIO_URL, { signal: AbortSignal.timeout(1500) })
    return res.ok
  } catch {
    return false
  }
}

const sleep = ms => new Promise(r => setTimeout(r, ms))

export function isInstalled(home = directorHome()) {
  return installedVersion(home) === COZYCLAY_VERSION && existsSync(cozyclayBin(home))
}

/** Installing is the person's choice (the 导演台 page's one-click install), never a side effect. */
export class NotInstalledError extends Error {
  constructor() {
    super('导演台还没安装：请主人在 Zermo 左侧“导演台”页面点“一键安装”。')
    this.code = 'NOT_INSTALLED'
  }
}

export async function ensureStudio(home = directorHome()) {
  if (await studioUp()) return STUDIO_URL
  if (!isInstalled(home)) throw new NotInstalledError()
  const log = openSync(join(home, 'studio.log'), 'a')
  const child = spawn(
    process.execPath,
    [cozyclayBin(home), '--no-open', '--no-star', '--no-update-check', '--port', String(STUDIO_PORT)],
    { cwd: home, env: cozyclayEnv(home), detached: true, stdio: ['ignore', log, log], windowsHide: true }
  )
  writeFileSync(join(home, 'studio.pid'), String(child.pid))
  child.unref()
  // The first start also installs CozyClay's own runtime (one-time npm ci), so allow minutes.
  for (let i = 0; i < 600; i++) {
    if (await studioUp()) return STUDIO_URL
    if (child.exitCode !== null) break
    await sleep(500)
  }
  throw new Error(`the CozyClay studio did not start; see ${join(home, 'studio.log')}`)
}

export function stopStudio(home = directorHome()) {
  const file = join(home, 'studio.pid')
  if (!existsSync(file)) return
  const pid = Number(readFileSync(file, 'utf8'))
  rmSync(file, { force: true })
  if (!pid) return
  try {
    if (process.platform === 'win32') spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], { stdio: 'ignore' })
    else process.kill(-pid)
  } catch {}
}

const isMain = process.argv[1] && pathToFileURL(resolve(process.argv[1])).href === import.meta.url
if (isMain) {
  const verb = process.argv[2] || 'ensure'
  try {
    if (verb === 'ensure') console.log(JSON.stringify({ url: await ensureStudio() }))
    else if (verb === 'status') console.log(JSON.stringify({ installed: isInstalled(), version: installedVersion(), running: await studioUp() }))
    else if (verb === 'install') {
      ensureInstalled()
      console.log(JSON.stringify({ installed: isInstalled(), version: installedVersion() }))
    }
    else if (verb === 'stop') stopStudio()
    else throw new Error(`unknown verb: ${verb}`)
  } catch (error) {
    console.error(String(error?.message || error))
    process.exit(1)
  }
}

export const here = dirname(fileURLToPath(import.meta.url))
