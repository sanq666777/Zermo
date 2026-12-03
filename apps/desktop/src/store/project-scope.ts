import { Codecs, persistentAtom } from '@/lib/persisted'

// ── Project scope (the "you're inside a project" view, mirroring profile scope)─
// The sidebar's grouped view is a project switcher: ALL_PROJECTS shows the
// project overview (a list you drill into), and a concrete id means you've
// "entered" that project so only its worktrees/branches/sessions show. This is
// pure view state (localStorage), distinct from the durable active-project
// pointer in projects.db — though entering a project also makes it active so new
// chats land there, exactly as selecting a profile does.
//
// Project ids belong to ONE backend's projects.db, so switching profile or
// connection must leave the scope (store/profile, store/gateway-switch). It lives
// in this dependency-light module so those stores can reset it synchronously,
// before the fresh draft resolves its cwd from it.
export const ALL_PROJECTS = '__all_projects__'

const PROJECT_SCOPE_KEY = 'hermes.desktop.projectScope'

export const $projectScope = persistentAtom<string>(PROJECT_SCOPE_KEY, ALL_PROJECTS, {
  decode: raw => raw || ALL_PROJECTS,
  encode: value => value || ALL_PROJECTS
})

export function exitProjectScope(): void {
  $projectScope.set(ALL_PROJECTS)
}

// ── Per-profile memory of the entered project ───────────────────────────────
// A profile/connection switch must leave the scope (ids are per-backend), but
// the person's choice is not thrown away: switching Hermes → Zero → Hermes used
// to drop the work folder they had entered every time. Only explicit choices
// are recorded (entering a project, or backing out to the list); the forced
// exit a switch performs is not, so coming back re-enters what was chosen.
const PROJECT_SCOPE_BY_PROFILE_KEY = 'hermes.desktop.projectScopeByProfile'

export const $projectScopeByProfile = persistentAtom<Record<string, string>>(
  PROJECT_SCOPE_BY_PROFILE_KEY,
  {},
  Codecs.stringRecord
)

export function rememberProjectScope(profileKey: string, scope: string): void {
  const key = profileKey.trim()

  if (!key) {
    return
  }

  const current = $projectScopeByProfile.get()

  if (current[key] === scope) {
    return
  }

  $projectScopeByProfile.set({ ...current, [key]: scope || ALL_PROJECTS })
}

/** True when this profile has any recorded choice, including "the list". */
export function hasProjectScopeChoice(profileKey: string): boolean {
  return Object.prototype.hasOwnProperty.call($projectScopeByProfile.get(), profileKey.trim())
}

export function rememberedProjectScope(profileKey: string): string | undefined {
  const scope = $projectScopeByProfile.get()[profileKey.trim()]

  return scope && scope !== ALL_PROJECTS ? scope : undefined
}
