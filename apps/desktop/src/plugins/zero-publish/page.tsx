import { Codicon } from '@hermes/plugin-sdk'
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { pluginRest } from '@/api/plugins'

// The publish center is part of the app now, so it is drawn with the same
// shell tokens, type scale and controls as everything else — the Hermes
// distribution service is only the data and automation layer behind it.
const BASE = 'http://127.0.0.1:3781'
const PROBE_TIMEOUT_MS = 1200
const RETRY_MS = 2000
// Cold start budget: keep asking the gateway to start the service and probing for
// this long before telling the person it is down. A restart can take a few seconds
// (node + browser), and the old page gave up on the first probe.
const STARTUP_WINDOW_MS = 30000
const JOB_POLL_MS = 2000

const PLATFORM_LABEL: Record<string, string> = {
  douyin: '抖音',
  wechat_channels: '视频号',
  xiaohongshu: '小红书'
}

const PLATFORM_ORDER = ['douyin', 'wechat_channels', 'xiaohongshu']

type View = 'douyin' | 'history' | 'publish' | 'wechat_channels' | 'xiaohongshu'

interface Account {
  avatar?: string
  checked?: string
  error?: string
  id: string
  loggedIn?: boolean
  name: string
  nickname?: string
  platform: string
  statusError?: string
  loginUnverified?: boolean
}

interface JobTarget {
  account: string
  accountId: string
  dryRun?: boolean
  platform: string
  platformLabel?: string
  postUrl?: string
  hint?: string
  status: string
  step?: string
  title?: string
  warnings?: string[]
}

interface Job {
  createdAt: string
  dryRun?: boolean
  jobId: string
  media?: { durationSec?: number; height?: number; width?: number }
  state: string
  targets: JobTarget[]
  video?: string
}

interface Stats {
  failedPushes: number
  okPushes: number
  successRate: number
  totalJobs: number
}

interface Probe {
  durationSec?: number
  height?: number
  name: string
  path: string
  sizeMB?: number
  width?: number
}

type ServerState = 'checking' | 'down' | 'up'

function platformLabel(platform: string): string {
  return PLATFORM_LABEL[platform] ?? platform
}

function jobTitle(job: Job): string {
  const first = job.targets[0]?.title?.trim()

  if (first) {
    return first
  }

  const name = job.video?.split(/[\\/]/).pop()?.replace(/\.[^.]+$/, '')

  return name || '未命名'
}

function formatTime(iso: string): string {
  const date = new Date(iso)

  return Number.isNaN(date.getTime())
    ? ''
    : date.toLocaleString('zh-CN', { day: 'numeric', hour: '2-digit', minute: '2-digit', month: 'numeric' })
}

function targetDone(target: JobTarget): boolean {
  return ['published', 'dry_run', 'failed', 'need_login', 'unsupported'].includes(target.status)
}

function targetLabel(target: JobTarget): string {
  if (target.status === 'published') {
    return '已发布'
  }

  if (target.status === 'dry_run') {
    return '演练通过'
  }

  if (target.status === 'failed') {
    return '失败'
  }

  if (target.status === 'need_login') {
    return '需重登'
  }

  if (target.status === 'unsupported') {
    return '不可直连'
  }

  if (target.status === 'running') {
    return '发布中'
  }

  return '等待'
}

async function jsonRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${BASE}${path}`, init)
  const body = await response.json().catch(() => null)

  if (!response.ok || body?.ok === false) {
    throw new Error(body?.error || `发布服务返回 ${response.status}`)
  }

  return body as T
}

function postJson<T>(path: string, payload: unknown): Promise<T> {
  return jsonRequest<T>(path, {
    body: JSON.stringify(payload),
    headers: { 'Content-Type': 'application/json' },
    method: 'POST'
  })
}

/** Ask the gateway to start the distribution service through the plugin's own API.
 *  The page cannot do this by fetching port 3781: that port is down exactly when
 *  the user needs the reconnect button. */
async function ensureZeroService(): Promise<void> {
  try {
    await pluginRest<{ ok: boolean }>('zero-distribute', '/ensure', {
      method: 'POST',
      timeoutMs: 5000
    })
  } catch {
    // Health polling below is the truth; the explicit start is best-effort.
  }
}

/** Watches the distribution service that Hermes starts for itself on launch. */
function useZeroServer() {
  const [state, setState] = useState<ServerState>('checking')
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let alive = true
    let timer = 0
    const startedAt = Date.now()

    const check = async () => {
      // Cold start: ask the gateway to start the service on the first probe too,
      // not only after the person presses 重新连接. /ensure is idempotent.
      await ensureZeroService()
      const controller = new AbortController()
      const deadline = window.setTimeout(() => controller.abort(), PROBE_TIMEOUT_MS)

      const up = await fetch(`${BASE}/health`, { signal: controller.signal }).then(
        response => response.ok,
        () => false
      )

      window.clearTimeout(deadline)

      if (!alive) {
        return
      }

      if (up) {
        setState('up')

        return
      }

      if (Date.now() - startedAt < STARTUP_WINDOW_MS) {
        setState('checking')
        timer = window.setTimeout(check, RETRY_MS)

        return
      }

      setState('down')
    }

    void check()

    return () => {
      alive = false
      window.clearTimeout(timer)
    }
  }, [attempt])

  const retry = useCallback(() => {
    setState('checking')
    setAttempt(value => value + 1)
  }, [])

  return { retry, state }
}

function Section({ children, title, aside }: { aside?: ReactNode; children: ReactNode; title: string }) {
  return (
    <section className="rounded-lg border border-(--ui-stroke-secondary) bg-(--ui-bg-elevated)">
      <header className="flex h-10 items-center gap-2 border-b border-(--ui-stroke-secondary) px-3">
        <h2 className="text-[0.8125rem] font-medium text-foreground">{title}</h2>
        {aside ? <div className="ml-auto flex items-center gap-2">{aside}</div> : null}
      </header>
      <div className="p-3">{children}</div>
    </section>
  )
}

function Field({ children, label }: { children: ReactNode; label: string }) {
  return (
    <label className="flex flex-col gap-1.5">
      <span className="text-[0.6875rem] font-medium tracking-wide text-(--ui-text-tertiary)">{label}</span>
      {children}
    </label>
  )
}

const inputClass =
  'h-8 w-full rounded-md border border-(--ui-stroke-secondary) bg-(--ui-surface-background) px-2.5 text-xs text-foreground outline-none placeholder:text-(--ui-text-tertiary) focus:border-(--ui-stroke-tertiary)'

function StatusDot({ status }: { status: string }) {
  const tone =
    status === 'published' || status === 'dry_run'
      ? 'bg-emerald-500'
      : status === 'failed'
        ? 'bg-red-500'
        : status === 'running' || status === 'need_login'
          ? 'bg-amber-400'
          : 'bg-(--ui-text-tertiary)'

  return <span className={`inline-block size-1.5 shrink-0 rounded-full ${tone}`} />
}

function AccountRow({
  account,
  checked,
  onLogin,
  onToggle,
  pending
}: {
  account: Account
  checked: boolean
  onLogin: () => void
  onToggle: () => void
  pending?: boolean
}) {
  const known = account.loggedIn === true || account.loggedIn === false

  return (
    <div className="flex items-center gap-2 rounded-md px-1 py-1.5 transition-colors hover:bg-(--ui-control-hover-background)">
      <input
        checked={checked}
        className="size-3.5 shrink-0 accent-(--theme-primary)"
        onChange={onToggle}
        type="checkbox"
      />
      <span className="grid size-6 shrink-0 place-items-center overflow-hidden rounded-full bg-(--ui-control-hover-background) text-[0.625rem] text-(--ui-text-tertiary)">
        {account.avatar ? (
          <img alt="" className="size-full object-cover" referrerPolicy="no-referrer" src={account.avatar} />
        ) : (
          account.name.slice(0, 1)
        )}
      </span>
      <span className="min-w-0 flex-1 truncate text-xs text-foreground">{account.nickname || account.name}</span>
      {pending ? (
        <span className="shrink-0 text-[0.625rem] text-amber-500">等待扫码</span>
      ) : account.loggedIn === true && account.loginUnverified ? (
        <button
          className="shrink-0 rounded px-1.5 py-0.5 text-[0.625rem] text-amber-500 transition-colors hover:bg-(--ui-control-hover-background)"
          onClick={onLogin}
          type="button"
        >
          重新登录
        </button>
      ) : account.loggedIn === true ? (
        <span className="shrink-0 text-[0.625rem] text-emerald-500">已登录</span>
      ) : known ? (
        <button
          className="shrink-0 rounded px-1.5 py-0.5 text-[0.625rem] text-amber-500 transition-colors hover:bg-(--ui-control-hover-background)"
          onClick={onLogin}
          type="button"
        >
          登录
        </button>
      ) : (
        <span className="shrink-0 text-[0.625rem] text-(--ui-text-tertiary)">状态未知</span>
      )}
    </div>
  )
}

export function ZeroPublishPage() {
  const { retry, state } = useZeroServer()
  const [view, setView] = useState<View>('publish')
  const [accounts, setAccounts] = useState<Account[]>([])
  const [stats, setStats] = useState<Stats | null>(null)
  const [jobs, setJobs] = useState<Job[]>([])
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set())
  const [video, setVideo] = useState<Probe | null>(null)
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [dryRun, setDryRun] = useState(true)
  const [original, setOriginal] = useState(false)
  const [checkingLogin, setCheckingLogin] = useState(false)
  const [loggingIn, setLoggingIn] = useState<null | string>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null)
  const [confirming, setConfirming] = useState(false)
  const [confirmText, setConfirmText] = useState('')
  const [activeJob, setActiveJob] = useState<Job | null>(null)
  const [removing, setRemoving] = useState<null | string>(null)
  const fileRef = useRef<HTMLInputElement>(null)

  const load = useCallback(async () => {
    const [accountList, jobList, statsResult] = await Promise.all([
      jsonRequest<{ accounts: Account[] }>('/accounts'),
      jsonRequest<{ jobs: Job[] }>('/jobs?limit=50'),
      jsonRequest<{ stats: Stats }>('/stats')
    ])

    setAccounts(accountList.accounts)
    setJobs(jobList.jobs)
    setStats(statsResult.stats)
  }, [])

  // Cookie presence is instant but can be stale, so the page also asks the
  // service to open each account's real page once. That answer wins.
  const refreshLogin = useCallback(async () => {
    setCheckingLogin(true)

    try {
      const deep = await jsonRequest<{ accounts: Account[] }>('/accounts?status=deep')
      setAccounts(deep.accounts)
    } catch {
      // Keep the cookie-level answer; the user can retry with 刷新.
    } finally {
      setCheckingLogin(false)
    }
  }, [])

  useEffect(() => {
    if (state !== 'up') {
      return
    }

    let alive = true

    void load().catch(error => {
      if (alive) {
        setNotice({ ok: false, text: error instanceof Error ? error.message : String(error) })
      }
    })
    void refreshLogin()

    return () => {
      alive = false
    }
  }, [load, refreshLogin, state])

  // Follow the running job only: its progress is the one thing on this page
  // that changes while the user watches.
  useEffect(() => {
    if (!activeJob || activeJob.state === 'finished') {
      return
    }

    let alive = true

    const timer = window.setInterval(() => {
      void jsonRequest<{ job: Job }>(`/job?id=${encodeURIComponent(activeJob.jobId)}`)
        .then(({ job }) => {
          if (alive) {
            setActiveJob(job)
          }

          if (job.state === 'finished') {
            void load().catch(() => undefined)
          }
        })
        .catch(() => undefined)
    }, JOB_POLL_MS)

    return () => {
      alive = false
      window.clearInterval(timer)
    }
  }, [activeJob, load])

  const grouped = useMemo(() => {
    const groups = new Map<string, Account[]>()

    for (const account of accounts) {
      const list = groups.get(account.platform) ?? []
      list.push(account)
      groups.set(account.platform, list)
    }

    return [...groups.entries()].sort(([a], [b]) => PLATFORM_ORDER.indexOf(a) - PLATFORM_ORDER.indexOf(b))
  }, [accounts])

  const toggle = (id: string) => {
    setSelected(previous => {
      const next = new Set(previous)

      if (next.has(id)) {
        next.delete(id)
      } else {
        next.add(id)
      }

      return next
    })
  }

  const pickVideo = async (file: File | undefined) => {
    if (!file) {
      return
    }

    const path = window.hermesDesktop?.getPathForFile(file) || ''

    if (!path) {
      setNotice({ ok: false, text: '读不到这个文件的本地路径，换一个文件试试。' })

      return
    }

    try {
      const probe = await postJson<Probe>('/probe', { videoPath: path })
      setVideo(probe)

      if (!title) {
        setTitle(probe.name.replace(/\.[^.]+$/, ''))
      }

      setNotice(null)
    } catch (error) {
      setNotice({ ok: false, text: error instanceof Error ? error.message : String(error) })
    }
  }

  const publish = async (confirmed: boolean) => {
    if (!video || selected.size === 0) {
      return
    }

    setBusy(true)

    try {
      const result = await postJson<{ job: Job }>('/publish', {
        accountIds: [...selected],
        confirmPublish: confirmed,
        confirmText: confirmed ? '确认发布' : '',
        description,
        dryRun: !confirmed,
        original,
        title,
        videoPath: video.path
      })

      setConfirming(false)
      setConfirmText('')
      setNotice(null)
      setActiveJob(result.job)
      await load()
    } catch (error) {
      setNotice({ ok: false, text: error instanceof Error ? error.message : String(error) })
    } finally {
      setBusy(false)
    }
  }

  const login = async (account: Account) => {
    const bridge = window.hermesDesktop?.zeroLogin

    if (!bridge) {
      setNotice({ ok: false, text: '这个界面不能打开应用内登录窗口，请用桌面版操作。' })

      return
    }

    setLoggingIn(account.id)
    setNotice(null)

    try {
      const result = await bridge({ accountId: account.id, platform: account.platform })

      if (!result.ok) {
        if (!result.canceled) {
          setNotice({ ok: false, text: result.error || '登录没有完成' })
        }

        return
      }

      await load()
      await refreshLogin()
    } catch (error) {
      setNotice({ ok: false, text: error instanceof Error ? error.message : String(error) })
    } finally {
      setLoggingIn(null)
    }
  }

  // Accounts are added bare: the platform's own name and avatar arrive at
  // sign-in, so there is nothing to type here.
  const addAccount = async (platform: string) => {
    try {
      await postJson('/accounts/add', { platform })
      await load()
    } catch (error) {
      setNotice({ ok: false, text: error instanceof Error ? error.message : String(error) })
    }
  }

  const openBackend = async (account: Account) => {
    const bridge = window.hermesDesktop?.zeroOpenAccount

    if (!bridge) {
      setNotice({ ok: false, text: '这个界面打不开后台窗口，请用桌面版操作。' })

      return
    }

    try {
      const result = await bridge({ accountId: account.id, platform: account.platform })

      if (!result.ok) {
        throw new Error(result.error || '打不开后台页面')
      }
    } catch (error) {
      setNotice({ ok: false, text: error instanceof Error ? error.message : String(error) })
    }
  }

  const removeAccount = async (account: Account) => {
    if (removing !== account.id) {
      setRemoving(account.id)

      return
    }

    try {
      await postJson('/accounts/remove', { id: account.id })
      setRemoving(null)
      setSelected(previous => {
        const next = new Set(previous)
        next.delete(account.id)

        return next
      })
      await load()
    } catch (error) {
      setNotice({ ok: false, text: error instanceof Error ? error.message : String(error) })
    }
  }

  const startClicked = () => {
    if (!dryRun) {
      setConfirming(true)

      return
    }

    void publish(false)
  }

  if (state !== 'up') {
    return (
      <div className="relative flex h-full flex-col overflow-hidden bg-(--ui-surface-background)">
        <div className="grid flex-1 place-items-center px-6">
          <div className="flex max-w-sm flex-col items-center gap-3 text-center">
            <span className="grid size-10 place-items-center rounded-full border border-(--ui-stroke-secondary) text-(--ui-text-tertiary)">
              <Codicon name={state === 'checking' ? 'loading' : 'send'} size="1.15rem" />
            </span>
            <div className="text-sm font-medium text-foreground">
              {state === 'checking' ? '正在启动发布服务…' : '发布服务没有响应'}
            </div>
            <div className="text-xs leading-relaxed text-muted-foreground">
              {state === 'checking'
                ? '账号、上传和平台登录都由应用自带的发布服务处理。'
                : '它是随 Hermes 一起启动的后台服务。重启一次 Hermes，或点下面的重新连接。'}
            </div>
            {state === 'down' && (
              <button
                className="mt-1 inline-flex h-8 items-center gap-1.5 rounded-md border border-(--ui-stroke-secondary) px-3 text-xs font-medium text-foreground transition-colors hover:bg-(--ui-control-hover-background)"
                onClick={retry}
                type="button"
              >
                <Codicon name="refresh" size="0.8rem" />
                重新连接
              </button>
            )}
          </div>
        </div>
      </div>
    )
  }

  const videoLine = video
    ? `${video.name} · ${video.sizeMB ?? 0} MB${video.durationSec ? ` · ${video.durationSec.toFixed(1)}s` : ''}${
        video.width ? ` · ${video.width}×${video.height}` : ''
      }`
    : ''

  const tabs: Array<{ id: View; label: string }> = [
    { id: 'publish', label: '发布台' },
    { id: 'douyin', label: '抖音账号' },
    { id: 'wechat_channels', label: '视频号账号' },
    { id: 'xiaohongshu', label: '小红书账号' },
    { id: 'history', label: '发布记录' }
  ]

  const platformAccounts = view === 'publish' || view === 'history' ? [] : accounts.filter(a => a.platform === view)

  const jobProgress = activeJob
    ? {
        done: activeJob.targets.filter(targetDone).length,
        finished: activeJob.state === 'finished',
        total: activeJob.targets.length
      }
    : null

  return (
    <div className="relative flex h-full flex-col overflow-hidden bg-(--ui-surface-background)">
      {/* The header stays text only: the window controls float over its right
          end in the redesigned shell, so actions live in the tab row below. */}
      <header className="flex h-12 shrink-0 items-center gap-3 border-b border-(--ui-stroke-secondary) px-4">
        <div className="min-w-0">
          <h1 className="text-[0.875rem] font-medium text-foreground">发布中心</h1>
          <p className="truncate text-[0.6875rem] text-(--ui-text-tertiary)">
            视频、文案和账号，一次分发到抖音、视频号、小红书
          </p>
        </div>
      </header>

      <div className="flex h-9 shrink-0 items-center gap-1 overflow-x-auto border-b border-(--ui-stroke-secondary) px-4">
        {tabs.map(tab => (
          <button
            className={`relative inline-flex h-full shrink-0 items-center px-2 text-[0.75rem] transition-colors ${
              view === tab.id
                ? 'text-foreground after:absolute after:inset-x-2 after:bottom-0 after:h-0.5 after:rounded-full after:bg-(--theme-primary)'
                : 'text-(--ui-text-tertiary) hover:text-foreground'
            }`}
            key={tab.id}
            onClick={() => setView(tab.id)}
            type="button"
          >
            {tab.label}
          </button>
        ))}
        <div className="ml-auto flex shrink-0 items-center gap-2 pl-2">
          <button
            className="inline-flex h-7 items-center gap-1.5 rounded-md border border-(--ui-stroke-secondary) px-2 text-[0.6875rem] text-(--ui-text-secondary) transition-colors hover:bg-(--ui-control-hover-background) hover:text-foreground"
            onClick={() => {
              void load().catch(error => setNotice({ ok: false, text: String(error) }))
              void refreshLogin()
            }}
            type="button"
          >
            <Codicon name="refresh" size="0.75rem" />
            刷新
          </button>
        </div>
      </div>

      <div className="flex-1 overflow-y-auto">
        <div className="mx-auto flex w-full max-w-[min(100%,110rem)] flex-col gap-3 p-4 2xl:px-8">
          {notice && (
            <div
              className={`flex items-start gap-2 rounded-md border px-3 py-2 text-xs ${
                notice.ok
                  ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-400'
                  : 'border-red-500/30 bg-red-500/10 text-red-400'
              }`}
            >
              <span className="min-w-0 flex-1 break-words">{notice.text}</span>
              <button className="shrink-0 opacity-60 hover:opacity-100" onClick={() => setNotice(null)} type="button">
                <Codicon name="close" size="0.75rem" />
              </button>
            </div>
          )}

          {view === 'publish' && (
            <>
              {stats && (
                <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
                  {[
                    ['发布任务', String(stats.totalJobs)],
                    ['成功推送', String(stats.okPushes)],
                    ['失败推送', String(stats.failedPushes)],
                    ['成功率', `${stats.successRate}%`]
                  ].map(([label, value]) => (
                    <div
                      className="flex items-baseline justify-between rounded-lg border border-(--ui-stroke-secondary) bg-(--ui-bg-elevated) px-3 py-2"
                      key={label}
                    >
                      <span className="text-[0.6875rem] text-(--ui-text-tertiary)">{label}</span>
                      <span className="text-sm font-medium tabular-nums text-foreground">{value}</span>
                    </div>
                  ))}
                </div>
              )}

              <div className="grid gap-3 md:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
                <Section title="发布台">
                  <div className="flex flex-col gap-3">
                    <div>
                      <span className="mb-1.5 block text-[0.6875rem] font-medium tracking-wide text-(--ui-text-tertiary)">
                        视频
                      </span>
                      <input
                        accept="video/*,.mp4,.mov,.m4v"
                        className="hidden"
                        onChange={event => {
                          void pickVideo(event.target.files?.[0])
                          event.target.value = ''
                        }}
                        ref={fileRef}
                        type="file"
                      />
                      {video ? (
                        <div className="flex items-center gap-2 rounded-md border border-(--ui-stroke-secondary) bg-(--ui-surface-background) px-3 py-2">
                          <Codicon name="file-media" size="0.95rem" />
                          <span className="min-w-0 flex-1 truncate text-xs text-foreground" title={videoLine}>
                            {videoLine}
                          </span>
                          <button
                            className="shrink-0 text-[0.6875rem] text-(--ui-text-tertiary) hover:text-foreground"
                            onClick={() => {
                              setVideo(null)
                              fileRef.current?.click()
                            }}
                            type="button"
                          >
                            换一个
                          </button>
                        </div>
                      ) : (
                        <button
                          className="flex w-full items-center justify-center gap-2 rounded-md border border-dashed border-(--ui-stroke-secondary) bg-(--ui-surface-background) px-3 py-6 text-xs text-(--ui-text-tertiary) transition-colors hover:border-(--ui-stroke-tertiary) hover:text-foreground"
                          onClick={() => fileRef.current?.click()}
                          type="button"
                        >
                          <Codicon name="cloud-upload" size="1rem" />
                          选择要分发的视频 · MP4 / MOV
                        </button>
                      )}
                    </div>

                    <Field label="标题">
                      <input
                        className={inputClass}
                        onChange={event => setTitle(event.target.value)}
                        placeholder="一句话点出这条视频的看点"
                        value={title}
                      />
                    </Field>

                    <Field label="简介 / 正文">
                      <textarea
                        className={`${inputClass} h-24 resize-none py-2 leading-relaxed`}
                        onChange={event => setDescription(event.target.value)}
                        placeholder="正文直接写，话题用 #话题 跟在里面"
                        value={description}
                      />
                    </Field>

                    <div className="flex items-center gap-3">
                      <button
                        aria-pressed={original}
                        className={`relative h-5 w-9 shrink-0 rounded-full transition-colors ${
                          original ? 'bg-(--theme-primary)' : 'bg-(--ui-stroke-tertiary)'
                        }`}
                        onClick={() => setOriginal(value => !value)}
                        type="button"
                      >
                        <span
                          className={`absolute top-0.5 size-4 rounded-full bg-white transition-[left] ${
                            original ? 'left-[1.125rem]' : 'left-0.5'
                          }`}
                        />
                      </button>
                      <span className="min-w-0 flex-1 text-[0.6875rem] leading-relaxed text-(--ui-text-tertiary)">
                        原创声明：视频号、小红书直连都会带上（小红书要视频满 10 秒、账号有原创权限）
                      </span>
                    </div>

                    <div className="flex items-center gap-3 border-t border-(--ui-stroke-secondary) pt-3">
                      <button
                        aria-pressed={dryRun}
                        className={`relative h-5 w-9 shrink-0 rounded-full transition-colors ${
                          dryRun ? 'bg-(--theme-primary)' : 'bg-(--ui-stroke-tertiary)'
                        }`}
                        onClick={() => setDryRun(value => !value)}
                        type="button"
                      >
                        <span
                          className={`absolute top-0.5 size-4 rounded-full bg-white transition-[left] ${
                            dryRun ? 'left-[1.125rem]' : 'left-0.5'
                          }`}
                        />
                      </button>
                      <span className="min-w-0 flex-1 text-[0.6875rem] leading-relaxed text-(--ui-text-tertiary)">
                        {dryRun ? '演练模式：会走完整流程，但不会真的发到平台' : '真发模式：会直接发到所选账号'}
                      </span>
                      <span className="shrink-0 text-[0.6875rem] text-(--ui-text-tertiary)">
                        已选 {selected.size} 个账号
                      </span>
                      <button
                        className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-md bg-primary px-3 text-xs font-medium text-primary-foreground transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-40"
                        disabled={busy || !video || selected.size === 0}
                        onClick={startClicked}
                        type="button"
                      >
                        <Codicon name={dryRun ? 'play' : 'send'} size="0.8rem" />
                        {busy ? '提交中…' : dryRun ? '演练发布' : '开始发布'}
                      </button>
                    </div>
                  </div>
                </Section>

                <div className="flex flex-col gap-3">
                  <Section
                    aside={
                      <span className="flex items-center gap-1.5 text-[0.625rem] text-(--ui-text-tertiary)">
                        {checkingLogin ? (
                          <>
                            <Codicon className="animate-spin" name="loading" size="0.7rem" />
                            核对登录中
                          </>
                        ) : (
                          `已选 ${selected.size}`
                        )}
                      </span>
                    }
                    title="分发目标"
                  >
                    <div className="flex flex-col gap-3">
                      {grouped.length === 0 && (
                        <p className="text-xs text-(--ui-text-tertiary)">还没有接入平台账号。</p>
                      )}
                      {grouped.map(([platform, rows]) => (
                        <div key={platform}>
                          <div className="mb-1 flex items-center justify-between">
                            <span className="text-[0.625rem] font-medium tracking-wide text-(--ui-text-tertiary)">
                              {platformLabel(platform)}
                            </span>
                            <button
                              className="text-[0.625rem] text-(--ui-text-tertiary) hover:text-foreground"
                              onClick={() =>
                                setSelected(previous => {
                                  const next = new Set(previous)
                                  const allChosen = rows.every(row => next.has(row.id))
                                  rows.forEach(row => (allChosen ? next.delete(row.id) : next.add(row.id)))

                                  return next
                                })
                              }
                              type="button"
                            >
                              {rows.every(row => selected.has(row.id)) ? '全不选' : '全选'}
                            </button>
                          </div>
                          {rows.map(account => (
                            <AccountRow
                              account={account}
                              checked={selected.has(account.id)}
                              key={account.id}
                              onLogin={() => void login(account)}
                              onToggle={() => toggle(account.id)}
                              pending={loggingIn === account.id}
                            />
                          ))}
                        </div>
                      ))}
                    </div>
                  </Section>

                  {activeJob && jobProgress && (
                    <Section
                      aside={
                        <span className="text-[0.625rem] text-(--ui-text-tertiary)">
                          {jobProgress.finished ? '已完成' : `${jobProgress.done}/${jobProgress.total}`}
                        </span>
                      }
                      title={jobProgress.finished ? '发布完成' : '正在发布'}
                    >
                      <div className="flex flex-col gap-2">
                        <div className="flex items-center gap-2">
                          <span className="min-w-0 flex-1 truncate text-xs text-foreground">
                            {jobTitle(activeJob)}
                          </span>
                          {!jobProgress.finished && (
                            <Codicon className="animate-spin text-(--ui-text-tertiary)" name="loading" size="0.8rem" />
                          )}
                          <button
                            className="text-(--ui-text-tertiary) hover:text-foreground"
                            onClick={() => setActiveJob(null)}
                            title="收起"
                            type="button"
                          >
                            <Codicon name="close" size="0.75rem" />
                          </button>
                        </div>
                        <div className="h-1 overflow-hidden rounded-full bg-(--ui-stroke-secondary)">
                          <div
                            className="h-full rounded-full bg-(--theme-primary) transition-[width] duration-500"
                            style={{
                              width: `${jobProgress.total ? Math.round((jobProgress.done / jobProgress.total) * 100) : 5}%`
                            }}
                          />
                        </div>
                        <div className="flex flex-col gap-1">
                          {activeJob.targets.map(target => (
                            <div className="flex flex-col gap-0.5" key={`${target.platform}-${target.account}`}>
                              <div className="flex items-center gap-2 text-[0.6875rem] text-(--ui-text-tertiary)">
                                <StatusDot status={target.status} />
                                <span className="min-w-0 flex-1 truncate">
                                  {target.platformLabel || platformLabel(target.platform)} · {target.account}
                                </span>
                                <span
                                  className={
                                    target.status === 'failed'
                                      ? 'shrink-0 text-red-400'
                                      : target.status === 'ok'
                                        ? 'shrink-0 text-emerald-500'
                                        : 'shrink-0'
                                  }
                                >
                                  {targetLabel(target)}
                                </span>
                              </div>
                              {target.step && target.status !== 'published' && target.status !== 'dry_run' ? (
                                <span
                                  className={`pl-4 text-[0.625rem] leading-relaxed ${
                                    target.status === 'failed' || target.status === 'need_login'
                                      ? 'text-red-400'
                                      : 'text-(--ui-text-tertiary)'
                                  }`}
                                >
                                  {target.step}
                                </span>
                              ) : null}
                              {target.hint ? (
                                <span className="pl-4 text-[0.625rem] leading-relaxed text-amber-500/90">{target.hint}</span>
                              ) : null}
                              {(target.warnings || []).map(warning => (
                                <span className="pl-4 text-[0.625rem] leading-relaxed text-amber-500/90" key={warning}>
                                  {warning}
                                </span>
                              ))}
                            </div>
                          ))}
                        </div>
                      </div>
                    </Section>
                  )}
                </div>
              </div>
            </>
          )}

          {(view === 'douyin' || view === 'wechat_channels' || view === 'xiaohongshu') && (
            <Section
              aside={<span className="text-[0.625rem] text-(--ui-text-tertiary)">{platformAccounts.length} 个账号</span>}
              title={`${platformLabel(view)}账号`}
            >
              <div className="flex flex-col gap-3">
                <div className="flex flex-col gap-1">
                  {platformAccounts.length === 0 && (
                    <p className="text-xs text-(--ui-text-tertiary)">还没有添加{platformLabel(view)}账号。</p>
                  )}
                  {platformAccounts.map(account => (
                    <div
                      className="flex items-center gap-2.5 rounded-md border border-(--ui-stroke-secondary) px-3 py-2"
                      key={account.id}
                    >
                      <span className="grid size-8 shrink-0 place-items-center overflow-hidden rounded-full bg-(--ui-control-hover-background) text-xs text-(--ui-text-tertiary)">
                        {account.avatar ? (
                          <img
                            alt=""
                            className="size-full object-cover"
                            referrerPolicy="no-referrer"
                            src={account.avatar}
                          />
                        ) : (
                          account.name.slice(0, 1)
                        )}
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-xs text-foreground">{account.nickname || account.name}</div>
                        <div className="text-[0.625rem] text-(--ui-text-tertiary)">
                          {account.loggedIn === true && account.loginUnverified
                            ? '登录态待核对'
                            : account.loggedIn === true
                              ? '已登录'
                              : account.loggedIn === false
                                ? '未登录'
                                : '登录态待核对'}
                        </div>
                      </div>
                      {(account.loggedIn !== true || account.loginUnverified) && (
                        <button
                          className="shrink-0 rounded-md border border-(--ui-stroke-secondary) px-2 py-1 text-[0.625rem] text-(--ui-text-secondary) hover:bg-(--ui-control-hover-background) hover:text-foreground disabled:opacity-50"
                          disabled={loggingIn === account.id}
                          onClick={() => void login(account)}
                          type="button"
                        >
                          {loggingIn === account.id ? '等待扫码…' : account.loginUnverified ? '重新登录' : '登录'}
                        </button>
                      )}
                      <button
                        className="shrink-0 rounded-md border border-(--ui-stroke-secondary) px-2 py-1 text-[0.625rem] text-(--ui-text-secondary) hover:bg-(--ui-control-hover-background) hover:text-foreground"
                        onClick={() => void openBackend(account)}
                        type="button"
                      >
                        打开后台
                      </button>
                      <button
                        className={`shrink-0 rounded-md px-2 py-1 text-[0.625rem] transition-colors ${
                          removing === account.id
                            ? 'bg-red-500/15 text-red-400'
                            : 'text-(--ui-text-tertiary) hover:bg-(--ui-control-hover-background) hover:text-foreground'
                        }`}
                        onBlur={() => setRemoving(null)}
                        onClick={() => void removeAccount(account)}
                        type="button"
                      >
                        {removing === account.id ? '确认移除' : '移除'}
                      </button>
                    </div>
                  ))}
                </div>

                <div className="flex items-center gap-2 border-t border-(--ui-stroke-secondary) pt-3">
                  <button
                    className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-md border border-(--ui-stroke-secondary) px-3 text-xs text-(--ui-text-secondary) hover:bg-(--ui-control-hover-background) hover:text-foreground"
                    onClick={() => void addAccount(view)}
                    type="button"
                  >
                    <Codicon name="add" size="0.75rem" />
                    添加账号
                  </button>
                  <span className="text-[0.625rem] leading-relaxed text-(--ui-text-tertiary)">
                    直接添加，登录后自动用平台账号的名字和头像；账号和登录状态都留在 Hermes 里。
                  </span>
                </div>
              </div>
            </Section>
          )}

          {view === 'history' && (
            <Section
              aside={<span className="text-[0.625rem] text-(--ui-text-tertiary)">{jobs.length} 条</span>}
              title="发布记录"
            >
              <div className="flex flex-col gap-2">
                {jobs.length === 0 && <p className="text-xs text-(--ui-text-tertiary)">还没有发布记录。</p>}
                {jobs.map(job => (
                  <div className="rounded-md border border-(--ui-stroke-secondary) px-3 py-2" key={job.jobId}>
                    <div className="flex items-center gap-2">
                      <span className="min-w-0 flex-1 truncate text-xs text-foreground">{jobTitle(job)}</span>
                      <span className="shrink-0 text-[0.625rem] text-(--ui-text-tertiary)">
                        {formatTime(job.createdAt)}
                      </span>
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1">
                      {job.targets.map(target => (
                        <span
                          className="inline-flex items-center gap-1 text-[0.625rem] text-(--ui-text-tertiary)"
                          key={`${job.jobId}-${target.platform}-${target.account}`}
                          title={[target.step || target.status, ...(target.warnings || [])].join('\n')}
                        >
                          <StatusDot status={target.status} />
                          {target.platformLabel || platformLabel(target.platform)} · {target.account}
                          {target.dryRun ? ' · 演练' : ''}
                        </span>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            </Section>
          )}
        </div>
      </div>

      {confirming && (
        <div className="absolute inset-0 z-50 grid place-items-center bg-black/45 p-6">
          <div className="w-full max-w-sm rounded-lg border border-(--ui-stroke-secondary) bg-(--ui-bg-elevated) p-4 shadow-xl">
            <div className="text-sm font-medium text-foreground">确认真发？</div>
            <p className="mt-1 text-xs leading-relaxed text-(--ui-text-tertiary)">
              这条视频会直接发到已选的 {selected.size} 个账号。输入「确认发布」继续。
            </p>
            <input
              autoFocus
              className={`${inputClass} mt-3`}
              onChange={event => setConfirmText(event.target.value)}
              placeholder="确认发布"
              value={confirmText}
            />
            <div className="mt-3 flex justify-end gap-2">
              <button
                className="inline-flex h-8 items-center rounded-md border border-(--ui-stroke-secondary) px-3 text-xs text-(--ui-text-secondary) hover:bg-(--ui-control-hover-background)"
                onClick={() => {
                  setConfirming(false)
                  setConfirmText('')
                }}
                type="button"
              >
                取消
              </button>
              <button
                className="inline-flex h-8 items-center rounded-md bg-primary px-3 text-xs font-medium text-primary-foreground disabled:cursor-not-allowed disabled:opacity-40"
                disabled={busy || confirmText.trim() !== '确认发布'}
                onClick={() => void publish(true)}
                type="button"
              >
                确认发布
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
