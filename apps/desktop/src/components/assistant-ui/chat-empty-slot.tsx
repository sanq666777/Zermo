import type { FC, ReactNode } from 'react'
import { useLayoutEffect, useMemo, useRef, useState } from 'react'

import { useContributions } from '@/contrib'
import { ContribBoundary, ContribRender } from '@/contrib/react/boundary'
import { CHAT_EMPTY_AREA, type ChatEmptyContribution } from '@/lib/chat-empty'

/**
 * The empty transcript's contributed slot. Mounts every registration and lets
 * each decide — it renders the session's empty state, or nothing at all if the
 * session isn't one it owns.
 *
 * Deliberately a mount rather than a claim the transcript resolves up front:
 * whether a session has an empty state depends on data the plugin loads on its
 * own clock (a bot chat's roster lands after the transcript), and only a
 * mounted component can subscribe and appear when it arrives.
 *
 * That same asynchrony is why the slot cannot mount only the first
 * registration. Ownership is per session and is not known until each has
 * loaded, so first-wins would let a plugin that DECLINES a session suppress the
 * one that owns it, permanently and silently, purely on registration order.
 * Mounting all of them means disjoint owners each work; two claiming the same
 * session render both, which is a visible conflict rather than a silent drop.
 *
 * A session nobody claims (a profile-switch draft is not any plugin's chat)
 * would otherwise paint nothing. The core fallback stands in until one of the
 * mounted contributors paints: whether anything painted is only knowable after
 * mount, so the check runs in a layout effect — by then a claim is already on
 * screen and the fallback never outranks it.
 */
const ChatEmptyEntry: FC<{ id: string; render: ChatEmptyContribution['render']; sessionId: string }> = ({
  id,
  render,
  sessionId
}) => {
  // Stable component identity: ContribRender mounts this AS a component, so a
  // fresh closure per render would remount the empty state on every tick.
  const renderEmpty = useMemo(() => () => render({ sessionId }), [render, sessionId])

  return (
    <ContribBoundary id={id}>
      <ContribRender render={renderEmpty} />
    </ContribBoundary>
  )
}

export const ChatEmptySlot: FC<{ fallback?: ReactNode; sessionId: string }> = ({ fallback, sessionId }) => {
  const contributions = useContributions(CHAT_EMPTY_AREA)
  const slotRef = useRef<HTMLDivElement>(null)
  const [claimed, setClaimed] = useState(false)

  // Whether any contribution painted is only knowable after mount — a bot
  // chat's roster lands after the transcript, and the slot exists precisely so
  // the claim can appear then. The effect re-runs when the roster lands and
  // the mounted contribution re-renders with content.
  useLayoutEffect(() => {
    const slot = slotRef.current

    if (!slot) {
      return
    }

    // A contribution can paint late (its roster lands) or stop painting (the
    // session turns out not to be its chat). Watch the slot itself so the
    // fallback follows what is actually on screen instead of a mount-time check.
    const check = () => setClaimed(Array.from(slot.children).some(child => child.childNodes.length > 0))

    check()

    if (typeof MutationObserver !== 'function') {
      return
    }

    const observer = new MutationObserver(check)
    observer.observe(slot, { childList: true, subtree: true })

    return () => observer.disconnect()
  }, [contributions, sessionId])

  return (
    <>
      {/* Full column width, like the fallback beside it: the lettering inside is
          sized from this width, and a shrink-to-fit box drew it far smaller. */}
      <div className="w-full min-w-0" ref={slotRef}>
        {contributions.map(contribution => {
          const render = (contribution.data as ChatEmptyContribution | undefined)?.render

          return render ? (
            <ChatEmptyEntry id={contribution.id} key={contribution.id} render={render} sessionId={sessionId} />
          ) : null
        })}
      </div>
      {!claimed && fallback}
    </>
  )
}
