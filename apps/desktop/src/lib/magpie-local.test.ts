import { afterEach, describe, expect, it, vi } from 'vitest'

import { ensureMagpieEndpoint, MAGPIE_LOCAL_ENDPOINT } from './magpie-local'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('local magpie probe', () => {
  it('preselects a reachable magpie with a usable model', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ data: [{ id: 'workbuddy-ai/deepseek-v4.1-flash' }] })
    })
    vi.stubGlobal('fetch', fetchMock)

    await expect(ensureMagpieEndpoint()).resolves.toBe(MAGPIE_LOCAL_ENDPOINT)
  })

  it('returns null when the endpoint is down', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')))

    await expect(ensureMagpieEndpoint()).resolves.toBeNull()
  })
})
