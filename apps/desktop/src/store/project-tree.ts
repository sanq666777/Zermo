import { atom } from 'nanostores'

import type { SidebarProjectTree } from '@/app/chat/sidebar/projects/workspace-groups'
import type { SessionInfo } from '@/hermes'

// The project tree atom lives in this leaf so store/session-states.ts can
// read it (a focused tile's session is often older than the paginated recents
// page, so the tree is the only loaded copy of its row, #76535) without
// pulling store/projects.ts — and through it store/gateway.ts — into every
// suite that partially mocks the gateway. store/projects.ts owns all writes
// and re-exports the atom so existing call sites keep their import path.
export const $projectTree = atom<SidebarProjectTree[]>([])

/** Whose tree `$projectTree` holds (a profile key, or '__all__' for the
 *  all-profiles view; null before the first load). A profile switch keeps the
 *  old tree until the new one lands; the sidebar uses this to avoid painting the
 *  previous profile's projects (and its work folder) under the new profile. */
export const $projectTreeProfile = atom<null | string>(null)

/** The last tree each profile served, so switching back paints at once while
 *  the fresh tree loads (a switch used to sit on an empty skeleton). */
export const $projectTreeByProfile = atom<Readonly<Record<string, SidebarProjectTree[]>>>({})

export function rememberProjectTree(profile: string): void {
  $projectTreeProfile.set(profile)
  $projectTreeByProfile.set({ ...$projectTreeByProfile.get(), [profile]: $projectTree.get() })
}

/** Every session row currently held in `$projectTree` (previews, shelf, and hydrated lanes). */
export function allProjectTreeSessions(): SessionInfo[] {
  return $projectTree
    .get()
    .flatMap(project => [
      ...(project.previewSessions ?? []),
      ...(project.shelfSessions ?? []),
      ...project.repos.flatMap(repo => repo.groups.flatMap(group => group.sessions))
    ])
}
