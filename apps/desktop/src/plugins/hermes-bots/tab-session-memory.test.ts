/**
 * The 会话 tab's session memory: a captured session is restored through the
 * official open door on the default profile's socket. When the memory was
 * captured off-profile (the gateway was left on a bot), restore must switch
 * the gateway back to default BEFORE the open — otherwise the remembered
 * session lands on the bot profile's socket and the sidebar stays keyed to
 * the bot (the scope leak the owner saw as test history appearing in 会话
 * and vanishing on a new chat).
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'

type FakeStateGetter = { get: () => string | null; listen: () => () => undefined }

const { focusedStoredSessionId, focusedSessionProfile, newChat, openSession, selectProfile, profileGet } =
  vi.hoisted(() => {
    const state = {
      focusedStoredSessionId: { get: () => null, listen: () => () => undefined } as FakeStateGetter,
      focusedSessionProfile: { get: () => null, listen: () => () => undefined } as FakeStateGetter,
      profile: { get: () => 'default' } as FakeStateGetter
    }

    return {
      focusedStoredSessionId: state.focusedStoredSessionId,
      focusedSessionProfile: state.focusedSessionProfile,
      newChat: vi.fn(),
      openSession: vi.fn(async () => undefined),
      selectProfile: vi.fn(),
      profileGet: state.profile
    }
  })

vi.mock('@hermes/plugin-sdk', () => ({
  host: {
    newChat,
    openSession,
    selectProfile,
    state: {
      focusedStoredSessionId,
      focusedSessionProfile,
      profile: profileGet
    }
  }
}))

vi.mock('./data', () => ({
  $lastRoster: { get: () => [] },
  isDefaultBot: () => false
}))

vi.mock('./recent-session', () => ({
  openBotRecentSession: vi.fn(async () => true),
  openBotSessionById: vi.fn(async () => true)
}))

vi.mock('./roster-actions', () => ({ openRosterBot: vi.fn(async () => true) }))

vi.mock('./canonical-chat', () => ({ resolveExpectHistory: () => true }))

// The captured session lives in a module-private slot; reset the module
// graph per test so each one starts from an empty memory.
async function loadMemory() {
  vi.resetModules()

  return await import('./tab-session-memory')
}

beforeEach(() => {
  vi.clearAllMocks()
  focusedStoredSessionId.get = () => null
  focusedSessionProfile.get = () => null
  profileGet.get = () => 'default'
})

describe('the 会话 tab session memory', () => {
  it('captures a default-profile session', async () => {
    const { captureSessionsTabSession, restoreSessionsTabSession } = await loadMemory()
    focusedStoredSessionId.get = () => 'sess-default'

    captureSessionsTabSession()

    // The switch away cleared the focus; restore re-opens the remembered one.
    focusedStoredSessionId.get = () => null
    await restoreSessionsTabSession()

    expect(openSession).toHaveBeenCalledWith(
      'sess-default',
      expect.objectContaining({ profile: 'default' })
    )
  })

  it('ignores a bot-profile session — 会话 belongs to default', async () => {
    const { captureSessionsTabSession, restoreSessionsTabSession } = await loadMemory()
    focusedStoredSessionId.get = () => 'sess-zero'
    profileGet.get = () => 'zero'

    captureSessionsTabSession()
    await restoreSessionsTabSession()

    expect(openSession).not.toHaveBeenCalled()
    expect(selectProfile).not.toHaveBeenCalled()
  })

  it('restores a remembered default session on the default profile', async () => {
    const { captureSessionsTabSession, restoreSessionsTabSession } = await loadMemory()
    focusedStoredSessionId.get = () => 'sess-default'

    captureSessionsTabSession()

    // The gateway still reads default; the remembered session is already
    // showing after the capture (isShowing short-circuits), so the open
    // must not re-fire.
    await restoreSessionsTabSession()

    expect(selectProfile).not.toHaveBeenCalled()
    expect(openSession).not.toHaveBeenCalled()
  })

  it('lands on the Hermes home page when there is no memory', async () => {
    const { restoreSessionsTabSession } = await loadMemory()

    await restoreSessionsTabSession()

    // Never the newest listed session (often a scheduled-task chat).
    expect(openSession).not.toHaveBeenCalled()
    expect(newChat).toHaveBeenCalledWith('default', {})
  })

  it('returns to the home page when 会话 was left from the home page', async () => {
    const { captureSessionsTabSession, restoreSessionsTabSession } = await loadMemory()
    focusedStoredSessionId.get = () => 'sess-default'
    captureSessionsTabSession()

    // Later the person went back to the home page (no stored session) and
    // switched to ZERO from there: the earlier chat must not come back.
    focusedStoredSessionId.get = () => null
    captureSessionsTabSession()
    await restoreSessionsTabSession()

    expect(openSession).not.toHaveBeenCalled()
    expect(newChat).toHaveBeenCalledWith('default', {})
  })
})
