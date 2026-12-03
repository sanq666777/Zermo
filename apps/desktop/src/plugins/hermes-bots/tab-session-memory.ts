/**
 * Per-tab session memory for the two top-level tabs: 会话 (the ordinary
 * sessions workspace, Hermes's chats) and ZERO (the bots sidebar).
 *
 * Switching to ZERO used to leave the 会话 workspace sitting on Zero's chat,
 * and coming back to 会话 never returned to the conversation the person was
 * reading. Each tab now remembers the session that was open when it was left
 * and restores it on the next user switch. Presentation only: a restore is an
 * ordinary open, never a new identity preference.
 */

import { host } from '@hermes/plugin-sdk'

import { resolveExpectHistory } from './canonical-chat'
import { $lastRoster, isDefaultBot, newBotSession } from './data'
import { openBotSessionById } from './recent-session'
import type { RosterRow } from './types'

export interface TabSession {
  profile: string
  sessionId: string
}

let sessionsTabSession: TabSession | null = null
let zeroTabSession: TabSession | null = null

function focusedSnapshot(): TabSession | null {
  const sessionId = String(host.state?.focusedStoredSessionId?.get?.() || '').trim()

  const profile = String(host.state?.focusedSessionProfile?.get?.() || host.state?.profile?.get?.() || '')
    .trim()
    .toLowerCase()

  return sessionId && profile ? { profile, sessionId } : null
}

/** Called as the 会话 tab is being left for ZERO. */
export function captureSessionsTabSession() {
  const snapshot = focusedSnapshot()

  if (snapshot && snapshot.profile === 'default') {
    sessionsTabSession = snapshot
  } else if (!snapshot) {
    // Left from the Hermes home page (a fresh draft, no stored session): the
    // return must land on that home page again, not on a stale earlier chat.
    sessionsTabSession = null
  }
}

/** Called as the ZERO tab is being left for 会话. */
export function captureZeroTabSession() {
  const snapshot = focusedSnapshot()

  if (snapshot && snapshot.profile !== 'default') {
    zeroTabSession = snapshot
  } else if (!snapshot) {
    // Left from a blank new chat: come back to a blank new chat.
    zeroTabSession = null
  }
}

/** Forget the remembered ZERO conversation (it was deleted). */
export function forgetZeroTabSession(sessionId: string) {
  if (zeroTabSession?.sessionId === sessionId) {
    zeroTabSession = null
  }
}

/** The hidden forever "Bot Chat" is not one of Zero's conversations any more:
 *  Zero's chats are ordinary, listed, deletable sessions like Hermes's. */
function isCanonicalChat(bot: RosterRow, sessionId: string): boolean {
  const canonical = bot.canonical_session

  return Boolean(canonical && (canonical.id === sessionId || canonical.resolved_id === sessionId))
}

/** Whether the remembered chat has anything to paint. An EMPTY chat opened as
 *  "has history" waits for a transcript that never comes and only gives up at
 *  the hydration timeout (a minute of "still connecting"). Use the roster's
 *  own count for that session; unknown stays "has history", as before. */
function rememberedHasHistory(bot: RosterRow, sessionId: string): boolean {
  const recent = bot.last_session

  if (recent && String(recent.id ?? '') === sessionId) {
    return resolveExpectHistory(recent)
  }

  const canonical = bot.canonical_session

  if (canonical && (String(canonical.id ?? '') === sessionId || String(canonical.resolved_id ?? '') === sessionId)) {
    // The canonical row carries no count; an empty preview means nothing was said yet.
    return Boolean(String(canonical.preview ?? '').trim())
  }

  return true
}

function isShowing(sessionId: string): boolean {
  return String(host.state?.focusedStoredSessionId?.get?.() || '').trim() === sessionId
}

/** Re-open the 会话 tab's remembered session. With no memory (it was left on
 *  the home page, or this is the first switch), open Hermes's home page.
 *
 *  The remembered session may have been captured while a bot profile was the
 *  live gateway, so the open must run on the default profile's socket: switch
 *  the gateway back through the official door when it is not already there. */
export async function restoreSessionsTabSession(): Promise<void> {
  if (typeof host.openSession !== 'function') {
    return
  }

  const memory = sessionsTabSession

  // No conversation was open when 会话 was left: land on Hermes's home page.
  // Falling back to the newest listed session used to drop the person into
  // whatever ran last — usually a scheduled-task chat that refuses messages.
  if (!memory) {
    if (typeof host.newChat === 'function') {
      host.newChat('default', {})
    }

    return
  }

  const target = memory.sessionId

  if (isShowing(target)) {
    return
  }

  const profile = memory.profile || 'default'

  if (profile !== 'default' && typeof host.selectProfile === 'function') {
    host.selectProfile('default')
  }

  try {
    await host.openSession(target, {
      profile,
      awaitHydration: true,
      forceResume: true
    })
  } catch {
    /* the session is gone — leave whatever the sessions workspace shows */
  }
}

/** Entering ZERO: back to the conversation that was open when ZERO was left,
 *  or a blank new Zero chat when there is none. Zero no longer has one fixed
 *  main chat; every conversation is an ordinary session in its history list. */
export async function restoreZeroTabSession(zero: RosterRow): Promise<boolean> {
  const memory = zeroTabSession

  const bot = memory
    ? $lastRoster.get().find(row => !row.remoteSource && String(row.name).toLowerCase() === memory.profile)
    : undefined

  if (memory && bot && !isCanonicalChat(bot, memory.sessionId)) {
    if (isShowing(memory.sessionId)) {
      return true
    }

    return openBotSessionById(bot, memory.sessionId, {
      intent: 'in-place',
      expectHistory: rememberedHasHistory(bot, memory.sessionId)
    })
  }

  zeroTabSession = null
  // A draft, like Hermes's new chat: no stored session exists until the first
  // message. The tab-based bot chat created an empty session row on every entry,
  // which piled up as "Untitled session" rows in the sidebar.
  newBotSession(zero)

  return true
}

/** Cold start with the ZERO tab active: same rule as a user entry. */
export async function restoreZeroTabOnStartup(zero: RosterRow): Promise<boolean> {
  return restoreZeroTabSession(zero)
}

/** The 会话 profile's newest listed session, used when the tab has no memory
 *  yet. The backend `default` row is not a roster row, but it is still in the
 *  raw roster the pane hands down. */
export function defaultProfileRecentSessionId(): string | null {
  const row = $lastRoster.get().find(bot => !bot.remoteSource && isDefaultBot(bot))
  const id = String(row?.last_session?.id || '').trim()

  return id || null
}
