'use strict'

const fs = require('fs')
const path = require('path')
const { execFile } = require('child_process')

const store = require('./store')
const browser = require('./browser')
const platforms = require('./platforms')

const douyinDirect = require('../vendor/douyin-direct.cjs')
const xhsDirect = require('../vendor/xhs-direct.cjs')
const channelsDirect = require('../vendor/channels-direct.cjs')

const CONFIRM_TEXT = '确认发布'

function log(...args) {
  const line = new Date().toISOString() + ' ' + args.map((x) => (typeof x === 'string' ? x : JSON.stringify(x))).join(' ')
  try {
    fs.appendFileSync(path.join(store.paths().dist, 'service.log'), line + '\n')
  } catch {}
}

function ffmpegExe() {
  return browser.toolBinary('ffmpeg')
}

function ffprobeExe() {
  return browser.toolBinary('ffprobe')
}

function probeMedia(filePath) {
  return new Promise((resolve) => {
    const abs = path.resolve(String(filePath || ''))
    if (!filePath || !fs.existsSync(abs)) return resolve({ ok: false, error: '视频文件不存在：' + (filePath || '(空)') })
    const stat = fs.statSync(abs)
    const base = { ok: true, path: abs, name: path.basename(abs), sizeMB: Number((stat.size / (1024 * 1024)).toFixed(2)) }
    execFile(
      ffprobeExe(),
      ['-v', 'quiet', '-print_format', 'json', '-show_format', '-show_streams', abs],
      { timeout: 20000, windowsHide: true },
      (err, stdout) => {
        if (err) return resolve(base)
        try {
          const info = JSON.parse(stdout || '{}')
          const v = (info.streams || []).find((s) => s.codec_type === 'video') || {}
          const width = Number(v.width || 0) || 0
          const height = Number(v.height || 0) || 0
          const durationSec = Number((info.format && info.format.duration) || v.duration || 0) || 0
          resolve({
            ...base,
            width,
            height,
            durationSec: Number(durationSec.toFixed(1)),
            orientation: width && height ? (height > width ? 'portrait' : width > height ? 'landscape' : 'square') : ''
          })
        } catch {
          resolve(base)
        }
      }
    )
  })
}

function trimTitle(raw, maxLen) {
  const s = String(raw || '').replace(/\s+/g, ' ').trim()
  const chars = Array.from(s)
  return chars.length <= maxLen ? s : chars.slice(0, maxLen - 1).join('') + '…'
}

function splitTags(raw, limit) {
  const arr = Array.isArray(raw) ? raw : String(raw || '').split(/[,，\s]+/)
  return arr
    .map((t) => String(t).replace(/^#/, '').trim())
    .filter(Boolean)
    .slice(0, limit)
}

function targetTitle(platform, raw, perPlatform) {
  const s = platforms.spec(platform)
  const ov = (perPlatform && perPlatform[platform]) || {}
  return trimTitle(ov.title || raw, s.titleMax)
}

function targetDesc(platform, title, raw, perPlatform) {
  const ov = (perPlatform && perPlatform[platform]) || {}
  return String(ov.description || raw || title).trim().slice(0, 1000)
}

function selectAccounts(opts) {
  const all = store.readAccounts()
  let chosen = []
  if (Array.isArray(opts.accountIds) && opts.accountIds.length) {
    chosen = opts.accountIds.map((id) => all.find((a) => a.id === id)).filter(Boolean)
  } else if (Array.isArray(opts.platforms) && opts.platforms.length) {
    chosen = all.filter((a) => opts.platforms.includes(a.platform))
  } else {
    chosen = all.slice()
  }
  return chosen
}

function directSupported(target) {
  if (target.mode !== 'publish') return '直连接口只能发布，草稿要走网页通道（还没接）'
  if (target.platform === 'wechat_channels' && (target.visibility === 'private' || target.visibility === 'friends')) {
    return '视频号直连只支持公开；仅自己可见/朋友可见暂时走不了'
  }
  return ''
}

async function runDouyin(account, target, media) {
  const ctx = await platforms.douyinContext(account)
  if (!ctx.ok) return { ok: false, needLogin: ctx.needLogin, stage: 'login', error: ctx.error }
  return douyinDirect.publishDirect({
    cookie: ctx.cookie,
    videoPath: target.videoPath,
    title: target.title,
    text: target.description,
    visibility: target.visibility,
    allowDownload: target.allowDownload !== false,
    media
  })
}

async function runXhs(account, target, media, opts = {}) {
  const ctx = await platforms.xhsContext(account, { headed: !!opts.headed })
  if (!ctx.ok) return { ok: false, needLogin: ctx.needLogin, stage: 'login', error: ctx.error }
  return xhsDirect.publishDirect({
    cookie: ctx.cookie,
    videoPath: target.videoPath,
    coverPath: target.coverPath || '',
    title: target.title,
    text: target.description,
    tags: target.tags,
    visibility: target.visibility,
    width: media.width,
    height: media.height,
    durationSec: media.durationSec,
    original: target.original === true,
    sign: ctx.sign,
    postNote: ctx.postNote,
    ffmpegExe: ffmpegExe(),
    uploadOnly: false
  })
}

async function runWechat(account, target, media) {
  const ctx = await platforms.wechatContext(account)
  if (!ctx.ok) return { ok: false, needLogin: ctx.needLogin, stage: 'login', error: ctx.error }
  return channelsDirect.publishDirect({
    cookie: ctx.cookie,
    apiPost: ctx.apiPost,
    videoPath: target.videoPath,
    coverPath: target.coverPath || '',
    text: target.description,
    original: target.original === true,
    width: media.width,
    height: media.height,
    durationSec: media.durationSec,
    ffmpegExe: ffmpegExe(),
    uploadOnly: false
  })
}

async function runTarget(account, target, media) {
  if (account.platform === 'douyin') return runDouyin(account, target, media)
  if (account.platform === 'xiaohongshu') return runXhs(account, target, media)
  if (account.platform === 'wechat_channels') return runWechat(account, target, media)
  return { ok: false, stage: 'platform', error: '不支持的平台：' + account.platform }
}

function jobId() {
  return 'job_' + Date.now().toString(36) + Math.random().toString(36).slice(2, 5)
}

function patchTarget(job, key, patch) {
  const t = job.targets.find((x) => x.key === key)
  if (t) Object.assign(t, patch)
  job.updatedAt = new Date().toISOString()
  store.writeJob(job)
}

async function createJob(opts) {
  const forcedDry = opts.dryRun !== false || opts.confirmPublish !== true || String(opts.confirmText || '').trim() !== CONFIRM_TEXT
  const dryRun = forcedDry
  const media = await probeMedia(opts.videoPath)
  if (!media.ok) return { ok: false, error: media.error }

  const accounts = selectAccounts(opts)
  if (!accounts.length) return { ok: false, error: '没有选中任何账号' }

  const tags = splitTags(opts.tags, 10)
  const perPlatform = opts.perPlatform && typeof opts.perPlatform === 'object' ? opts.perPlatform : {}
  const mode = opts.mode === 'draft' ? 'draft' : 'publish'
  const visibility = ['friends', 'private'].includes(opts.visibility) ? opts.visibility : 'public'
  const title = String(opts.title || '').trim() || path.basename(String(opts.videoPath || ''), path.extname(String(opts.videoPath || '')))
  const description = String(opts.description || '').trim() || title

  const job = {
    id: jobId(),
    state: 'queued',
    dryRun,
    forcedDryRun: forcedDry && opts.dryRun === false,
    createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
    videoPath: media.path,
    media,
    title,
    targets: []
  }
  job.targets = accounts.map((acc, i) => {
    const platform = acc.platform
    const t = {
      key: acc.id + '|' + platform + '|' + i,
      accountId: acc.id,
      accountName: acc.name,
      platform,
      platformLabel: platforms.spec(platform).label,
      title: targetTitle(platform, title, perPlatform),
      description: targetDesc(platform, title, description, perPlatform),
      tags: splitTags((perPlatform[platform] || {}).tags || tags, platform === 'xiaohongshu' ? 10 : 5),
      mode,
      visibility,
      allowDownload: opts.allowDownload !== false,
      coverPath: String(opts.coverPath || ''),
      videoPath: media.path,
      original:
        opts.original === true && (platform === 'wechat_channels' || platform === 'xiaohongshu'),
      originalRequested: opts.original === true,
      status: 'queued',
      step: '',
      dryRun,
      postUrl: '',
      warnings: []
    }
    const unsupported = directSupported(t)
    if (unsupported) {
      t.warnings.push(unsupported)
      t.status = 'unsupported'
      t.step = unsupported
    }
    return t
  })
  store.writeJob(job)
  for (const t of job.targets) {
    if (t.status === 'unsupported') continue
    const acc = accounts.find((a) => a.id === t.accountId)
    const st = await platforms.deepStatus(acc)
    if (dryRun) {
      t.dryRun = true
      t.status = st.loggedIn ? 'dry_run' : 'need_login'
      t.step = st.loggedIn
        ? '演练通过：在真浏览器里确认登录态有效，文案和视频已校验（没有上传）'
        : '演练发现登录态失效：' + (st.error || '需要重新扫码')
      continue
    }
    if (!st.loggedIn) {
      t.status = 'need_login'
      t.step = '发布前核对登录态失败：' + (st.error || '需要重新扫码')
      t.failedBeforeStart = true
    }
  }
  const nothingToRun = dryRun || job.targets.every((t) => t.failedBeforeStart || t.status === 'unsupported')
  if (nothingToRun) {
    job.state = 'finished'
    job.finishedAt = new Date().toISOString()
    store.writeJob(job)
    return { ok: true, job }
  }
  // Not finished yet: the page follows a job until it says finished, so marking it finished here
  // froze every row at "等待" while the upload was still running.
  job.state = 'queued'
  store.writeJob(job)
  setImmediate(() =>
    processJob(job).catch((e) => {
      job.state = 'finished'
      job.finishedAt = new Date().toISOString()
      for (const t of job.targets) {
        if (t.status === 'queued' || t.status === 'running') Object.assign(t, { status: 'failed', step: '发布中断：' + String((e && e.message) || e) })
      }
      store.writeJob(job)
    })
  )
  return { ok: true, job }
}

async function processJob(job) {
  job.state = 'running'
  job.startedAt = new Date().toISOString()
  store.writeJob(job)
  const accounts = store.readAccounts()
  for (const target of job.targets) {
    if (target.status === 'unsupported' || target.failedBeforeStart) continue
    const account = accounts.find((a) => a.id === target.accountId)
    if (!account) {
      patchTarget(job, target.key, { status: 'failed', step: '账号已被删除' })
      continue
    }
    patchTarget(job, target.key, { status: 'running', step: '正在打开' + target.platformLabel + '并上传…' })
    let res = null
    try {
      res = await runTarget(account, target, job.media)
      if (res && !res.ok && res.needVerify && account.platform === 'xiaohongshu') {
        // 461 = the platform wants a human check (slider). The headless browser cannot show it, so
        // redo this note in a visible window: the page's own captcha appears there, and once it is
        // passed the page's request goes through.
        patchTarget(job, target.key, {
          step: '小红书要求人机验证：已弹出小红书窗口，请在窗口里完成滑块验证（3 分钟内），完成后会自动继续发布'
        })
        res = await runXhs(account, target, job.media, { headed: true })
      }
    } catch (e) {
      res = { ok: false, stage: 'unknown', error: String((e && e.message) || e) }
    }
    if (res && res.ok) {
      const postId = String(res.postId || res.noteId || res.vid || '')
      const postUrl =
        target.platform === 'douyin' && postId
          ? 'https://www.douyin.com/video/' + postId
          : target.platform === 'xiaohongshu' && postId
            ? 'https://www.xiaohongshu.com/discovery/item/' + postId
            : ''
      const warnings = (target.warnings || []).concat(Array.isArray(res.warnings) ? res.warnings : [])
      patchTarget(job, target.key, {
        status: 'published',
        step: '发布成功' + (postId ? '（作品 ' + postId + '）' : ''),
        postUrl,
        publishedAt: new Date().toISOString(),
        warnings
      })
    } else if (res && res.needLogin) {
      patchTarget(job, target.key, { status: 'need_login', step: res.error || '登录态失效，请重新扫码' })
    } else {
      // Keep what the platform actually answered: "发布笔记失败：Error" alone says nothing about why.
      patchTarget(job, target.key, {
        status: 'failed',
        stage: (res && res.stage) || '',
        step: (res && (res.error || res.message)) || '发布失败',
        hint: (res && res.hint) || '',
        respStatus: (res && res.respStatus) || 0,
        respText: String((res && res.respText) || '').slice(0, 2000),
        steps: Array.isArray(res && res.steps) ? res.steps : undefined
      })
      log('publish failed', target.platform, target.accountId, (res && res.stage) || '', (res && res.error) || '', String((res && res.respText) || '').slice(0, 600))
    }
  }
  job.state = job.targets.every((t) => t.status === 'published' || t.status === 'unsupported') ? 'finished' : 'finished'
  job.finishedAt = new Date().toISOString()
  store.writeJob(job)
}

function summary(job) {
  if (!job) return null
  return {
    jobId: job.id,
    state: job.state,
    dryRun: job.dryRun,
    forcedDryRun: !!job.forcedDryRun,
    createdAt: job.createdAt,
    finishedAt: job.finishedAt || '',
    video: job.videoPath,
    media: job.media,
    targets: (job.targets || []).map((t) => ({
      accountId: t.accountId,
      account: t.accountName,
      platform: t.platform,
      platformLabel: t.platformLabel,
      status: t.status,
      step: t.step,
      hint: t.hint || '',
      failedBeforeStart: !!t.failedBeforeStart,
      mode: t.mode,
      title: t.title,
      postUrl: t.postUrl || '',
      dryRun: t.dryRun,
      warnings: t.warnings || []
    }))
  }
}

module.exports = {
  CONFIRM_TEXT,
  createJob,
  summary,
  probeMedia,
  ffmpegExe,
  ffprobeExe
}
