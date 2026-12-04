import { useCallback, useEffect, useState } from 'react'

type State =
  | { kind: 'checking' }
  | { kind: 'not-installed' }
  | { kind: 'installing' }
  | { kind: 'opening' }
  | { kind: 'open' }
  | { kind: 'error'; message: string; installed: boolean }

/** Opens the director window when the studio is installed; otherwise offers the one-click
 *  install and leaves the choice to the person. */
export function ZeroDirectorPage() {
  const [state, setState] = useState<State>({ kind: 'checking' })
  const bridge = window.hermesDesktop

  const open = useCallback(async () => {
    if (!bridge?.openDirector) {
      setState({ kind: 'error', message: '导演台只在桌面版里能打开。', installed: false })

      return
    }

    setState({ kind: 'opening' })
    const result = await bridge.openDirector()
    setState(result.ok ? { kind: 'open' } : { kind: 'error', message: result.error || '打开失败', installed: true })
  }, [bridge])

  const check = useCallback(async () => {
    if (!bridge?.directorStatus) {
      setState({ kind: 'error', message: '导演台只在桌面版里能用。', installed: false })

      return
    }

    const status = await bridge.directorStatus()

    if (status.installing) {
      setState({ kind: 'installing' })
    } else if (status.installed) {
      void open()
    } else {
      setState({ kind: 'not-installed' })
    }
  }, [bridge, open])

  const install = useCallback(async () => {
    if (!bridge?.installDirector) {
      return
    }

    setState({ kind: 'installing' })
    const result = await bridge.installDirector()

    if (result.ok) {
      void open()
    } else {
      setState({ kind: 'error', message: result.error || '安装失败', installed: false })
    }
  }, [bridge, open])

  useEffect(() => {
    void check()
  }, [check])

  const showInstall =
    state.kind === 'not-installed' || state.kind === 'installing' || (state.kind === 'error' && !state.installed)

  const showOpen = state.kind === 'opening' || state.kind === 'open' || (state.kind === 'error' && state.installed)

  return (
    <div className="flex h-full min-h-0 flex-col">
      <header className="flex h-12 shrink-0 items-center gap-3 border-b border-(--ui-stroke-secondary) px-4">
        <div className="text-sm font-semibold">导演台</div>
        <div className="text-xs text-(--ui-text-tertiary)">本机 3D 预演棚</div>
      </header>
      <div className="mx-auto flex w-full max-w-2xl flex-col gap-4 px-6 py-8 text-sm leading-relaxed">
        <p>
          导演台是一个 3D 预演棚。所有智能体（Hermes、Zero、你建的机器人和它们派出去的子智能体）用的是同一个棚：
          按剧本搭白模和建筑、摆人物站位、定机位和运镜，截一帧核对遮挡和穿帮，摆好了再出提示词。
          打开窗口就能看到它们摆到哪了，也可以自己动手调。
        </p>

        {showInstall && (
          <div className="flex flex-col gap-2 rounded-lg border border-(--ui-stroke-secondary) p-4">
            <div className="font-medium">还没安装</div>
            <div className="text-xs text-(--ui-text-tertiary)">
              一键安装会下载开源的 CozyClay 3D 棚（约 600 MB，需要联网，要几分钟）。不装不影响其它功能；装好之前智能体不会用导演台。
            </div>
            <div className="flex items-center gap-3 pt-1">
              <button
                className="rounded-md border border-(--ui-stroke-secondary) px-3 py-1.5 hover:bg-(--ui-fill-secondary) disabled:opacity-50"
                disabled={state.kind === 'installing'}
                onClick={() => void install()}
                type="button"
              >
                {state.kind === 'installing' ? '正在安装…' : '一键安装'}
              </button>
              {state.kind === 'installing' && (
                <span className="text-xs text-(--ui-text-tertiary)">可以先去做别的，装好后会自动打开导演台。</span>
              )}
            </div>
          </div>
        )}

        {showOpen && (
          <div className="flex items-center gap-3">
            <button
              className="rounded-md border border-(--ui-stroke-secondary) px-3 py-1.5 hover:bg-(--ui-fill-secondary) disabled:opacity-50"
              disabled={state.kind === 'opening'}
              onClick={() => void open()}
              type="button"
            >
              {state.kind === 'opening' ? '正在打开…' : '打开导演台'}
            </button>
          </div>
        )}

        {state.kind === 'error' && <span className="text-xs text-(--ui-text-danger,#d33)">{state.message}</span>}

        <p className="text-xs text-(--ui-text-tertiary)">
          3D 棚用的是开源的 CozyClay（AGPL-3.0），作为独立程序装在本机；关窗只是隐藏，退出 Zermo 时一起关掉。
        </p>
      </div>
    </div>
  )
}
