import { useCallback, useEffect, useState } from 'react'

type State = { kind: 'idle' } | { kind: 'opening' } | { kind: 'open' } | { kind: 'error'; message: string }

/** Opens the director window on arrival; the page stays as the place to bring it back. */
export function ZeroDirectorPage() {
  const [state, setState] = useState<State>({ kind: 'idle' })

  const open = useCallback(async () => {
    const bridge = window.hermesDesktop?.openDirector

    if (!bridge) {
      setState({ kind: 'error', message: '导演台只在桌面版里能打开。' })

      return
    }

    setState({ kind: 'opening' })
    const result = await bridge()
    setState(result.ok ? { kind: 'open' } : { kind: 'error', message: result.error || '打开失败' })
  }, [])

  useEffect(() => {
    void open()
  }, [open])

  return (
    <div className="flex h-full min-h-0 flex-col">
      <header className="flex h-12 shrink-0 items-center gap-3 border-b border-(--ui-stroke-secondary) px-4">
        <div className="text-sm font-semibold">导演台</div>
        <div className="text-xs text-(--ui-text-tertiary)">本机 3D 预演棚</div>
      </header>
      <div className="mx-auto flex w-full max-w-2xl flex-col gap-4 px-6 py-8 text-sm leading-relaxed">
        <p>
          导演台在单独的窗口里。所有智能体（Hermes、Zero、你建的机器人和它们派出去的子智能体）用的是同一个棚：
          按剧本搭白模和建筑、摆人物站位、定机位和运镜，截一帧核对遮挡和穿帮，摆好了再出提示词。
          你随时打开窗口，就能看到它们摆到哪了，也可以自己动手调。
        </p>
        <div className="flex items-center gap-3">
          <button
            className="rounded-md border border-(--ui-stroke-secondary) px-3 py-1.5 hover:bg-(--ui-fill-secondary) disabled:opacity-50"
            disabled={state.kind === 'opening'}
            onClick={() => void open()}
            type="button"
          >
            {state.kind === 'opening' ? '正在打开…' : '打开导演台'}
          </button>
          {state.kind === 'opening' && (
            <span className="text-xs text-(--ui-text-tertiary)">第一次打开要先装好 3D 棚，可能要几分钟。</span>
          )}
          {state.kind === 'error' && <span className="text-xs text-(--ui-text-danger,#d33)">{state.message}</span>}
        </div>
        <p className="text-xs text-(--ui-text-tertiary)">
          3D 棚用的是开源的 CozyClay（AGPL-3.0），作为独立程序装在本机，关窗只是隐藏，退出 Zermo 时一起关掉。
        </p>
      </div>
    </div>
  )
}
