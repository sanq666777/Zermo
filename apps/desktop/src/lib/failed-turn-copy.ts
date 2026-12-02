/**
 * Failed-turn notices are stored by the backend in English
 * (agent/turn_failure_copy.py) because the stored transcript row and the bot
 * chat registry are identity-bearing data. The desktop translates them at
 * DISPLAY time only, keyed on the stored sentence itself. Nothing here
 * rewrites a row.
 */

import { translateNow } from '@/i18n'

// Keep byte-for-byte in step with agent/turn_failure_copy.py.
const NOTICES: readonly (readonly [string, string])[] = [
  [
    'Your request was not processed. Send it again if you still want me to carry it out.',
    'promptNotices.failedTurnNotProcessed'
  ],
  [
    'This turn did not complete. Some actions may already have run; verify their effects before resending.',
    'promptNotices.failedTurnPartial'
  ],
  [
    'An automated delivery was interrupted and was not run again. Some actions may already have run; verify their effects.',
    'promptNotices.failedTurnAutomationInterrupted'
  ]
]

// A roster preview may cut the stored sentence short; this much of it is
// already unmistakably the notice.
const MIN_TRUNCATED_LENGTH = 24

/** The display copy for a stored failed-turn notice; other text is unchanged.
 *  `allowTruncated` is for roster previews, which may have cut the row short. */
export function localizeFailedTurnNotice(text: string, { allowTruncated = false } = {}): string {
  const value = text.trim()

  if (!value) {
    return text
  }

  for (const [notice, key] of NOTICES) {
    const truncated = allowTruncated && value.length >= MIN_TRUNCATED_LENGTH && notice.startsWith(value)

    if (value === notice || truncated) {
      return translateNow(key)
    }
  }

  return text
}
