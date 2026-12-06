import { $fleetRoster } from '@/store/fleet-roster'
import { $lastViewedAgent, agentPageHref, pickLandingAgent } from '@/app/agent-settings/landing'

import { $directorTvOpen } from './state'

/** Navigate to the Agent page that hosts the TV and light the embedded TV in one step: the palette
 *  action uses this so a command-palette 导演台 press lands on the page with the TV already on. */
export function openDirectorTv(navigate?: (path: string) => void) {
  const roster = $fleetRoster.get()
  const agent = pickLandingAgent(roster?.agents ?? [], $lastViewedAgent.get(), () => false)
  const href = agent ? agentPageHref(agent) : '/settings?agentProfile=default'

  if (navigate) {
    navigate(href)
  }

  $directorTvOpen.set(true)
}

/** The Agent page that hosts the TV. Clicking the rail's 导演台 row lands here; the TV itself stays
 *  off until its 打开导演台 button is pressed (the director is not a persistent surface). */
export function directorAgentPageHref() {
  const agent = $fleetRoster.get()?.agents.find(agent => agent.profile === 'zero')

  const href = agent
    ? agentPageHref({ connectionId: agent.connectionId ?? null, profile: 'zero' })
    : '/settings?agentProfile=default'

  return href
}
