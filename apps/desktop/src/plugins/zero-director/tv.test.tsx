import { act, cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { $directorTvOpen } from './state'
import { DirectorTv } from './page'

describe('director TV', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    $directorTvOpen.set(true)
    window.hermesDesktop = {
      closeDirector: vi.fn().mockResolvedValue({ ok: true }),
      directorStatus: vi.fn().mockResolvedValue({ ok: true, installed: true }),
      openDirector: vi.fn().mockResolvedValue({ ok: true })
    } as unknown as typeof window.hermesDesktop
  })

  afterEach(() => {
    cleanup()
    $directorTvOpen.set(false)
    vi.useRealTimers()
  })

  it('starts the studio when opened and stops it after the CRT collapse', async () => {
    await act(async () => {
      render(<DirectorTv />)
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(window.hermesDesktop?.openDirector).toHaveBeenCalledTimes(1)
    expect(screen.getByLabelText('导演台')).toBeDefined()

    await act(async () => {
      screen.getByRole('button', { name: '关电视' }).click()
      await Promise.resolve()
    })

    expect(window.hermesDesktop?.closeDirector).toHaveBeenCalledTimes(1)
    expect(screen.getByLabelText('导演台').getAttribute('data-closing')).toBe('true')

    await act(async () => {
      vi.advanceTimersByTime(700)
      await Promise.resolve()
    })

    expect($directorTvOpen.get()).toBe(false)
    expect(screen.queryByLabelText('导演台')).toBeNull()
  })
})
