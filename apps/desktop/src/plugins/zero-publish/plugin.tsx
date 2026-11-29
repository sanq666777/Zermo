/**
 * Zero publish center — the left-rail door into Zero's distribution UI.
 *
 * The page frames the local Zero service (`127.0.0.1:3777?distribute=1`), so
 * channel accounts, uploads, platform logins and the after-publish analysis
 * keep running in Zero itself rather than being duplicated here.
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

import { ZeroPublishPage } from './page'

const PATH = '/publish'

const plugin: HermesPlugin = {
  id: 'zero-publish',
  name: 'Zero 发布中心',
  description: '把 Zero 的分发中心放进侧边栏：账号、上传、发布与数据分析。',
  defaultEnabled: true,
  register(ctx) {
    ctx.registerMany([
      {
        id: 'page',
        area: ROUTES_AREA,
        data: { path: PATH } satisfies RouteContribution,
        render: () => <ZeroPublishPage />
      },
      {
        id: 'nav',
        area: SIDEBAR_NAV_AREA,
        order: 45,
        data: { codicon: 'send', label: '发布中心', path: PATH } satisfies SidebarNavContribution
      },
      {
        id: 'open',
        area: PALETTE_AREA,
        data: {
          id: 'zero-publish.open',
          label: '发布中心',
          keywords: ['publish', 'distribute', 'douyin', 'xiaohongshu', '发布', '分发', '抖音', '小红书', '视频号'],
          run: () => host.navigate(PATH)
        } satisfies PaletteContribution
      }
    ])
  }
}

export default plugin
