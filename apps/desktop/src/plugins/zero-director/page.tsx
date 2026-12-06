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

const DESCRIPTION = '本机 3D 预演棚：智能体先摆场景、站位和机位，核对没有穿帮，再出提示词。所有智能体共用这一个棚，你在这里看到的就是它正在预演的画面。'

/**
 * The director's console — its own page, like the publish center.
 *
 * Every agent's director tools drive the same local studio, so there is exactly one screen here.
 * The TV is not a persistent surface: it stays off until 打开导演台 is pressed, and 关电视 stops the
 * studio instead of leaving a hidden backend running. The agent calling the director is silent — no
 * window, no navigation, nothing shown until the user opens this page.
 */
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
    <section aria-label="导演台" className="director-page">
      <header className="director-page-head">
        <div>
          <h1 className="director-page-title">导演台</h1>
          <p className="director-page-desc">{DESCRIPTION}</p>
        </div>
        <div className="director-page-actions">
          {open && (
            <button className="director-tv-button" disabled={closing} onClick={() => void turnOff()} type="button">
              关电视
            </button>
          )}
          {!open && (
            <button className="director-tv-button director-tv-button-primary" onClick={() => void turnOn()} type="button">
              打开导演台
            </button>
          )}
        </div>
      </header>

      <section
        className="director-tv"
        data-closing={closing ? 'true' : undefined}
        data-off={!open ? 'true' : undefined}
      >
        <div className="director-tv-screen">
          {state.kind === 'closing' ? (
            // Keep the set dark through the glitch: the collapse animation plays on the black screen
            // so it reads as a TV tearing out, not a text panel swapping away.
            <div className="director-tv-closing-screen" aria-hidden="true" />
          ) : !open ? (
            <div className="director-tv-message">
              <div>
                <div>导演台没开</div>
                <div className="director-tv-hint">点上面的「打开导演台」接通本机预演棚。</div>
              </div>
            </div>
          ) : state.kind === 'open' ? (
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
        </div>
      </section>
    </section>
  )
}

/** Re-exported under the old name so the plugin registration stays a single import. */
export const ZeroDirectorPage = DirectorTv
