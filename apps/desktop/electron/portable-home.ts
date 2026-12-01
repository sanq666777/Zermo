/**
 * portable-home.ts
 *
 * Zero's portable zip launches `release\Hermes.exe` directly. Without a shell
 * script in front of it, Electron must point the app at the zip's own
 * `data\home` and `data\user-data` and lay down the seed on first run.
 *
 * Detection is structural, not name-based: `Hermes.exe` sits in a directory
 * with `resources\app.asar`, and its parent carries `data\`. An installed
 * Electron app under %LOCALAPPDATA%\Programs has neither sibling.
 */

import { constants, copyFileSync, existsSync, mkdirSync, readdirSync, writeFileSync } from 'node:fs'
import path from 'node:path'

export interface PortableLayout {
  root: string
  release: string
  home: string
  userData: string
  seed: string
}

export interface PortableSetup {
  layout: PortableLayout
  seeded: boolean
}

const SEED_DIRS = ['plugins', 'skills', 'examples', 'bot-recipes', 'bot-packs', 'shared', 'scripts', 'cron']

export function detectPortableLayout(
  execPath: string,
  exists: (candidate: string) => boolean = existsSync,
  platform: NodeJS.Platform = process.platform
): PortableLayout | null {
  if (platform !== 'win32') {
    return null
  }

  const release = path.resolve(path.dirname(execPath))

  if (!exists(path.join(release, 'resources', 'app.asar'))) {
    return null
  }

  const root = path.dirname(release)

  if (!exists(path.join(root, 'data'))) {
    return null
  }

  return {
    root,
    release,
    home: path.join(root, 'data', 'home'),
    userData: path.join(root, 'data', 'user-data'),
    seed: path.join(root, 'data', 'seed')
  }
}

/** Explicit environment values always win; this only fills what is unset. */
export function applyPortableHomeEnv(layout: PortableLayout, env: NodeJS.ProcessEnv): boolean {
  let changed = false

  if (!env.HERMES_HOME?.trim()) {
    env.HERMES_HOME = layout.home
    changed = true
  }

  if (!env.HERMES_DESKTOP_USER_DATA_DIR?.trim()) {
    env.HERMES_DESKTOP_USER_DATA_DIR = layout.userData
    changed = true
  }

  return changed
}

/** Copy files that do not exist yet; never overwrite the person's data. */
export function copyMissingTree(source: string, destination: string): number {
  if (!existsSync(source)) {
    return 0
  }

  let copied = 0

  const visit = (from: string, to: string): void => {
    mkdirSync(to, { recursive: true })

    for (const entry of readdirSync(from, { withFileTypes: true })) {
      const sourcePath = path.join(from, entry.name)
      const targetPath = path.join(to, entry.name)

      if (entry.isDirectory()) {
        visit(sourcePath, targetPath)

        continue
      }

      if (!entry.isFile() || existsSync(targetPath)) {
        continue
      }

      mkdirSync(path.dirname(targetPath), { recursive: true })
      copyFileSync(sourcePath, targetPath, constants.COPYFILE_EXCL)
      copied += 1
    }
  }

  visit(source, destination)

  return copied
}

function markZeroFork(home: string): void {
  const backend = path.join(home, 'hermes-agent')

  if (!existsSync(backend)) {
    return
  }

  const marker = path.join(backend, '.zero-fork')

  if (!existsSync(marker)) {
    writeFileSync(marker, 'Zero 独立发行版标记。这个后端不由 hermes update 更新。\n', 'utf8')
  }
}

/**
 * Seed a fresh portable home exactly like scripts/init-home.ps1 did from
 * start.bat, without spawning a console. An existing profile.yaml means this
 * is not a first run, so nothing is copied.
 */
export function seedPortableHome(layout: PortableLayout): boolean {
  if (!existsSync(layout.seed)) {
    return false
  }

  if (existsSync(path.join(layout.home, 'profile.yaml'))) {
    return false
  }

  mkdirSync(layout.home, { recursive: true })

  const profiles = path.join(layout.seed, 'profiles')
  copyMissingTree(path.join(profiles, 'default'), layout.home)

  if (existsSync(profiles)) {
    for (const entry of readdirSync(profiles, { withFileTypes: true })) {
      if (!entry.isDirectory() || entry.name === 'default') {
        continue
      }

      copyMissingTree(path.join(profiles, entry.name), path.join(layout.home, 'profiles', entry.name))
    }
  }

  for (const name of SEED_DIRS) {
    copyMissingTree(path.join(layout.seed, name), path.join(layout.home, name))
  }

  markZeroFork(layout.home)

  return true
}

/** Detect the portable layout, fill the environment, and seed a first run. */
export function preparePortableHome(
  execPath: string,
  env: NodeJS.ProcessEnv,
  platform: NodeJS.Platform = process.platform
): PortableSetup | null {
  const layout = detectPortableLayout(execPath, existsSync, platform)

  if (!layout) {
    return null
  }

  applyPortableHomeEnv(layout, env)

  return { layout, seeded: seedPortableHome(layout) }
}
