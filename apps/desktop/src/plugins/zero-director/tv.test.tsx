import { act, cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { $directorTvOpen } from './state'
import { DirectorTv } from './page'

describe('director console page', () => {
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
    // The CRT collapse plays on the inner TV set, not the page container.
    expect(screen.getByLabelText('导演台').querySelector('.director-tv')?.getAttribute('data-closing')).toBe('true')

    await act(async () => {
      vi.advanceTimersByTime(700)
      await Promise.resolve()
    })

    expect($directorTvOpen.get()).toBe(false)
    // The TV is off but the page stays: the director is not a persistent surface, so a closed TV
    // shows the button to turn it back on.
    expect(screen.getByRole('button', { name: '打开导演台' })).toBeDefined()
  })

  it('shows the open button while the TV is off and lights the studio when pressed', async () => {
    $directorTvOpen.set(false)

    await act(async () => {
      render(<DirectorTv />)
      await Promise.resolve()
    })

    expect(screen.getByRole('button', { name: '打开导演台' })).toBeDefined()
    expect(screen.queryByRole('button', { name: '关电视' })).toBeNull()

    await act(async () => {
      screen.getByRole('button', { name: '打开导演台' }).click()
      await Promise.resolve()
      await Promise.resolve()
    })

    expect($directorTvOpen.get()).toBe(true)
    expect(window.hermesDesktop?.openDirector).toHaveBeenCalledTimes(1)
  })
})
