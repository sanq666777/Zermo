import { useStore } from '@nanostores/react'
import { type ReactElement, useEffect } from 'react'

import { VersionHero } from '@/components/update-status'
import { VersionDetails } from '@/components/version-details'
import { $desktopVersion, refreshDesktopVersion } from '@/store/updates'

import { OfficialSyncSection } from './official-sync-section'
import { SettingsContent } from './primitives'
import { UninstallSection } from './uninstall-section'
import { useSettingDeepLink } from './use-setting-deep-link'

interface AboutSettingsProps {
  subpage?: string
}

export function AboutSettings({ subpage }: AboutSettingsProps = {}): ReactElement {
  useSettingDeepLink('about', page => subpage === undefined || page === subpage)

  if (subpage === 'uninstall') {
    return (
      <SettingsContent>
        <UninstallSection />
      </SettingsContent>
    )
  }

  return <AppUpdatesSettings includeUninstall={subpage === undefined} />
}

interface AppUpdatesSettingsProps {
  includeUninstall: boolean
}

function AppUpdatesSettings({ includeUninstall }: AppUpdatesSettingsProps): ReactElement {
  const version = useStore($desktopVersion)

  // Refresh the running version when About opens.
  useEffect((): void => {
    void refreshDesktopVersion()
  }, [])

  return (
    <SettingsContent>
      <VersionHero version={version} />
      <div className="mx-auto mt-4 w-full max-w-2xl">
        {version && <VersionDetails version={version} />}
        <OfficialSyncSection />
        {includeUninstall && <UninstallSection />}
      </div>
    </SettingsContent>
  )
}
