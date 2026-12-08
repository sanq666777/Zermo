import { type ReactElement, useCallback, useContext, useEffect, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Loader2, RefreshCw } from '@/lib/icons'
import { cn } from '@/lib/utils'
import { usePortalShell } from '@/store/shell-variant'

import { SectionHeading, SettingsBreadcrumbContext } from './primitives'
import { SettingsCard, SettingsGroup } from './settings-card'

type Status = Awaited<ReturnType<NonNullable<NonNullable<Window['hermesDesktop']>['zermoOfficial']>['check']>>

/** Zermo: merge the official Hermes Agent into this install without losing Zermo's own changes.
 *  Check = read-only fetch of official main; Update = zermo/sync-official.ps1 -Build -Relaunch in
 *  its own window (side-branch merge, stop on conflicts, otherwise build, install and reopen). */
export function OfficialSyncSection(): ReactElement | null {
  const hasBreadcrumb = useContext(SettingsBreadcrumbContext)
  const redesign = usePortalShell()
  const bridge = window.hermesDesktop?.zermoOfficial
  const [status, setStatus] = useState<null | Status>(null)
  const [checking, setChecking] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [started, setStarted] = useState(false)
  const [error, setError] = useState<null | string>(null)

  const check = useCallback(async () => {
    if (!bridge) {
      return
    }

    setChecking(true)
    setError(null)

    try {
      setStatus(await bridge.check())
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setChecking(false)
    }
  }, [bridge])

  useEffect(() => {
    void check()
  }, [check])

  if (!bridge || status?.available === false) {
    return null
  }

  async function update() {
    setError(null)
    const result = await bridge!.update()

    if (result.ok) {
      setStarted(true)
      setConfirming(false)
    } else {
      setError(result.error ?? '没能启动更新。')
    }
  }

  const behind = status?.behind ?? 0
  const failed = status?.ok === false ? status.error : null

  let summary: string

  if (checking && !status) {
    summary = '正在检查官方 Hermes Agent 有没有新提交……'
  } else if (failed) {
    summary = `检查失败：${failed}`
  } else if (behind > 0) {
    summary = `官方 Hermes Agent 有 ${behind} 个新提交还没合进来。`
  } else {
    summary = '已经和官方同步，没有新提交。'
  }

  return (
    <SettingsGroup title="官方更新">
      <SettingsCard classicClassName={cn('mx-auto w-full max-w-2xl', !hasBreadcrumb && 'mt-8')}>
        {!redesign && <SectionHeading icon={RefreshCw} page title="官方更新" />}
        <div className={cn(redesign ? 'global-settings-card-body' : 'rounded-xl border border-border/60 px-4 py-3')}>
          {status?.officialVersion && (
            <p className="mb-1 text-sm">
              官方最新版本 <span className="font-medium">v{status.officialVersion}</span>
              {status.localVersion && <span className="text-muted-foreground"> · 你现在是 v{status.localVersion}</span>}
            </p>
          )}
          <p className="text-sm font-medium">{summary}</p>
          {status?.officialSha && (
            <p className="mt-1 font-mono text-[0.68rem] text-muted-foreground/70">
              官方 {status.officialSha.slice(0, 10)} · 本机 {status.currentSha?.slice(0, 10)}
            </p>
          )}
          {started ? (
            <p className="mt-2 text-xs text-muted-foreground">
              已在单独的窗口里开始合并和构建。装新版时 Zermo 会自动关闭，装好后自动重新打开；遇到冲突会在那个窗口里停下，现在用的应用不受影响。
            </p>
          ) : confirming ? (
            <div className="mt-2">
              <p className="text-xs text-muted-foreground">
                会在单独的窗口里把官方的新提交合进来，你自己的改动不会被覆盖：官方和你改了同一处时会停下来，等处理好再继续。合并成功后会重新构建，期间可以照常使用；装新版时 Zermo 会关闭几分钟，装好后自动重新打开。
              </p>
              <div className="mt-3 flex flex-wrap items-center gap-3">
                <Button onClick={(): void => void update()} size="sm">
                  开始更新
                </Button>
                <Button onClick={(): void => setConfirming(false)} size="sm" variant="text">
                  取消
                </Button>
              </div>
            </div>
          ) : (
            <div className="mt-3 flex flex-wrap items-center gap-3">
              {behind > 0 && !failed && (
                <Button onClick={(): void => setConfirming(true)} size="sm">
                  更新
                </Button>
              )}
              <Button disabled={checking} onClick={(): void => void check()} size="sm" variant="outline">
                {checking && <Loader2 className="size-3 animate-spin" />}
                {checking ? '检查中' : '重新检查'}
              </Button>
            </div>
          )}
          {error && <p className="mt-2 text-xs text-destructive">{error}</p>}
        </div>
      </SettingsCard>
    </SettingsGroup>
  )
}
