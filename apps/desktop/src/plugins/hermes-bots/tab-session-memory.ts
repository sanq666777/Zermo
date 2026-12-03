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
import { $lastRoster, isDefaultBot } from './data'
import { openBotRecentSession, openBotSessionById } from './recent-session'
import { openRosterBot } from './roster-actions'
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
  }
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

/** Re-open the ZERO tab's remembered bot session, or fall back to Zero's
 *  recent conversation when there is no memory yet. */
export async function restoreZeroTabSession(zero: RosterRow): Promise<boolean> {
  const memory = zeroTabSession

  const bot = memory
    ? $lastRoster.get().find(row => !row.remoteSource && String(row.name).toLowerCase() === memory.profile)
    : undefined

  if (memory && bot && !isShowing(memory.sessionId)) {
    return openBotSessionById(bot, memory.sessionId, { intent: 'in-place', expectHistory: rememberedHasHistory(bot, memory.sessionId) })
  }

  if (memory && bot) {
    return true
  }

  return openBotRecentSession(zero)
}

/** Cold start with the ZERO tab restored active: once the gateway can answer,
 *  the center must show Zero's chat instead of the session 会话 was left on.
 *  Uses the remembered bot session when there is one; on a first start it
 *  opens Zero's own chat. */
export async function restoreZeroTabOnStartup(zero: RosterRow): Promise<boolean> {
  const memory = zeroTabSession

  const bot = memory
    ? $lastRoster.get().find(row => !row.remoteSource && String(row.name).toLowerCase() === memory.profile)
    : undefined

  if (memory && bot && !isShowing(memory.sessionId)) {
    return openBotSessionById(bot, memory.sessionId, { intent: 'in-place', expectHistory: rememberedHasHistory(bot, memory.sessionId) })
  }

  return openRosterBot(zero)
}

/** The 会话 profile's newest listed session, used when the tab has no memory
 *  yet. The backend `default` row is not a roster row, but it is still in the
 *  raw roster the pane hands down. */
export function defaultProfileRecentSessionId(): string | null {
  const row = $lastRoster.get().find(bot => !bot.remoteSource && isDefaultBot(bot))
  const id = String(row?.last_session?.id || '').trim()

  return id || null
}
