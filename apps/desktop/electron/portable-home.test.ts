import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { afterEach, expect, test } from 'vitest'

import { applyPortableHomeEnv, detectPortableLayout, preparePortableHome, seedPortableHome } from './portable-home'

const roots: string[] = []

function tempRoot(): string {
  const root = mkdtempSync(path.join(os.tmpdir(), 'hermes-portable-'))
  roots.push(root)

  return root
}

function write(file: string, contents = 'x'): void {
  mkdirSync(path.dirname(file), { recursive: true })
  writeFileSync(file, contents)
}

function portableFixture(): { root: string; release: string; execPath: string } {
  const root = tempRoot()
  const release = path.join(root, 'release')
  write(path.join(release, 'resources', 'app.asar'))
  mkdirSync(path.join(root, 'data'), { recursive: true })

  return { root, release, execPath: path.join(release, 'Hermes.exe') }
}

afterEach((): void => {
  for (const root of roots.splice(0)) {
    rmSync(root, { recursive: true, force: true })
  }
})

test('detects a portable zip by its sibling data directory and app.asar', (): void => {
  const { root, execPath } = portableFixture()
  const layout = detectPortableLayout(execPath, existsSync, 'win32')

  expect(layout?.root).toBe(root)
  expect(layout?.home).toBe(path.join(root, 'data', 'home'))
  expect(layout?.userData).toBe(path.join(root, 'data', 'user-data'))
  expect(detectPortableLayout(execPath, existsSync, 'linux')).toBeNull()

  rmSync(path.join(root, 'data'), { recursive: true, force: true })
  expect(detectPortableLayout(execPath, existsSync, 'win32')).toBeNull()
})

test('portable env fills only unset values', (): void => {
  const { root, execPath } = portableFixture()
  const layout = detectPortableLayout(execPath, existsSync, 'win32')!
  const env: NodeJS.ProcessEnv = {}

  expect(applyPortableHomeEnv(layout, env)).toBe(true)
  expect(env.HERMES_HOME).toBe(path.join(root, 'data', 'home'))
  expect(env.HERMES_DESKTOP_USER_DATA_DIR).toBe(path.join(root, 'data', 'user-data'))

  const explicit: NodeJS.ProcessEnv = {
    HERMES_HOME: 'D:\\elsewhere',
    HERMES_DESKTOP_USER_DATA_DIR: 'D:\\elsewhere-user-data'
  }

  expect(applyPortableHomeEnv(layout, explicit)).toBe(false)
  expect(explicit.HERMES_HOME).toBe('D:\\elsewhere')
})

test('first run copies the seed without overwriting existing files', (): void => {
  const { root, execPath } = portableFixture()
  const seed = path.join(root, 'data', 'seed')

  write(path.join(seed, 'profiles', 'default', 'profile.yaml'), 'default')
  write(path.join(seed, 'profiles', 'default', 'config.yaml'), 'seed-config')
  write(path.join(seed, 'profiles', 'work', 'SOUL.md'), 'work-soul')
  write(path.join(seed, 'plugins', 'demo', 'plugin.py'), 'plugin')

  const home = path.join(root, 'data', 'home')
  write(path.join(home, 'config.yaml'), 'person-config')

  const first = preparePortableHome(execPath, {}, 'win32')!
  const config = path.join(home, 'config.yaml')

  expect(first.seeded).toBe(true)
  expect(readFileSync(config, 'utf8')).toBe('person-config')
  expect(existsSync(path.join(home, 'profile.yaml'))).toBe(true)
  expect(readFileSync(path.join(home, 'profiles', 'work', 'SOUL.md'), 'utf8')).toBe('work-soul')
  expect(readFileSync(path.join(home, 'plugins', 'demo', 'plugin.py'), 'utf8')).toBe('plugin')

  const layout = detectPortableLayout(execPath, existsSync, 'win32')!
  expect(seedPortableHome(layout)).toBe(false)
})
