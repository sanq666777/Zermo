import { host, useValue } from '@hermes/plugin-sdk'
import { Database, Gauge } from 'lucide-react'
import { type ReactNode, useCallback } from 'react'

import { ContextUsagePanel } from '@/app/shell/context-usage-panel'
import { useContextBreakdown } from '@/app/shell/hooks/use-context-breakdown'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { requestGatewayForActiveRoute } from '@/store/active-route-request'
import { activeGatewayProfileKey } from '@/store/gateway'
import { $messages } from '@/store/session'
import type { UsageStats } from '@/types/hermes'

/** The counters a usage payload carries; the gateway spreads more than `UsageStats` declares. */
interface Counters {
  avg_tps?: number
  model_seconds?: number
  tool_seconds?: number
  ttft_avg_s?: number
  cache_read?: number
  calls?: number
  context_percent?: number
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

/** A small ring filled to `pct` of the way round: the context window in use. */
function ContextRing({ pct }: { pct: number }) {
  const r = 6
  const c = 2 * Math.PI * r
  const filled = Math.max(0, Math.min(100, pct)) / 100

  return (
    <svg aria-hidden className="size-3.5 shrink-0 -rotate-90" viewBox="0 0 16 16">
      <circle cx="8" cy="8" fill="none" r={r} stroke="currentColor" strokeOpacity="0.25" strokeWidth="2" />
      <circle
        cx="8"
        cy="8"
        fill="none"
        r={r}
        stroke="currentColor"
        strokeDasharray={`${c * filled} ${c}`}
        strokeLinecap="round"
        strokeWidth="2"
      />
    </svg>
  )
}

function duration(seconds: number): string {
  if (seconds < 60) {
    return `${seconds.toFixed(1)}秒`
  }

  const m = Math.floor(seconds / 60)
  const sec = Math.round(seconds % 60)

  if (m < 60) {
    return `${m}分${sec}秒`
  }

  return `${Math.floor(m / 60)}小时${m % 60}分`
}

const exact = (n: number) => `${Math.round(n).toLocaleString('en-US')} tok`

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center justify-between gap-6 py-1">
      <span className="text-(--ui-text-secondary)">{label}</span>
      <span className="tabular-nums">{value}</span>
    </div>
  )
}

function Panel({ icon, title, total, children }: { children: ReactNode; icon: ReactNode; title: string; total: string }) {
  return (
    <div className="flex w-72 flex-col text-[0.8125rem]">
      <div className="flex items-center justify-between gap-4 border-b border-(--ui-stroke-secondary) pb-2.5">
        <span className="flex items-center gap-2 font-medium">
          {icon}
          {title}
        </span>
        <span className="font-semibold tabular-nums">{total}</span>
      </div>
      <div className="pt-2">{children}</div>
    </div>
  )
}

function Chip({
  children,
  className,
  panel,
  panelClassName = 'p-4'
}: {
  children: ReactNode
  className?: string
  panel: ReactNode
  panelClassName?: string
}) {
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          className={`flex min-w-0 items-center gap-1.5 rounded-md px-2 py-0.5 hover:bg-(--ui-fill-secondary) data-[state=open]:bg-(--ui-fill-secondary) ${className ?? ''}`}
          type="button"
        >
          {children}
        </button>
      </PopoverTrigger>
      <PopoverContent align="center" className={`w-auto ${panelClassName}`} side="top" sideOffset={8}>
        {panel}
      </PopoverContent>
    </Popover>
  )
}

export function UsageLine() {
  const sid = useValue(host.state.focusedSessionId)
  const busy = useValue(host.state.busy)
  const raw = useValue(host.state.focusedUsage) as Counters | null
  const turns = useValue($messages).filter(message => message.role === 'user').length
  const usage = pick(raw)

  const requestGateway = useCallback(
    <T,>(method: string, params?: Record<string, unknown>) =>
      requestGatewayForActiveRoute<T>(activeGatewayProfileKey(), method, params ?? {}),
    []
  )

  const { breakdown, loading } = useContextBreakdown({ busy, enabled: Boolean(sid), requestGateway, sessionId: sid })

  if (!sid || usage.total <= 0) {
    return null
  }

  const start = turnStarts.get(sid)
  const turn = start ? diff(usage, start) : null
  const sessionHit = hitPct(usage)
  const steps = num(raw?.calls)
  const tps = num(raw?.avg_tps)
  const context = breakdown?.context_percent ?? (typeof raw?.context_percent === 'number' ? raw.context_percent : null)
  const gaugeUsage = { ...(raw as unknown as UsageStats), ...(breakdown ?? {}) } as UsageStats

  const statsPanel = (
    <Panel icon={<Gauge className="size-4" />} title="会话统计" total={`${turns} 轮 ${steps} 步`}>
      {raw?.model_seconds !== undefined && <Row label="模型用时" value={duration(num(raw.model_seconds))} />}
      {raw?.tool_seconds !== undefined && <Row label="工具调用用时" value={duration(num(raw.tool_seconds))} />}
      {raw?.ttft_avg_s !== undefined && <Row label="首 token 平均（TTFT）" value={`${num(raw.ttft_avg_s).toFixed(1)}秒`} />}
      {tps > 0 && <Row label="输出速度（TPS）" value={`${Math.round(tps)} tok/s`} />}
      {raw?.model_seconds === undefined && tps <= 0 && <Row label="计时" value="下一轮开始记录" />}
    </Panel>
  )

  const tokenPanel = (
    <Panel icon={<Database className="size-4" />} title="Token 用量" total={exact(usage.total)}>
      {sessionHit !== null && <Row label="缓存命中" value={`${sessionHit}%`} />}
      <Row label="未缓存输入" value={exact(usage.input)} />
      <Row label="缓存读取" value={exact(usage.cacheRead)} />
      {usage.cacheWrite > 0 && <Row label="缓存写入" value={exact(usage.cacheWrite)} />}
      <Row label="输出" value={exact(usage.output)} />
      {turn && turn.total > 0 && (
        <div className="mt-2 border-t border-(--ui-stroke-secondary) pt-2">
          <Row label={busy ? '本轮（进行中）' : '本轮'} value={exact(turn.total)} />
          <Row label="本轮输入 / 输出" value={`${fmt(turn.input)} / ${fmt(turn.output)}`} />
          {turn.cacheRead > 0 && <Row label="本轮缓存读取" value={exact(turn.cacheRead)} />}
        </div>
      )}
    </Panel>
  )

  return (
    <div className="@container w-full" data-slot="zero-usage-line">
      <div className="flex w-full min-w-0 flex-nowrap items-center justify-center gap-x-2 overflow-hidden whitespace-nowrap text-[0.75rem] leading-5 text-(--ui-text-tertiary) tabular-nums">
        <Chip className="@max-[22rem]:hidden" panel={statsPanel}>
          <Gauge aria-hidden className="size-3.5 shrink-0" />
          <span className="truncate">
            {turns} 轮 {steps} 步{tps > 0 ? ` · ${Math.round(tps)} tok/s` : ''}
          </span>
        </Chip>
        <Chip panel={tokenPanel}>
          <Database aria-hidden className="size-3.5 shrink-0" />
          <span className="truncate">
            {fmt(usage.total)} tok{sessionHit === null ? '' : ` · 缓存命中 ${sessionHit}%`}
          </span>
        </Chip>
        {context !== null && (
          <Chip
            className="shrink-0 @max-[30rem]:hidden"
            panelClassName="border-(--ui-stroke-secondary) p-0"
            panel={<ContextUsagePanel breakdown={breakdown} loading={loading} usage={gaugeUsage} />}
          >
            <ContextRing pct={context} />
            <span>{Math.round(context)}%</span>
          </Chip>
        )}
      </div>
    </div>
  )
}
