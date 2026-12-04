// Zermo director's console — MCP bridge every agent gets (Hermes, Zero, user bots, subagents).
//
// One CozyClay studio runs per computer; its page (the "editor") lives in Zermo's director
// window. CozyClay's own MCP server binds the live hub per session and refuses to share it,
// so several agents could not stage the same set. This bridge instead forwards each tool call
// to the running studio through CozyClay's terminal controller (`cclay live tool ...`), which
// any number of callers may use at once. CozyClay stays a separate program (AGPL-3.0); this
// file only starts it and talks to it over its documented command line.

import { spawn } from 'node:child_process'
import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { createInterface } from 'node:readline'

import {
  COZYCLAY_VERSION,
  cozyclayBin,
  cozyclayEnv,
  directorHome,
  ensureInstalled,
  ensureStudio,
  isInstalled,
  projectsDir,
  STUDIO_URL,
  studioUp
} from './studio.mjs'

const HOME = directorHome()
const log = (...a) => process.stderr.write(`[director] ${a.join(' ')}\n`)
const sleep = ms => new Promise(r => setTimeout(r, ms))

const INSTRUCTIONS = [
  '导演台：一个本机的 3D 预演棚（CozyClay）。单位是米，x 向右，z 朝默认机位，y 是离地高度，旋转是水平偏航角度。',
  '用它先把戏排出来再动笔：按剧本搭场景（白模、建筑、道具），放人物和站位，定机位、景别、焦段和运镜，',
  '然后用 capture_frame 看画面、核对遮挡和可见性，用 describe_shot / describe_camera_move 读回镜头，',
  '确认没有穿帮（轴线、站位、视线、道具连续）以后，再按主人给的模板去写提示词。',
  '先 describe_scene 看现状；场景是所有智能体共用的一个棚，动手前看清别人摆了什么，改完用 save_project 存成项目文件。',
  'director_open 会把导演台窗口打开给主人看。'
].join('')

const OWN_TOOLS = [
  {
    name: 'director_open',
    description: '打开导演台窗口给主人看（同一个 3D 棚，智能体摆的东西都在里面）。',
    inputSchema: { type: 'object', properties: {}, additionalProperties: false }
  },
  {
    name: 'director_status',
    description: '导演台装了没有、是否在运行、连着几个编辑器页面、当前项目和场景。没装时排戏工具不出现，装不装由主人决定。',
    inputSchema: { type: 'object', properties: {}, additionalProperties: false }
  }
]

// Tools that only make sense for CozyClay's own MCP session; the bridge covers them.
const HIDDEN = new Set(['live_status'])

// ── CozyClay command line ────────────────────────────────────────────────────

function runCozyclay(args, { input, timeoutMs = 180_000 } = {}) {
  return new Promise(resolvePromise => {
    const child = spawn(process.execPath, [cozyclayBin(HOME), ...args], {
      cwd: HOME,
      env: cozyclayEnv(HOME),
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true
    })
    let out = ''
    let err = ''
    const timer = setTimeout(() => child.kill(), timeoutMs)
    child.stdout.on('data', d => (out += d))
    child.stderr.on('data', d => (err += d))
    child.on('close', code => {
      clearTimeout(timer)
      resolvePromise({ code, out, err })
    })
    child.stdin.end(input ?? '')
  })
}

function lastJson(text) {
  const lines = String(text).trim().split(/\r?\n/).reverse()
  for (const line of lines) {
    try {
      return JSON.parse(line)
    } catch {}
  }
  try {
    return JSON.parse(text)
  } catch {
    return null
  }
}

async function liveStatus() {
  const { code, out } = await runCozyclay(['live', 'status'], { timeoutMs: 20_000 })
  return code === 0 ? lastJson(out) : null
}

// ── Keeping one editor page connected ────────────────────────────────────────

function requestWindow(show) {
  // Zermo's main process watches this file and opens (or shows) the director window.
  writeFileSync(join(HOME, 'open-request.json'), JSON.stringify({ at: Date.now(), show }))
}

function findChrome() {
  const fromEnv = process.env.ZERMO_DIRECTOR_CHROME
  if (fromEnv && existsSync(fromEnv)) return fromEnv
  const candidates = [
    'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
    'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
    'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
  ]
  return candidates.find(existsSync) || null
}

function startHeadlessEditor() {
  // Only when Zermo's window never answered (e.g. the backend runs without the desktop app).
  const chrome = findChrome()
  if (!chrome) return false
  const child = spawn(
    chrome,
    ['--headless=new', `--user-data-dir=${join(HOME, 'headless-profile')}`, '--no-first-run', STUDIO_URL],
    { detached: true, stdio: 'ignore', windowsHide: true }
  )
  writeFileSync(join(HOME, 'headless.pid'), String(child.pid))
  child.unref()
  return true
}

async function waitForEditor(ms) {
  const deadline = Date.now() + ms
  while (Date.now() < deadline) {
    const status = await liveStatus()
    if (status?.editors?.length) return status
    await sleep(1500)
  }
  return null
}

async function ensureEditor() {
  await ensureStudio(HOME)
  const status = await liveStatus()
  if (status?.editors?.length) return status
  requestWindow(false)
  const viaWindow = await waitForEditor(25_000)
  if (viaWindow) return viaWindow
  if (startHeadlessEditor()) {
    const viaHeadless = await waitForEditor(45_000)
    if (viaHeadless) return viaHeadless
  }
  throw new Error('导演台的 3D 页面没有连上。请主人在 Zermo 左侧点“导演台”打开它，再重试。')
}

/** With more than one studio page open (a stray tab, a fallback that outlived the window),
 *  every agent sticks to the same one: the page connected first, which is Zermo's window. */
function pickWorkspace(status) {
  const editors = status?.editors ?? []
  if (editors.length < 2) return []
  const chosen = [...editors].sort((a, b) => (a.connectedAt ?? 0) - (b.connectedAt ?? 0))[0]
  return ['--workspace', chosen.handle]
}

// ── Tool schemas (read once from CozyClay's own registry) ────────────────────

async function cozyclayTools() {
  const cache = join(HOME, `tools-${COZYCLAY_VERSION}-z1.json`)
  if (existsSync(cache)) {
    try {
      return JSON.parse(readFileSync(cache, 'utf8'))
    } catch {}
  }
  ensureInstalled(HOME)
  // A throwaway CozyClay MCP session on an unused live port: it never touches the real hub.
  const child = spawn(process.execPath, [cozyclayBin(HOME), 'mcp'], {
    cwd: HOME,
    env: { ...cozyclayEnv(HOME), COZYCLAY_LIVE_PORT: '5199' },
    stdio: ['pipe', 'pipe', 'pipe'],
    windowsHide: true
  })
  const tools = await new Promise(resolvePromise => {
    let buf = ''
    const timer = setTimeout(() => resolvePromise(null), 10 * 60_000)
    child.stdout.on('data', d => {
      buf += d
      let i
      while ((i = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, i)
        buf = buf.slice(i + 1)
        let msg
        try {
          msg = JSON.parse(line)
        } catch {
          continue
        }
        if (msg.id === 1) {
          child.stdin.write(JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized' }) + '\n')
          child.stdin.write(JSON.stringify({ jsonrpc: '2.0', id: 2, method: 'tools/list' }) + '\n')
        } else if (msg.id === 2) {
          clearTimeout(timer)
          resolvePromise(msg.result?.tools ?? null)
        }
      }
    })
    child.stderr.on('data', () => {})
    child.stdin.write(
      JSON.stringify({
        jsonrpc: '2.0',
        id: 1,
        method: 'initialize',
        params: { protocolVersion: '2025-11-25', capabilities: {}, clientInfo: { name: 'zermo-director', version: '1' } }
      }) + '\n'
    )
  })
  child.kill()
  if (!tools) throw new Error('could not read the CozyClay tool list')
  // MCP server instructions do not reach every client's prompt, but tool descriptions do: the
  // how-to rides on describe_scene, the tool CozyClay asks agents to call first.
  const kept = tools
    .filter(t => !HIDDEN.has(t.name))
    .map(t => (t.name === 'describe_scene' ? { ...t, description: `${INSTRUCTIONS}

${t.description ?? ''}` } : t))
  writeFileSync(cache, JSON.stringify(kept))
  return kept
}

// ── Calls ────────────────────────────────────────────────────────────────────

const text = (t, isError = false) => ({ content: [{ type: 'text', text: t }], ...(isError ? { isError: true } : {}) })

async function callTool(name, args) {
  if (name === 'director_open') {
    if (!isInstalled(HOME)) {
      return text('导演台还没安装。安装由主人决定：请主人在 Zermo 左侧点“导演台”，页面上有“一键安装”。不要自己去装。', true)
    }
    await ensureStudio(HOME)
    requestWindow(true)
    return text(`导演台已打开：${STUDIO_URL}`)
  }
  if (name === 'director_status') {
    if (!isInstalled(HOME)) {
      return text('导演台还没安装。主人想用的话，在 Zermo 左侧“导演台”页面点“一键安装”（约 600 MB）；装好后排戏工具会自动出现。')
    }
    const up = await studioUp()
    if (!up) return text('导演台已安装，没有在运行；调用任何排戏工具时会自动启动。')
    const status = await liveStatus()
    const editors = status?.editors ?? []
    return text(
      editors.length
        ? editors.map(e => `编辑器 ${e.handle.slice(0, 8)}：项目「${e.project}」场景「${e.scene}」演员 ${e.cast} 个`).join('\n')
        : '导演台在运行，但 3D 页面还没连上（调用工具时会自动打开）。'
    )
  }
  const workspace = pickWorkspace(await ensureEditor())
  if (name === 'save_project') return saveProject(args ?? {}, workspace)
  const { code, out, err } = await runCozyclay(['live', 'tool', name, ...workspace, '--args', '-'], {
    input: JSON.stringify(args ?? {})
  })
  const result = lastJson(out)
  if (result && Array.isArray(result.content)) return result
  if (result && result.ok === false) {
    const e = result.error ?? {}
    return text(`${e.code ?? 'ERROR'}: ${e.message ?? ''}${e.recovery?.hint ? `\n${e.recovery.hint}` : ''}`, true)
  }
  if (code === 0 && result) return text(JSON.stringify(result))
  return text(`导演台调用失败（退出码 ${code}）：${(err || out).trim().slice(-800)}`, true)
}

// CozyClay's studio serves registry tools without a project root, so its save_project always
// refuses; the terminal controller's `live save` writes the same file, into director/projects.
async function saveProject(args, workspace = []) {
  const base = String(args.path || args.name || 'project')
    .split(/[\/]/)
    .pop()
    .replace(/\.cclayproject$/i, '')
    .replace(/[<>:"|?* -]/g, '_')
    .trim() || 'project'
  const file = join(projectsDir(HOME), `${base}.cclayproject`)
  const flags = args.overwrite ? ['--force'] : []
  const { code, out, err } = await runCozyclay(['live', 'save', ...workspace, '--out', file, ...flags])
  const result = lastJson(out)
  if (code === 0) return text(`已存成项目：${file}`)
  const message = result?.error?.message || (err || out).trim().slice(-400)
  return text(`存项目失败：${message}${existsSync(file) && !args.overwrite ? '（同名文件已存在，要覆盖就传 overwrite: true）' : ''}`, true)
}

// ── MCP over stdio ───────────────────────────────────────────────────────────

const send = msg => process.stdout.write(JSON.stringify(msg) + '\n')
let schemas = null
let schemasReady = null
let installWatch = null

/** Until the person installs the studio only director_open / director_status exist; once the
 *  install lands, tell the client the list changed so every agent picks the tools up live. */
function watchForInstall() {
  if (installWatch) return
  installWatch = setInterval(() => {
    if (!isInstalled(HOME)) return
    clearInterval(installWatch)
    send({ jsonrpc: '2.0', method: 'notifications/tools/list_changed' })
  }, 10_000)
  installWatch.unref?.()
}

async function handle(msg) {
  const { id, method, params } = msg
  if (id === undefined) return // notifications
  try {
    if (method === 'initialize') {
      return send({
        jsonrpc: '2.0',
        id,
        result: {
          protocolVersion: params?.protocolVersion || '2025-06-18',
          capabilities: { tools: { listChanged: true } },
          serverInfo: { name: 'zermo-director', version: COZYCLAY_VERSION },
          instructions: INSTRUCTIONS
        }
      })
    }
    if (method === 'ping') return send({ jsonrpc: '2.0', id, result: {} })
    if (method === 'tools/list') {
      // The first run installs CozyClay (minutes). Answer at once with what is ready and tell the
      // client the list changed when the studio's tools are in, so agent startup never waits.
      if (!schemas && !isInstalled(HOME)) {
        watchForInstall()
        return send({ jsonrpc: '2.0', id, result: { tools: OWN_TOOLS } })
      }
      if (!schemas) {
        schemasReady ??= cozyclayTools().then(
          tools => {
            schemas = tools
            send({ jsonrpc: '2.0', method: 'notifications/tools/list_changed' })
          },
          error => {
            schemasReady = null
            log('tool list unavailable:', String(error?.message || error))
          }
        )
        await Promise.race([schemasReady, sleep(8000)])
      }
      return send({ jsonrpc: '2.0', id, result: { tools: [...OWN_TOOLS, ...(schemas ?? [])] } })
    }
    if (method === 'tools/call') {
      return send({ jsonrpc: '2.0', id, result: await callTool(params?.name, params?.arguments) })
    }
    send({ jsonrpc: '2.0', id, error: { code: -32601, message: `method not found: ${method}` } })
  } catch (error) {
    log(String(error?.stack || error))
    if (method === 'tools/call') return send({ jsonrpc: '2.0', id, result: text(String(error?.message || error), true) })
    send({ jsonrpc: '2.0', id, error: { code: -32000, message: String(error?.message || error) } })
  }
}

createInterface({ input: process.stdin }).on('line', line => {
  let msg
  try {
    msg = JSON.parse(line)
  } catch {
    return
  }
  void handle(msg)
})
