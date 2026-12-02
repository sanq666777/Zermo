/**
 * Roster-display hiding: the session-only reveal toggle, the per-row
 * predicates every surface reads, and the selection re-home a hide performs.
 *
 * A leaf by design. Hiding is presentation, so it knows nothing about the
 * rows that render it — the bot row, the roster pane and selection
 * reconciliation all read these and none of them owns the state.
 */

import { atom } from '@hermes/plugin-sdk'

import { $selectedBot } from './bot-state'
import { $botMeta, $lastRoster, botSelectionKey, isDefaultBot } from './data'
import type { BotMetaSnapshot } from './data'
import { botRosterMeta } from './routing'
import type { BotMeta, RosterRow } from './types'

// ── Zero is the roster's default-opened bot ──────────────────────────────────
// This install ships two profiles: `default` (Hermes, the backend's own
// primary profile behind the 会话 tab) and `zero`. The owner's roster is
// one bot, Zero, so Zero leads the roster, pins the top, and is what a fresh
// launch seats as the selection. The `default` profile itself stays — it is
// still the Hermes that owns the 会话 tab — but it no longer takes a roster row.
//
// Pinned and hidden are separate knobs, so the two policies below are the
// roster-display surface for that one owner preference: Zero pinned, and the
// default profile's row hidden. A row the person hides or unpins themselves
// always wins over the built-in default.
const ZERO_PROFILE = 'zero'

/** Is this roster row this install's Zero (the local profile, not a remote
 *  twin of it)? */
export function isZeroBot(bot: RosterRow): boolean {
  return String(bot?.name || '').trim().toLowerCase() === ZERO_PROFILE && !bot?.remoteSource
}

/** A session-only view toggle: reveal hidden bots (dimmed) in the roster. */
export const $showHiddenBots = atom(false)

/** An explicit Hide Bot write (persisted meta, not the built-in default). */
export function isBotHidden(bot: RosterRow, metaByName: BotMetaSnapshot) {
  return Boolean(botRosterMeta(bot, metaByName)?.hidden)
}

/** An explicit Pin To Top write (persisted meta, not the built-in default). */
export function isBotPinned(bot: RosterRow, metaByName: BotMetaSnapshot) {
  return Boolean(botRosterMeta(bot, metaByName)?.pinned)
}

/** The backend's own `default` profile — Hermes behind the 会话 tab — is not a
 *  roster member and never a roster selection. Zero, the local `zero` profile,
 *  is. */
export function isBackendDefaultRow(bot: RosterRow): boolean {
  return isDefaultBot(bot) && !isZeroBot(bot)
}

/** The single-meta shape `ensureBotMetadata` hands a menu handler. Zero can
 *  never be hidden; the backend default is always hidden; anyone else hides
 *  only by an explicit flag. */
export function isHiddenMeta(bot: RosterRow, meta: BotMeta | null | undefined): boolean {
  if (isZeroBot(bot)) {
    return false
  }

  if (meta?.hidden) {
    return true
  }

  return isBackendDefaultRow(bot)
}

/** The single-meta shape `ensureBotMetadata` hands a menu handler. Zero pins
 *  by default unless the person explicitly unpinned it; every other bot needs
 *  an explicit pin. */
export function isPinnedMeta(bot: RosterRow, meta: BotMeta | null | undefined): boolean {
  if (isZeroBot(bot)) {
    // The meta flag is written only by an explicit unpin, so an absent
    // record means the built-in pin is still in force.
    return meta?.pinned !== false
  }

  return Boolean(meta?.pinned)
}

/** Does the row take a roster row? Zero always does; the backend's own
 *  default profile (Hermes behind the 会话 tab) does not. An explicit Hide Bot
 *  from the person always hides the row. */
export function isBotHiddenByDefault(bot: RosterRow, metaByName: BotMetaSnapshot): boolean {
  return isHiddenMeta(bot, botRosterMeta(bot, metaByName))
}

/** Is the row pinned to the top? Zero pins by default unless the person
 *  explicitly unpinned it; every other bot needs an explicit pin. */
export function isBotPinnedByDefault(bot: RosterRow, metaByName: BotMetaSnapshot): boolean {
  return isPinnedMeta(bot, botRosterMeta(bot, metaByName))
}

/** Hiding the selected bot re-homes the selection to the next visible owner. */
export function fallbackSelectionAfterHide(name: string) {
  if ($selectedBot.get() !== name) {
    return
  }

  const meta = $botMeta.get()
  const visible = $lastRoster.get().filter(bot => botSelectionKey(bot) !== name && !isBotHiddenByDefault(bot, meta))

  if (visible.length) {
    // Zero is the roster's default bot: fall back to it before any other row.
    const first = visible.find(isZeroBot) || visible[0]

    $selectedBot.set(botSelectionKey(first))

    return
  }

  const defaultBot = $lastRoster.get().find(bot => isDefaultBot(bot) && !isBotHiddenByDefault(bot, meta))

  if (defaultBot && botSelectionKey(defaultBot) !== name) {
    $selectedBot.set(botSelectionKey(defaultBot))
  } else if (!$lastRoster.get().some(isDefaultBot)) {
    // Legacy sole-local rosters can transiently omit the default row. Keep the
    // historic fallback rather than leaving Routines attached to a hidden bot.
    $selectedBot.set('default')
  }
}
