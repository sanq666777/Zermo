/**
 * Zero usage line — token usage under the composer: what the latest turn used (input, output,
 * cache reads/writes and the cache hit rate) and the conversation's running total.
 */

import { COMPOSER_AREAS, type HermesPlugin } from '@hermes/plugin-sdk'

import { trackTurns, UsageLine } from './usage-line'

const plugin: HermesPlugin = {
  id: 'zero-usage',
  name: '用量',
  description: '在输入框下面显示本轮和本对话的 token 用量、缓存命中率。',
  defaultEnabled: true,
  register(ctx) {
    ctx.onDispose(trackTurns())
    ctx.register({ id: 'line', area: COMPOSER_AREAS.underside, render: () => <UsageLine /> })
  }
}

export default plugin
