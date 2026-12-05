import { useEffect } from 'react'

import {
  markColdBootRecovered,
  refreshFleetRoster,
  shouldRecoverColdBootRoster
} from '@/store/fleet-roster'
import { $gatewayState } from '@/store/session'

/**
 * Keep the fleet roster fresh for the profile rail while more than one
 * gateway is registered: pull on mount, focus and visibility, and after a
 * registry change. No timer and no forced dial on gateway open — the
 * multi-connection contract rules out periodic fleet polling, and a forced
 * enumeration dials every gateway with a 10-30s deadline on a dead source,
 * which made ordinary clicks wait. The health check still forces a refresh
 * when the person explicitly asks for it.
 */
export function useFleetRoster(enabled: boolean): void {
  useEffect(() => {
    if (!enabled) {
      return
    }

    void refreshFleetRoster()

    const onFocus = () => void refreshFleetRoster()

    const onVisibility = () => {
      if (document.visibilityState === 'visible') {
        void refreshFleetRoster()
      }
    }

    window.addEventListener('focus', onFocus)
    document.addEventListener('visibilitychange', onVisibility)
    // A registry/gateway change used to force a fresh dial of every machine.
    // Those events fire while the window is already doing the work the user
    // clicked for. Keep exactly one cold-boot repair: the first open after a
    // lost local roster race, then respect the cooldown. The gateway health
    // check can still force a dial when the person explicitly asks.
    const offRegistry = window.hermesDesktop?.connections?.onChanged?.(() => void refreshFleetRoster())
    let wasOpen = $gatewayState.get() === 'open'

    const offGateway = $gatewayState.listen(state => {
      const open = state === 'open'

      if (open && !wasOpen && shouldRecoverColdBootRoster()) {
        markColdBootRecovered()
        void refreshFleetRoster({ force: true })
      }

      wasOpen = open
    })

    return () => {
      window.removeEventListener('focus', onFocus)
      document.removeEventListener('visibilitychange', onVisibility)
      offRegistry?.()
      offGateway()
    }
  }, [enabled])
}
