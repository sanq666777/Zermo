import type { CSSProperties } from 'react'

import { cn } from '@/lib/utils'

/**
 * The oversized display lettering of an empty chat — the Collapse face that
 * writes "HERMES AGENT" across a fresh draft, and a bot's name across its own
 * empty chat.
 *
 * The doubled children are load-bearing, not a typo: `.fit-text` sizes the
 * visible span from a container query and needs the `aria-hidden` twin laid
 * out beside it as the width reference. Anything that renders this lettering
 * comes through here rather than restating that structure.
 */
/** Length of the home page's wordmark ("HERMES AGENT"), the size every name matches. */
const HOME_WORDMARK_LENGTH = 12

export function Wordmark({
  className,
  fitMin = '2.75rem',
  text,
  width
}: {
  className?: string
  /** Floor for the fitted font size, as a CSS length. */
  fitMin?: string
  text: string
  /** How much of the column the lettering spans. `.fit-text` sizes to fill
   *  this, so a short word set at full width comes out enormous — a name gets
   *  less room than a twelve-character wordmark. */
  width?: string
}) {
  // Default: the same letter size as the home page's "HERMES AGENT". The
  // lettering is fitted to its width, so a short name given the full column
  // came out several times larger — and the empty states that drew it with and
  // without a full-width parent disagreed, so switching to ZERO flashed huge
  // lettering before settling small. Scale the width by length instead.
  const span = Math.min(1, Math.max(text.trim().length, 1) / HOME_WORDMARK_LENGTH)
  const resolvedWidth = width ?? `calc((100% - 1rem) * ${span.toFixed(4)})`

  return (
    <p
      aria-label={text}
      className={cn(
        'wordmark fit-text mx-auto text-midground dark:text-foreground/90',
        className
      )}
      style={{ '--fit-min': fitMin, width: resolvedWidth } as CSSProperties}
    >
      <span>
        <span>{text}</span>
      </span>
      <span aria-hidden="true">{text}</span>
    </p>
  )
}
