/**
 * Zero director's console — the left-rail door into the local 3D previs studio.
 *
 * The studio runs in its own window (one per computer) because every agent's director tools
 * drive that same page; this route only opens it and says what it is for.
 */

import {
  type HermesPlugin,
  host,
  PALETTE_AREA,
  type PaletteContribution,
  type RouteContribution,
  ROUTES_AREA,
  SIDEBAR_NAV_AREA,
  type SidebarNavContribution
} from '@hermes/plugin-sdk'

import { ZeroDirectorPage } from './page'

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
        render: () => <ZeroDirectorPage />
      },
      {
        id: 'nav',
        area: SIDEBAR_NAV_AREA,
        order: 46,
        data: { codicon: 'device-camera-video', label: '导演台', path: PATH } satisfies SidebarNavContribution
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
