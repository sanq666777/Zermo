import { useCallback, useEffect, useRef, useState } from 'react'

import { useStore } from '@nanostores/react'

import { $directorTvOpen } from './state'
import './tv.css'

type State =
  | { kind: 'checking' }
  | { kind: 'not-installed' }
  | { kind: 'installing' }
  | { kind: 'opening' }
  | { kind: 'open' }
  | { kind: 'closing' }
  | { kind: 'error'; message: string; installed: boolean }

const STUDIO_URL = 'http://127.0.0.1:5180/app/'
const CLOSE_ANIMATION_MS = 650

/** The director as a TV set on the Agent page: opening starts the local studio, turning it off
 *  plays the CRT failure and stops the studio. It never opens a second window. */
export function DirectorTv() {
  const open = useStore($directorTvOpen)
  const [state, setState] = useState<State>({ kind: 'checking' })
  const closingTimer = useRef<number | null>(null)
  const bridge = window.hermesDesktop

  const install = useCallback(async () => {
    if (!bridge?.installDirector) {
      setState({ kind: 'error', message: '导演台只在桌面版里能安装。', installed: false })

      return
    }

    setState({ kind: 'installing' })
    const result = await bridge.installDirector()

    if (result.ok) {
      setState({ kind: 'checking' })
    } else {
      setState({ kind: 'error', message: result.error || '安装失败', installed: false })
    }
  }, [bridge])

  useEffect(() => {
    if (!open) {
      return
    }

    let alive = true

    const start = async () => {
      if (!bridge?.openDirector || !bridge.directorStatus) {
        setState({ kind: 'error', message: '导演台只在桌面版里能用。', installed: false })

        return
      }

      setState({ kind: 'checking' })
      const status = await bridge.directorStatus()

      if (!alive) {
        return
      }

      if (status.installing) {
        setState({ kind: 'installing' })

        return
      }

      if (!status.installed) {
        setState({ kind: 'not-installed' })

        return
      }

      setState({ kind: 'opening' })
      const result = await bridge.openDirector()

      if (alive) {
        setState(result.ok ? { kind: 'open' } : { kind: 'error', message: result.error || '打开失败', installed: true })
      }
    }

    void start()

    return () => {
      alive = false
    }
  }, [bridge, open])

  useEffect(
    () => () => {
      if (closingTimer.current !== null) {
        window.clearTimeout(closingTimer.current)
      }
    },
    []
  )

  const turnOn = useCallback(async () => {
    $directorTvOpen.set(true)
  }, [])

  const turnOff = useCallback(async () => {
    // Keep the set mounted through the glitch; only then tell main to stop the studio.
    setState({ kind: 'closing' })

    if (closingTimer.current !== null) {
      window.clearTimeout(closingTimer.current)
    }

    closingTimer.current = window.setTimeout(() => {
      $directorTvOpen.set(false)
      setState({ kind: 'checking' })
      closingTimer.current = null
    }, CLOSE_ANIMATION_MS)

    try {
      const result = await bridge?.closeDirector?.()

      if (result && !result.ok) {
        setState({ kind: 'error', message: result.error || '关闭失败', installed: true })
      }
    } catch {
      setState({ kind: 'error', message: '关闭失败', installed: true })
    }
  }, [bridge])

  // The TV is off (the director is not a persistent surface): show a compact button to turn it on.
  if (!open && state.kind === 'checking') {
    return (
      <section aria-label="导演台" className="director-tv">
        <div className="director-tv-screen director-tv-message">
          <div>
            <div>导演台没开</div>
            <button onClick={() => void turnOn()} type="button">
              打开导演台
            </button>
          </div>
        </div>
      </section>
    )
  }

  if (!open) {
    return null
  }

  const closing = state.kind === 'closing'
  const status =
    state.kind === 'checking'
      ? '正在检查导演台…'
      : state.kind === 'installing'
        ? '正在安装 3D 预演棚…'
        : state.kind === 'opening'
          ? '正在接通导演台…'
          : state.kind === 'closing'
            ? '正在关闭…'
            : state.kind === 'error'
              ? state.message
              : '智能体和你看到的是同一个棚'

  return (
    <section aria-label="导演台" className="director-tv" data-closing={closing ? 'true' : undefined}>
      <div className="director-tv-screen">
        {state.kind === 'open' ? (
          <webview
            className="director-tv-frame"
            src={STUDIO_URL}
            webpreferences="contextIsolation=yes,nodeIntegration=no,sandbox=yes"
          />
        ) : (
          <div className="director-tv-message">
            <div>
              <div>{status}</div>
              {(state.kind === 'not-installed' || (state.kind === 'error' && !state.installed)) && (
                <button onClick={() => void install()} type="button">
                  一键安装
                </button>
              )}
            </div>
          </div>
        )}
      </div>
      <div className="director-tv-bar">
        <span className="director-tv-dot" />
        <span className="director-tv-status">导演台 · {status}</span>
        <button className="director-tv-button" disabled={closing} onClick={() => void turnOff()} type="button">
          关电视
        </button>
      </div>
    </section>
  )
}

/** Re-exported under the old name so the plugin registration stays a single import. */
export const ZeroDirectorPage = DirectorTv
