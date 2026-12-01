/**
 * external-providers.ts
 *
 * Magpie attaches to Hermes; Hermes never probes for Magpie. When Magpie is
 * connected to the standard install, its config writer adds the providers to
 * `%LOCALAPPDATA%\hermes\config.yaml` and marks each block with a comment that
 * says Magpie owns it (`Disconnect in magpie or \`magpie uninstall\` undoes it`).
 *
 * A portable Hermes keeps its own `data\home\config.yaml`, so those providers
 * never reached it. On every portable start we mirror only the marked providers
 * verbatim into the portable config, and mirror `model.provider` / `model.default`
 * when the portable model is empty or points at one of them. The standard home
 * is read-only here; owner-configured providers and models are left alone.
 */

import { readFileSync, writeFileSync } from 'node:fs'
import path from 'node:path'

import { load } from 'js-yaml'

/** The sentence Magpie writes into each provider block it owns. */
export const EXTERNAL_PROVIDER_MARKER = 'Disconnect in magpie'

export interface ProviderBlock {
  name: string
  lines: string[]
}

export interface ExternalProviderSync {
  synced: string[]
  removed: string[]
  modelChanged: boolean
  changed: boolean
}

function isExternalBlock(block: ProviderBlock): boolean {
  return block.lines.some(line => line.includes(EXTERNAL_PROVIDER_MARKER))
}

function sectionBounds(lines: string[], key: string): [number, number] | null {
  const head = lines.findIndex(line => new RegExp(`^${key}:\\s*(?:#.*)?$`).test(line))

  if (head < 0) {
    return null
  }

  let end = lines.length

  for (let index = head + 1; index < lines.length; index += 1) {
    const line = lines[index]

    // A non-indented, non-blank line starts the next top-level key (or a
    // top-level comment that belongs to it).
    if (line.trim() !== '' && !/^[ \t]/.test(line)) {
      end = index

      break
    }
  }

  return [head + 1, end]
}

/** Provider entries at the two-space level under `providers:`, blocks verbatim. */
export function providerBlocks(lines: string[]): ProviderBlock[] {
  const bounds = sectionBounds(lines, 'providers')

  if (!bounds) {
    return []
  }

  const [start, end] = bounds
  const blocks: ProviderBlock[] = []
  let current: ProviderBlock | null = null

  for (let index = start; index < end; index += 1) {
    const line = lines[index]
    const header = /^ {2}([A-Za-z0-9_.-]+):\s*(?:#.*)?$/.exec(line)

    if (header) {
      if (current) {
        blocks.push(current)
      }

      current = { name: header[1], lines: [line] }

      continue
    }

    if (current) {
      current.lines.push(line)
    }
  }

  if (current) {
    blocks.push(current)
  }

  // Trailing blank lines belong to the section, not to the last block.
  for (const block of blocks) {
    while (block.lines.length > 1 && block.lines[block.lines.length - 1].trim() === '') {
      block.lines.pop()
    }
  }

  return blocks
}

function readConfig(file: string): string | null {
  try {
    return readFileSync(file, 'utf8')
  } catch {
    return null
  }
}

function stripExternal(lines: string[]): { lines: string[]; removed: string[] } {
  const blocks = providerBlocks(lines)
  const external = blocks.filter(isExternalBlock)

  if (!external.length) {
    return { lines, removed: [] }
  }

  const bounds = sectionBounds(lines, 'providers')!

  if (!bounds) {
    return { lines, removed: [] }
  }

  const [start, end] = bounds
  const keep: string[] = []
  let skip = false

  for (let index = start; index < end; index += 1) {
    const line = lines[index]
    const header = /^ {2}([A-Za-z0-9_.-]+):\s*(?:#.*)?$/.exec(line)

    if (header) {
      skip = external.some(block => block.name === header[1])
    }

    if (!skip) {
      keep.push(line)
    }
  }

  // Collapse the blank lines a removed block left at the section edge.
  while (keep.length && keep[keep.length - 1].trim() === '') {
    keep.pop()
  }

  return {
    lines: [...lines.slice(0, start), ...keep, ...lines.slice(end)],
    removed: external.map(block => block.name)
  }
}

function insertExternal(lines: string[], blocks: ProviderBlock[]): string[] {
  if (!blocks.length) {
    return lines
  }

  const payload: string[] = []

  blocks.forEach((block, index) => {
    if (index > 0) {
      payload.push('')
    }

    payload.push(...block.lines)
  })

  const bounds = sectionBounds(lines, 'providers')

  if (!bounds) {
    const base = [...lines]

    while (base.length && base[base.length - 1].trim() === '') {
      base.pop()
    }

    if (base.length) {
      base.push('')
    }

    return [...base, 'providers:', ...payload, '']
  }

  const [start, end] = bounds
  const body = [...lines.slice(start, end)]

  while (body.length && body[body.length - 1].trim() === '') {
    body.pop()
  }

  return [
    ...lines.slice(0, start),
    ...body,
    ...(body.length ? [''] : []),
    ...payload,
    ...lines.slice(end)
  ]
}

function yamlScalar(value: string): string {
  return /^[A-Za-z0-9_./@+-]+$/.test(value) ? value : JSON.stringify(value)
}

function setModelValue(lines: string[], key: string, value: string): string[] {
  const bounds = sectionBounds(lines, 'model')

  if (!bounds) {
    const base = [...lines]

    while (base.length && base[base.length - 1].trim() === '') {
      base.pop()
    }

    return [...base, 'model:', `  ${key}: ${yamlScalar(value)}`, '']
  }

  const [start, end] = bounds

  const lineIndex = lines.findIndex(
    (line, index) => index >= start && index < end && new RegExp(`^ {2}${key}:`).test(line)
  )

  if (lineIndex >= 0) {
    const next = [...lines]
    next[lineIndex] = `  ${key}: ${yamlScalar(value)}`

    return next
  }

  return [...lines.slice(0, start), `  ${key}: ${yamlScalar(value)}`, ...lines.slice(start)]
}

function parseModel(text: string): { provider: string; model: string } {
  try {
    const data = load(text) as { model?: { provider?: unknown; default?: unknown } } | null
    const model = data?.model ?? {}

    return {
      provider: String(model.provider ?? '').trim(),
      model: String(model.default ?? '').trim()
    }
  } catch {
    return { provider: '', model: '' }
  }
}

/**
 * Mirror Magpie-owned providers and the model pointer from the standard home.
 *
 * `standardConfig` defaults to `%LOCALAPPDATA%\hermes\config.yaml`; tests pass
 * their own file. Missing standard config (Magpie not installed, or another
 * user) leaves the portable config untouched.
 */
export function syncExternalProviders(
  home: string,
  standardConfig?: string,
  env: NodeJS.ProcessEnv = process.env
): ExternalProviderSync {
  const empty: ExternalProviderSync = { synced: [], removed: [], modelChanged: false, changed: false }
  const standardPath = standardConfig ?? path.join(env.LOCALAPPDATA || '', 'hermes', 'config.yaml')
  const standard = readConfig(standardPath)

  if (!standard) {
    return empty
  }

  const portablePath = path.join(home, 'config.yaml')
  const portable = readConfig(portablePath)

  if (portable === null) {
    return empty
  }

  const standardBlocks = providerBlocks(standard.split('\n')).filter(isExternalBlock)
  const before = stripExternal(portable.split('\n'))
  const withProviders = insertExternal(before.lines, standardBlocks)
  const afterProviders = withProviders.join('\n')

  const standardModel = parseModel(standard)
  const currentModel = parseModel(afterProviders)
  const externalNames = new Set(standardBlocks.map(block => block.name))
  const portableExternal = new Set(before.removed)

  const pointsAtExternal =
    Boolean(currentModel.provider) &&
    (externalNames.has(currentModel.provider) || portableExternal.has(currentModel.provider))

  const providerEmpty = !currentModel.provider
  const modelEmpty = !currentModel.model
  let lines = withProviders
  let modelChanged = false

  if ((providerEmpty || pointsAtExternal) && standardModel.provider) {
    lines = setModelValue(lines, 'provider', standardModel.provider)
    modelChanged = true
  }

  if ((modelEmpty || pointsAtExternal) && standardModel.model) {
    lines = setModelValue(lines, 'default', standardModel.model)
    modelChanged = true
  }

  let text = lines.join('\n')

  if (!text.endsWith('\n')) {
    text += '\n'
  }

  const changed = text !== portable

  if (changed) {
    writeFileSync(portablePath, text, 'utf8')
  }

  const synced = standardBlocks.map(block => block.name)
  const removed = before.removed.filter(name => !externalNames.has(name))

  return {
    synced,
    removed,
    modelChanged,
    changed
  }
}

/**
 * The portable home plus its shipped zero profile. Each profile loads its own
 * config.yaml, so Zero needs the same provider mirror to answer at all; owner
 * models in either file stay untouched by the rule above.
 */
export function syncPortableExternalProviders(
  home: string,
  standardConfig?: string,
  env: NodeJS.ProcessEnv = process.env
): ExternalProviderSync {
  const main = syncExternalProviders(home, standardConfig, env)
  const zeroHome = path.join(home, 'profiles', 'zero')

  if (readConfig(path.join(zeroHome, 'config.yaml')) === null) {
    return main
  }

  const zero = syncExternalProviders(zeroHome, standardConfig, env)

  return {
    synced: [...new Set([...main.synced, ...zero.synced])],
    removed: [...new Set([...main.removed, ...zero.removed])],
    modelChanged: main.modelChanged || zero.modelChanged,
    changed: main.changed || zero.changed
  }
}

/** One log line per start, only when there is something to report. */
export function logExternalProviderSync(result: ExternalProviderSync, log: (message: string) => void = console.log): void {
  if (result.synced.length) {
    log(`[external-provider] synced=${result.synced.join(',')}`)
  }

  if (result.removed.length) {
    log(`[external-provider] removed=${result.removed.join(',')}`)
  }
}
