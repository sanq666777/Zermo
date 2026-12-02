/**
 * The roster's one hard rule for this install: the backend's own `default`
 * profile (Hermes, the profile behind the 会话 tab) is NOT a roster member.
 * It must never surface — not in the visible list, not in the hidden/reveal
 * list — no matter what meta or reveal toggle is in play. Zero leads instead.
 */

import { describe, expect, it } from 'vitest'

import { deriveRosterRows, sortRosterBots } from './roster-pane-derivation'
import type { BotMeta, RosterRow } from './types'

const ROSTER = [
  { connectionId: 'local', name: 'default' },
  { connectionId: 'local', name: 'zero' },
  { connectionId: 'local', name: 'director' }
] as RosterRow[]

function derive(allMeta: Record<string, BotMeta>) {
  const { roster, activityOf, isPinned } = sortRosterBots(ROSTER, allMeta)

  return deriveRosterRows({
    roster,
    allMeta,
    gatewayFilter: 'all',
    query: '',
    activityFilter: 'all',
    rowKindFilter: 'all',
    groupRooms: {},
    gatewayRooms: [],
    gatewayRoomLive: {},
    activeRosterKeys: new Set(),
    gatewayOptions: [],
    activityOf,
    isPinned
  })
}

const names = (rows: RosterRow[]) => rows.map(bot => bot.name)

describe('the roster never lists the backend default profile', () => {
  it.each([
    ['untouched meta', {}],
    ['default explicitly unhidden and pinned', { default: { hidden: false, pinned: true } }],
    ['default explicitly hidden', { default: { hidden: true } }]
  ])('keeps default out of both the visible and hidden lists (%s)', (_label, allMeta) => {
    const out = derive(allMeta as Record<string, BotMeta>)

    expect(names(out.visibleRoster)).not.toContain('default')
    expect(names(out.hiddenBots)).not.toContain('default')
    expect(out.rosterRows.filter(row => row.kind === 'bot').map(row => row.bot.name)).not.toContain('default')
  })

  it('always seats zero first', () => {
    const out = derive({})

    expect(out.rosterRows[0]).toMatchObject({ kind: 'bot', bot: { name: 'zero' } })
  })
})
