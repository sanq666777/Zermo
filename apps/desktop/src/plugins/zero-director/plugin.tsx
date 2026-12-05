/**
 * Zero director's console — a TV set embedded in the Agent page's lower area.
 *
 * The studio runs locally (one per computer) and every agent's director tools drive that same
 * page. The left-rail entry and palette action open the Agent page and turn the TV on; turning it
 * off stops the studio instead of leaving a hidden window and backend running.
 */

import {
  type HermesPlugin,
  host,
  PALETTE_AREA,
  type PaletteContribution,
  ROUTES_AREA,
  type RouteContribution,
  SIDEBAR_NAV_AREA,
  type SidebarNavContribution
} from '@hermes/plugin-sdk'

import { $lastViewedAgent, agentPageHref, pickLandingAgent } from '@/app/agent-settings/landing'
import { $fleetRoster } from '@/store/fleet-roster'

import { $directorTvOpen } from './state'

function openDirectorTv() {
  const roster = $fleetRoster.get()
  const agent = pickLandingAgent(roster?.agents ?? [], $lastViewedAgent.get(), () => false)

  host.navigate(agent ? agentPageHref(agent) : '/settings?agentProfile=default')
  $directorTvOpen.set(true)
}

const plugin: HermesPlugin = {
  id: 'zero-director',
  name: '导演台',
  description: '本机 3D 预演棚：智能体先摆场景、站位和机位，核对没有穿帮，再出提示词。',
  defaultEnabled: true,
  register(ctx) {
    ctx.registerMany([
      {
        id: 'page',
        area: ROUTES_AREA,
        data: { path: '/director' } satisfies RouteContribution,
        render: () => null
      },
      {
        id: 'nav',
        area: SIDEBAR_NAV_AREA,
        order: 46,
        data: {
          codicon: 'device-camera-video',
          label: '导演台',
          // The TV lives in the Agent page's empty lower area. Point the rail at that page
          // (not /director, whose route deliberately renders nothing) so a click reaches it.
          path: agentPageHref({
            connectionId: $fleetRoster.get()?.agents.find(agent => agent.profile === 'zero')?.connectionId ?? null,
            profile: 'zero'
          })
        } satisfies SidebarNavContribution
      },
      {
        id: 'open',
        area: PALETTE_AREA,
        data: {
          id: 'zero-director.open',
          label: '导演台',
          keywords: ['director', 'previs', 'storyboard', 'camera', '导演', '分镜', '机位', '预演'],
          run: openDirectorTv
        } satisfies PaletteContribution
      }
    ])
  }
}

export default plugin
