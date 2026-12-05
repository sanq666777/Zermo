'use strict'

const fs = require('fs')
const path = require('path')

// 数据目录只认插件显式传进来的 HERMES_DIST_DATA：插件可能被拷到任意位置运行，
// 按 __dirname 往上数或按当前工作目录拼都会把账号、cookie 和发布任务写进源码树。
const DATA_ENV = (process.env.HERMES_DIST_DATA || '').trim()
if (!DATA_ENV) {
  throw new Error('zero-distribute: HERMES_DIST_DATA 未设置；分发数据目录由插件显式传入，禁止按插件位置或当前工作目录回推。')
}
const DIST = path.resolve(DATA_ENV)
const HOME_ENV = (process.env.HERMES_HOME || '').trim()
const HOME = HOME_ENV ? path.resolve(HOME_ENV) : path.dirname(DIST)

function ensureDir(dir) {
  fs.mkdirSync(dir, { recursive: true })
}

function paths() {
  return {
    home: HOME,
    dist: DIST,
    accounts: path.join(DIST, 'accounts.json'),
    profiles: path.join(DIST, 'profiles'),
    storage: path.join(DIST, 'storage'),
    jobs: path.join(DIST, 'jobs'),
    tmp: path.join(DIST, 'tmp')
  }
}

function init() {
  const p = paths()
  for (const d of [p.dist, p.profiles, p.storage, p.jobs, p.tmp]) ensureDir(d)
}

function readJson(file, fallback) {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'))
  } catch {
    return fallback
  }
}

function writeJson(file, value) {
  ensureDir(path.dirname(file))
  const tmp = file + '.tmp'
  fs.writeFileSync(tmp, JSON.stringify(value, null, 2), 'utf8')
  fs.renameSync(tmp, file)
}

function readAccounts() {
  const data = readJson(paths().accounts, { accounts: [] })
  return Array.isArray(data.accounts) ? data.accounts : []
}

function writeAccounts(accounts) {
  writeJson(paths().accounts, { accounts })
}

function newId() {
  return 'acc_' + Date.now().toString(36) + Math.random().toString(36).slice(2, 5)
}

function profileDir(id) {
  return path.join(paths().profiles, id)
}

function storageFile(id) {
  return path.join(paths().storage, id + '.json')
}

function addAccount({ platform, name }) {
  const accounts = readAccounts()
  const same = accounts.filter((a) => a.platform === platform)
  const acc = {
    id: newId(),
    platform,
    name: String(name || '').trim() || '待登录',
    nickname: '',
    avatar: '',
    createdAt: new Date().toISOString()
  }
  accounts.push(acc)
  writeAccounts(accounts)
  return acc
}

function removeAccount(id) {
  const accounts = readAccounts()
  const next = accounts.filter((a) => a.id !== id)
  if (next.length === accounts.length) return false
  writeAccounts(next)
  try {
    fs.rmSync(profileDir(id), { recursive: true, force: true })
  } catch {}
  try {
    fs.rmSync(storageFile(id), { force: true })
  } catch {}
  return true
}

function updateAccount(id, patch) {
  const accounts = readAccounts()
  const acc = accounts.find((a) => a.id === id)
  if (!acc) return null
  Object.assign(acc, patch)
  writeAccounts(accounts)
  return acc
}

function publicAccount(acc) {
  return {
    id: acc.id,
    platform: acc.platform,
    name: acc.nickname || acc.name,
    nickname: acc.nickname || '',
    avatar: acc.avatar || '',
    createdAt: acc.createdAt || ''
  }
}

function jobFile(id) {
  return path.join(paths().jobs, id + '.json')
}

function readJob(id) {
  return readJson(jobFile(id), null)
}

function writeJob(job) {
  writeJson(jobFile(job.id), job)
}

function listJobs(limit = 20) {
  const dir = paths().jobs
  let files = []
  try {
    files = fs
      .readdirSync(dir)
      .filter((f) => f.endsWith('.json'))
      .map((f) => ({ f, m: fs.statSync(path.join(dir, f)).mtimeMs }))
      .sort((a, b) => b.m - a.m)
      .slice(0, limit)
      .map((x) => path.join(dir, x.f))
  } catch {}
  return files.map((f) => readJson(f, null)).filter(Boolean)
}

module.exports = {
  HOME,
  DIST,
  paths,
  init,
  readJson,
  writeJson,
  readAccounts,
  writeAccounts,
  addAccount,
  removeAccount,
  updateAccount,
  publicAccount,
  profileDir,
  storageFile,
  readJob,
  writeJob,
  listJobs,
  newId
}
