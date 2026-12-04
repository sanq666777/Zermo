import { host, useValue } from '@hermes/plugin-sdk'

/** The counters a usage payload carries; the gateway spreads more than `UsageStats` declares. */
interface Counters {
  cache_read?: number
  cache_write?: number
  input?: number
  output?: number
  prompt?: number
  total?: number
}

const num = (value: unknown) => (typeof value === 'number' && Number.isFinite(value) ? value : 0)

const pick = (usage: Counters | null | undefined) => ({
  cacheRead: num(usage?.cache_read),
  cacheWrite: num(usage?.cache_write),
  input: num(usage?.input),
  output: num(usage?.output),
  prompt: num(usage?.prompt),
  total: num(usage?.total)
})

type Snapshot = ReturnType<typeof pick>

/** Each session's counters when its latest turn began, so the line can show what that turn used.
 *  Usage is session-cumulative on the wire; a turn is the difference from its start. */
const turnStarts = new Map<string, Snapshot>()
const lastSeen = new Map<string, Snapshot>()
const wasBusy = new Map<string, boolean>()

export function trackTurns(): () => void {
  const update = () => {
    const sid = host.state.focusedSessionId.get()

    if (!sid) {
      return
    }

    const busy = host.state.busy.get()
    const current = pick(host.state.focusedUsage.get() as Counters | null)

    if (busy && !wasBusy.get(sid)) {
      // The turn just started: what came before it is the previous total.
      turnStarts.set(sid, lastSeen.get(sid) ?? current)
    }

    wasBusy.set(sid, busy)
    lastSeen.set(sid, current)
  }

  const stops = [
    host.state.busy.subscribe(update),
    host.state.focusedUsage.subscribe(update),
    host.state.focusedSessionId.subscribe(update)
  ]

  return () => stops.forEach(stop => stop())
}

function fmt(n: number): string {
  const units: [number, string][] = [
    [1e9, 'B'],
    [1e6, 'M'],
    [1e3, 'k']
  ]

  for (const [size, unit] of units) {
    if (n >= size) {
      const v = n / size

      return `${v >= 100 ? Math.round(v) : v.toFixed(1).replace(/\.0$/, '')}${unit}`
    }
  }

  return String(Math.round(n))
}

function diff(now: Snapshot, start: Snapshot): Snapshot {
  const d = {} as Snapshot

  for (const key of Object.keys(now) as (keyof Snapshot)[]) {
    d[key] = Math.max(0, now[key] - start[key])
  }

  return d
}

/** Share of the prompt read from cache: prompt = fresh input + cache reads + cache writes. */
function hitPct(s: Snapshot): null | number {
  const prompt = s.prompt || s.input + s.cacheRead + s.cacheWrite

  return prompt > 0 && s.cacheRead > 0 ? Math.round((s.cacheRead / prompt) * 100) : null
}

export function UsageLine() {
  const sid = useValue(host.state.focusedSessionId)
  const busy = useValue(host.state.busy)
  const usage = pick(useValue(host.state.focusedUsage) as Counters | null)

  if (!sid || usage.total <= 0) {
    return null
  }

  const start = turnStarts.get(sid)
  const turn = start ? diff(usage, start) : null
  const turnHit = turn ? hitPct(turn) : null
  const sessionHit = hitPct(usage)

  const parts: string[] = []

  if (turn && turn.total > 0) {
    parts.push(`${busy ? '本轮进行中' : '本轮'} ${fmt(turn.total)}`)
    parts.push(`输入 ${fmt(turn.input)}`)
    parts.push(`输出 ${fmt(turn.output)}`)

    if (turn.cacheRead > 0) {
      parts.push(`缓存读 ${fmt(turn.cacheRead)}${turnHit === null ? '' : `（命中 ${turnHit}%）`}`)
    }

    if (turn.cacheWrite > 0) {
      parts.push(`缓存写 ${fmt(turn.cacheWrite)}`)
    }
  }

  const sessionText = `本对话合计 ${fmt(usage.total)}${sessionHit === null ? '' : ` · 缓存命中 ${sessionHit}%`}`

  return (
    <div
      className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 px-1 text-[0.6875rem] leading-4 text-(--ui-text-tertiary) tabular-nums"
      data-slot="zero-usage-line"
      title="token 用量：本轮是这次发送到回答完成之间的增量；缓存命中 = 缓存读 ÷ 提示词总量"
    >
      {parts.length > 0 && <span className="min-w-0 truncate">{parts.join(' · ')}</span>}
      {parts.length > 0 && <span aria-hidden>｜</span>}
      <span className="min-w-0 truncate">{sessionText}</span>
    </div>
  )
}
