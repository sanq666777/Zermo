import type { ComponentProps } from 'react'

import { DesktopInstallOverlay } from '@/components/desktop-install-overlay'
import { DesktopOnboardingOverlay } from '@/components/onboarding'
import { OnboardingEnd } from '@/components/onboarding/onboarding-end'
import { isAuxiliaryWindow } from '@/store/windows'

type MainWindowOverlaysProps = Pick<
  ComponentProps<typeof DesktopOnboardingOverlay>,
  'enabled' | 'profile' | 'requestGateway' | 'onCompleted'
>  & { onSelectModel?: (...args: never[]) => unknown }

/** App-level prompts stay available even when the user hides all shell chrome. */
export function MainWindowOverlays({
  enabled,
  profile,
  requestGateway,
  onCompleted
}: MainWindowOverlaysProps) {
  if (isAuxiliaryWindow()) {
    return null
  }

  return (
    <>
      <DesktopInstallOverlay />
      <DesktopOnboardingOverlay
        enabled={enabled}
        onCompleted={onCompleted}
        profile={profile}
        requestGateway={requestGateway}
      />
      <OnboardingEnd />
      {/* Zero fork: no shared-metrics consent and no free-tier sign-in. */}
    </>
  )
}
