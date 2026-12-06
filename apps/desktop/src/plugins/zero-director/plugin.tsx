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

import { directorAgentPageHref, openDirectorTv } from './nav'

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
          // The TV lives in the Agent page's empty lower area. Point the rail at that page, tagged
          // with director=1 so the page lights the TV the moment it lands (not /director, whose route
          // deliberately renders nothing), so a plain click shows the screen without a second press.
          path: directorAgentPageHref()
        } satisfies SidebarNavContribution
      },
      {
        id: 'open',
        area: PALETTE_AREA,
        data: {
          id: 'zero-director.open',
          label: '导演台',
          keywords: ['director', 'previs', 'storyboard', 'camera', '导演', '分镜', '机位', '预演'],
          run: () => openDirectorTv(host.navigate)
        } satisfies PaletteContribution
      }
    ])
  }
}

export default plugin
