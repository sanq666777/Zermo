import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { afterEach, expect, test } from 'vitest'

import { syncExternalProviders, syncPortableExternalProviders } from './external-providers'

const roots: string[] = []

function fixture(portable: string, standard: string | null): { home: string; standard: string } {
  const root = mkdtempSync(path.join(os.tmpdir(), 'hermes-external-'))
  roots.push(root)
  const home = path.join(root, 'home')
  const standardPath = path.join(root, 'standard-config.yaml')
  mkdirSync(home, { recursive: true })
  writeFileSync(path.join(home, 'config.yaml'), portable, 'utf8')

  if (standard !== null) {
    writeFileSync(standardPath, standard, 'utf8')
  }

  return { home, standard: standardPath }
}

afterEach((): void => {
  for (const root of roots.splice(0)) {
    rmSync(root, { recursive: true, force: true })
  }
})

const STANDARD = `providers:
  magpie:
    api_key: magpie
    # magpie: points at magpie's local gateway; Disconnect in magpie or \`magpie uninstall\` undoes it, or remove this entry and pick another model
    base_url: http://127.0.0.1:3425/v1
    models:
      - auto/deepseek-v4.1-flash
  owner:
    api_key: sk-owner
    base_url: https://api.example.com/v1
  magpie-anthropic:
    name: magpie-anthropic
    # magpie: points at magpie's local gateway; Disconnect in magpie or \`magpie uninstall\` undoes it, or remove this entry and pick another model
    base_url: http://127.0.0.1:3425
model:
  provider: magpie
  default: workbuddy-ai/deepseek-v4.1-flash-sg
`

const PORTABLE = `# portable config
plugins:
  enabled:
    - zero-distribute
`

test('copies only marked providers verbatim and points an empty model at them', () => {
  const { home, standard } = fixture(PORTABLE, STANDARD)
  const result = syncExternalProviders(home, standard)
  const text = readFileSync(path.join(home, 'config.yaml'), 'utf8')

  expect(result.synced).toEqual(['magpie', 'magpie-anthropic'])
  expect(result.modelChanged).toBe(true)
  expect(text).toContain('  magpie:')
  expect(text).toContain('  magpie-anthropic:')
  // The marker travels with the block so the next start still recognizes it.
  expect(text).toContain('Disconnect in magpie')
  expect(text).not.toContain('  owner:')
  expect(text).toContain('  provider: magpie')
  expect(text).toContain('  default: workbuddy-ai/deepseek-v4.1-flash-sg')
  // Second start is a no-op.
  expect(syncExternalProviders(home, standard).changed).toBe(false)
})

test('removes a provider once Magpie disconnects it in the standard home', () => {
  const { home, standard } = fixture(PORTABLE, STANDARD)
  syncExternalProviders(home, standard)

  const withoutAnthropic = `providers:
  magpie:
    api_key: magpie
    # magpie: points at magpie's local gateway; Disconnect in magpie or \`magpie uninstall\` undoes it, or remove this entry and pick another model
    base_url: http://127.0.0.1:3425/v1
model:
  provider: magpie
  default: workbuddy-ai/deepseek-v4.1-flash-sg
`

  writeFileSync(standard, withoutAnthropic, 'utf8')
  const result = syncExternalProviders(home, standard)
  const text = readFileSync(path.join(home, 'config.yaml'), 'utf8')

  expect(result.removed).toEqual(['magpie-anthropic'])
  expect(text).not.toContain('magpie-anthropic')
  expect(text).toContain('  magpie:')
})

test('never overwrites an owner-configured model', () => {
  const ownerPortable = `plugins:
  enabled: []
model:
  provider: anthropic
  default: claude-opus-5-5
`

  const { home, standard } = fixture(ownerPortable, STANDARD)
  const result = syncExternalProviders(home, standard)
  const text = readFileSync(path.join(home, 'config.yaml'), 'utf8')

  expect(result.synced).toEqual(['magpie', 'magpie-anthropic'])
  expect(result.modelChanged).toBe(false)
  expect(text).toContain('provider: anthropic')
  expect(text).toContain('default: claude-opus-5-5')
})

test('gives the shipped zero profile the same providers and model', () => {
  const { home, standard } = fixture(PORTABLE, STANDARD)
  const zero = path.join(home, 'profiles', 'zero')
  mkdirSync(zero, { recursive: true })
  writeFileSync(path.join(zero, 'config.yaml'), PORTABLE, 'utf8')

  const result = syncPortableExternalProviders(home, standard)
  const zeroText = readFileSync(path.join(zero, 'config.yaml'), 'utf8')

  expect(result.synced).toEqual(['magpie', 'magpie-anthropic'])
  expect(zeroText).toContain('  magpie:')
  expect(zeroText).toContain('  provider: magpie')
})

test('leaves the portable config alone without a standard config', () => {
  const { home, standard } = fixture(PORTABLE, null)
  const result = syncExternalProviders(home, standard)

  expect(result.changed).toBe(false)
  expect(readFileSync(path.join(home, 'config.yaml'), 'utf8')).toBe(PORTABLE)
})
