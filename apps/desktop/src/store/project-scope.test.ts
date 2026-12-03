import { beforeEach, describe, expect, it } from 'vitest'

import {
  $projectScopeByProfile,
  ALL_PROJECTS,
  rememberedProjectScope,
  rememberProjectScope
} from './project-scope'

beforeEach(() => {
  $projectScopeByProfile.set({})
})

describe('per-profile project scope memory', () => {
  it('keeps each profile its own entered project', () => {
    rememberProjectScope('local:default', 'p_hermes')
    rememberProjectScope('local:zero', 'p_zero')

    expect(rememberedProjectScope('local:default')).toBe('p_hermes')
    expect(rememberedProjectScope('local:zero')).toBe('p_zero')
  })

  it('forgets the project once the person backs out to the list', () => {
    rememberProjectScope('local:default', 'p_hermes')
    rememberProjectScope('local:default', ALL_PROJECTS)

    expect(rememberedProjectScope('local:default')).toBeUndefined()
  })

  it('ignores an empty profile key', () => {
    rememberProjectScope('', 'p_hermes')

    expect($projectScopeByProfile.get()).toEqual({})
  })
})
