/**
 * Zero director's console — a standalone page like the publish center.
 *
 * The studio runs locally (one per computer) and every agent's director tools drive that same
 * screen. The left-rail entry lands on the director page; the TV stays off until 打开导演台 is
 * pressed. Turning it off stops the studio instead of leaving a hidden backend running. The agent
 * calling the director is silent — no window, no navigation, nothing shown until the user opens
 * this page.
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

import { DirectorTv } from './page'

const PATH = '/director'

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
        data: { path: PATH } satisfies RouteContribution,
        render: () => <DirectorTv />
      },
      {
        id: 'nav',
        area: SIDEBAR_NAV_AREA,
        order: 46,
        data: {
          codicon: 'device-camera-video',
          label: '导演台',
          // A standalone page: the rail lands on the director console directly, like the publish
          // center. The TV is off until its button is pressed (the director is not a persistent
          // surface, and the agent calling it stays silent).
          path: PATH
        } satisfies SidebarNavContribution
      },
      {
        id: 'open',
        area: PALETTE_AREA,
        data: {
          id: 'zero-director.open',
          label: '导演台',
          keywords: ['director', 'previs', 'storyboard', 'camera', '导演', '分镜', '机位', '预演'],
          run: () => host.navigate(PATH)
        } satisfies PaletteContribution
      }
    ])
  }
}

export default plugin
