import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { atom } from 'nanostores'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { $shellChoice } from '@/store/shell-variant'
import type { EnvVarInfo } from '@/types/hermes'

const getEnvVars = vi.fn()
const getCustomEndpoints = vi.fn()
const revealEnvVar = vi.fn()
const saveCustomEndpoint = vi.fn()
const setEnvVar = vi.fn()
const startManualLocalEndpoint = vi.fn()
const validateCustomEndpoint = vi.fn()

vi.mock('@/store/profile', () => ({
  $activeGatewayProfile: atom('alpha'),
  $profiles: atom([]),
  refreshProfiles: async () => {},
  normalizeProfileKey: (p: string | null) => p || 'default',
  profileLabel: (p: { display_name?: string; name: string }) => p.display_name || p.name
}))

vi.mock('@/hermes', () => ({
  setApiRequestProfile: vi.fn(),
  getProfiles: async () => ({ profiles: (await import('@/store/profile')).$profiles.get() }),
  getEnvVars: (...args: unknown[]) => getEnvVars(...args),
  getCustomEndpoints: (...args: unknown[]) => getCustomEndpoints(...args),
  revealEnvVar: (key: string, profile?: string) => revealEnvVar(key, profile),
  saveCustomEndpoint: (...args: unknown[]) => saveCustomEndpoint(...args),
  setEnvVar: (key: string, value: string, profile?: string) => setEnvVar(key, value, profile),
  validateCustomEndpoint: (...args: unknown[]) => validateCustomEndpoint(...args)
}))

vi.mock('@/store/onboarding', () => ({
  startManualLocalEndpoint: (reason: null | string) => startManualLocalEndpoint(reason)
}))

// Local Models has its own pane and store coverage; here it only has to prove the tab reaches it
// instead of falling back to the API-keys view.
vi.mock('./local-models-settings', () => ({
  LocalModelsSettings: () => <div data-testid="local-models-pane" />
}))

// Load once at module scope so no test's 15s budget pays the heavy transform
// + import (the first-test timeout flake under CI load).
const { ProvidersSettings } = await import('./providers-settings')
const { $settingsScopeOverride } = await import('@/store/settings-scope')
const { $activeGatewayProfile, $profiles } = await import('@/store/profile')

// One `/api/env` row (an EnvVarInfo) for the API-keys view. Mirrors the
// `provider()` factory above: a valid base + per-test overrides, typed against
// the real response shape so it can't drift from EnvVarInfo.
function keyVar(patch: Partial<EnvVarInfo> = {}): EnvVarInfo {
  return {
    advanced: false,
    category: 'provider',
    description: '',
    is_password: true,
    is_set: false,
    provider: '',
    provider_label: '',
    redacted_value: null,
    tools: [],
    url: '',
    ...patch
  }
}

beforeEach(() => {
  // The classic page; the redesign's key list is covered in its own test.
  $shellChoice.set(false)
  getEnvVars.mockResolvedValue({})
  getCustomEndpoints.mockResolvedValue({ current: { base_url: '', model: '', provider: '' }, endpoints: [] })
  revealEnvVar.mockResolvedValue({ value: 'old-secret' })
  saveCustomEndpoint.mockResolvedValue({ current: { base_url: '', model: '', provider: '' }, endpoints: [] })
  setEnvVar.mockResolvedValue({ ok: true })
  validateCustomEndpoint.mockResolvedValue({
    message: '',
    models: ['deepseek-chat'],
    ok: true,
    reachable: true
  })
})

afterEach(() => {
  $shellChoice.set(null)
  cleanup()
  vi.restoreAllMocks()
  vi.clearAllMocks()
})

describe('ProvidersSettings', () => {
  it('reads and saves API keys for the shared Settings target and reloads when it changes', async () => {
    $activeGatewayProfile.set('profile-a')
    $settingsScopeOverride.set('profile-b')
    $profiles.set(
      ['profile-a', 'profile-b'].map(name => ({
        name,
        has_env: false,
        is_default: false,
        model: null,
        path: '',
        provider: null,
        skill_count: 0
      }))
    )
    getEnvVars.mockResolvedValue({ WIDGET_API_KEY: keyVar({ provider: 'widget', provider_label: 'Widget' }) })

    try {
      const { container } = render(<ProvidersSettings onClose={vi.fn()} onViewChange={vi.fn()} view="keys" />)
      await screen.findByText('Widget')
      expect(getEnvVars).toHaveBeenLastCalledWith('profile-b')
      expect(screen.getByText('Applies to')).toBeTruthy()
      const input = container.querySelector('input[type="password"]')!
      fireEvent.focus(input)
      fireEvent.change(input, { target: { value: 'fixture-key' } })
      fireEvent.click(screen.getByRole('button', { name: 'Save' }))
      await waitFor(() => expect(setEnvVar).toHaveBeenCalledWith('WIDGET_API_KEY', 'fixture-key', 'profile-b'))
      fireEvent.click(screen.getByRole('button', { name: 'profile-a' }))
      // Back onto the app's active profile: no override is stored, but the
      // request must still name it (#118432).
      await waitFor(() => expect(getEnvVars).toHaveBeenLastCalledWith('profile-a'))
    } finally {
      cleanup()
      $settingsScopeOverride.set(null)
      $activeGatewayProfile.set('default')
      $profiles.set([])
    }
  })

  it('renders a Keys card for a backend-tagged provider with no PROVIDER_GROUPS prefix', async () => {
    // A provider the backend catalog tags (provider/provider_label) but that has
    // no desktop PROVIDER_GROUPS prefix row must still render its own card —
    // this is the GUI/CLI drift fix: membership comes from the backend, not
    // from the hand-maintained prefix list.
    getEnvVars.mockResolvedValue({
      WIDGETAI_API_KEY: keyVar({
        provider: 'widgetai',
        provider_label: 'WidgetAI',
        url: 'https://widgetai.example/keys'
      })
    })
    await act(async () => {
      render(<ProvidersSettings onClose={vi.fn()} onViewChange={vi.fn()} view="keys" />)
    })

    expect(await screen.findByText('WidgetAI')).toBeTruthy()
  })

  it('renders separate provider cards that share one credential env var', async () => {
    getEnvVars.mockResolvedValue({
      DASHSCOPE_API_KEY: keyVar({
        provider: 'alibaba',
        provider_label: 'Qwen Cloud',
        provider_profiles: [
          {
            description: 'International DashScope route',
            primary: true,
            provider: 'alibaba',
            provider_label: 'Qwen Cloud',
            url: 'https://modelstudio.console.alibabacloud.com/'
          },
          {
            description: 'Mainland-China DashScope route',
            primary: true,
            provider: 'alibaba-cn',
            provider_label: 'Alibaba Cloud DashScope (China)',
            url: 'https://bailian.console.aliyun.com/'
          }
        ]
      })
    })
    const { ProvidersSettings } = await import('./providers-settings')
    render(<ProvidersSettings onClose={vi.fn()} onViewChange={vi.fn()} view="keys" />)

    expect(await screen.findByText('Qwen Cloud')).toBeTruthy()
    expect(screen.getByText('Alibaba Cloud DashScope (China)')).toBeTruthy()
    const inputs = screen.getAllByPlaceholderText(/Paste .* key/)
    expect(inputs).toHaveLength(2)

    fireEvent.focus(inputs[0])
    fireEvent.change(inputs[0], { target: { value: 'shared-secret' } })

    expect(screen.getAllByDisplayValue('shared-secret')).toHaveLength(1)
    expect((inputs[1] as HTMLInputElement).value).toBe('')
  })

  it('keeps a card on its own key when a shared credential arrives with primary: false', async () => {
    // The CN Coding Plan card's own credential (its index-0 var) plus the
    // shared DASHSCOPE_API_KEY, which the catalog contributes as a FALLBACK
    // alias (primary: false) because it is index >= 1 for that provider. The
    // card's "Paste key" must edit the provider's own key, not the shared one.
    getEnvVars.mockResolvedValue({
      ALIBABA_CODING_PLAN_CN_API_KEY: keyVar({
        provider: 'alibaba-coding-plan-cn',
        provider_label: 'Alibaba Cloud (Coding Plan, China)',
        provider_primary: true
      }),
      ALIBABA_CODING_PLAN_API_KEY: keyVar({
        provider: 'alibaba-coding-plan-cn',
        provider_label: 'Alibaba Cloud (Coding Plan, China)',
        provider_primary: false
      }),
      DASHSCOPE_API_KEY: keyVar({
        provider: 'alibaba',
        provider_label: 'Qwen Cloud',
        provider_profiles: [
          {
            description: 'International DashScope route',
            primary: true,
            provider: 'alibaba',
            provider_label: 'Qwen Cloud',
            url: 'https://modelstudio.console.alibabacloud.com/'
          },
          {
            description: 'Coding Plan fallback alias',
            primary: false,
            provider: 'alibaba-coding-plan-cn',
            provider_label: 'Alibaba Cloud (Coding Plan, China)',
            url: 'https://help.aliyun.com/zh/model-studio/'
          }
        ]
      })
    })
    const { ProvidersSettings } = await import('./providers-settings')
    const { container } = render(<ProvidersSettings onClose={vi.fn()} onViewChange={vi.fn()} view="keys" />)

    expect(await screen.findByText('Alibaba Cloud (Coding Plan, China)')).toBeTruthy()

    // Exactly one primary "Paste … key" input per card; the CN card's must edit
    // ALIBABA_CODING_PLAN_CN_API_KEY, never the shared DASHSCOPE_API_KEY.
    const inputs = container.querySelectorAll('input[type="password"]')
    const pasteInputs = await screen.findAllByPlaceholderText(/Paste .* key/)
    expect(pasteInputs).toHaveLength(2) // Qwen Cloud card + the CN Coding Plan card

    const cnCard = screen
      .getAllByText('Alibaba Cloud (Coding Plan, China)')
      .map(el => el.closest('[role="button"]') ?? el.closest('div[class*="group/card"]'))
      .find(Boolean)!

    const cnInput = cnCard.querySelector('input[type="password"]')!
    expect(inputs.length).toBeGreaterThanOrEqual(1)

    fireEvent.focus(cnInput)
    fireEvent.change(cnInput, { target: { value: 'cn-tier-secret' } })
    fireEvent.click(within(cnCard as HTMLElement).getByRole('button', { name: 'Save' }))

    // The write names the CN-specific var — never the shared DASHSCOPE_API_KEY.
    await waitFor(() => {
      const [key, value] = setEnvVar.mock.calls.at(-1) ?? []
      expect(key).toBe('ALIBABA_CODING_PLAN_CN_API_KEY')
      expect(value).toBe('cn-tier-secret')
      expect(setEnvVar).not.toHaveBeenCalledWith('DASHSCOPE_API_KEY', expect.anything(), expect.anything())
    })
  })

  it('clears the shared reveal when a namespaced provider-card draft is saved', async () => {
    const varKey = 'DASHSCOPE_API_KEY'
    const editKey = `Qwen Cloud:${varKey}`
    getEnvVars.mockResolvedValue({
      [varKey]: keyVar({ is_set: true, redacted_value: '••••••••' })
    })

    const { useEnvCredentials } = await import('./env-credentials')
    const state = { current: null as null | ReturnType<typeof useEnvCredentials> }

    function Harness() {
      state.current = useEnvCredentials()

      return null
    }

    render(<Harness />)
    await waitFor(() => expect(state.current?.vars).not.toBeNull())

    await act(async () => {
      await Promise.resolve(state.current!.rowProps.onReveal(varKey))
    })
    expect(state.current!.rowProps.revealed[varKey]).toBe('old-secret')

    act(() => {
      state.current!.rowProps.setEdits(current => ({ ...current, [editKey]: 'new-secret' }))
    })
    await waitFor(() => expect(state.current!.rowProps.edits[editKey]).toBe('new-secret'))

    await act(async () => {
      await Promise.resolve(state.current!.rowProps.onSave(varKey, editKey))
    })

    expect(setEnvVar).toHaveBeenCalledWith(varKey, 'new-secret', undefined)
    expect(state.current!.rowProps.edits[editKey]).toBeUndefined()
    expect(state.current!.rowProps.revealed[varKey]).toBeUndefined()
  })

  it('orders API-key providers by priority then name, and filters them via search', async () => {
    // These three providers have no curated PROVIDER_GROUPS priority, so they
    // share the default priority and fall back to alphabetical among themselves
    // (Acme, Middle, Zebra) — exercising the name tiebreak of the priority sort.
    getEnvVars.mockResolvedValue({
      ZEBRA_API_KEY: keyVar({ provider: 'zebra', provider_label: 'Zebra' }),
      ACME_API_KEY: keyVar({ provider: 'acme', provider_label: 'Acme' }),
      MIDDLE_API_KEY: keyVar({ provider: 'middle', provider_label: 'Middle' })
    })
    render(<ProvidersSettings onClose={vi.fn()} onViewChange={vi.fn()} view="keys" />)

    // Equal priority → alphabetical tiebreak: Acme, Middle, Zebra.
    await screen.findByText('Acme')
    const labels = screen.getAllByText(/Acme|Middle|Zebra/).map(el => el.textContent)
    expect(labels).toEqual(['Acme', 'Middle', 'Zebra'])

    // Typing narrows the list to matching providers only.
    const search = screen.getByPlaceholderText('Search providers…')
    await act(async () => {
      fireEvent.change(search, { target: { value: 'mid' } })
    })

    await waitFor(() => expect(screen.queryByText('Acme')).toBeNull())
    expect(screen.getByText('Middle')).toBeTruthy()
    expect(screen.queryByText('Zebra')).toBeNull()

    // A non-matching query shows the empty-state copy.
    await act(async () => {
      fireEvent.change(search, { target: { value: 'nonesuch-xyz' } })
    })
    expect(await screen.findByText('No providers match your search.')).toBeTruthy()
  })

  it('expands and scrolls to the provider named by a ?key= deep link', async () => {
    Element.prototype.scrollIntoView = vi.fn()
    getEnvVars.mockResolvedValue({
      ACME_API_KEY: keyVar({ description: 'Acme blurb', provider: 'acme', provider_label: 'Acme' }),
      ZEBRA_API_KEY: keyVar({ description: 'Zebra blurb', provider: 'zebra', provider_label: 'Zebra' })
    })
    render(
      <MemoryRouter initialEntries={['/settings?tab=providers&pview=keys&key=ZEBRA_API_KEY']}>
        <ProvidersSettings onClose={vi.fn()} onViewChange={vi.fn()} view="keys" />
      </MemoryRouter>
    )

    expect(await screen.findByText('Zebra blurb')).toBeTruthy()
    expect(screen.queryByText('Acme blurb')).toBeNull()
    await waitFor(() => expect(Element.prototype.scrollIntoView).toHaveBeenCalled())
  })

  it('offers a Local / custom endpoint entry in the API-keys tab that opens the custom-endpoint flow', async () => {
    // Regression: the composer pill and the providers "have an API key"
    // affordance both dead-end on the env-var-driven key catalog, which never
    // lists a custom endpoint — so without this row there is no reachable
    // Desktop GUI path to add one. See issue #62817.
    getEnvVars.mockResolvedValue({})
    render(<ProvidersSettings onClose={vi.fn()} onViewChange={vi.fn()} view="keys" />)

    const row = await screen.findByText('Local / custom endpoint')

    fireEvent.click(row)

    await waitFor(() => expect(startManualLocalEndpoint).toHaveBeenCalledWith(null))
  })

  it('adds a custom API key for a relay from the API-keys page', async () => {
    render(<ProvidersSettings onClose={vi.fn()} onViewChange={vi.fn()} view="keys" />)

    fireEvent.click(await screen.findByText('Add custom API key'))

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'My relay' } })
    fireEvent.change(screen.getByLabelText('API Base URL'), { target: { value: 'https://relay.example/v1' } })
    fireEvent.change(screen.getByLabelText('API Key'), { target: { value: 'sk-relay' } })
    fireEvent.change(screen.getByLabelText('Default Model'), { target: { value: 'deepseek-chat' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => {
      expect(saveCustomEndpoint).toHaveBeenCalled()

      expect(saveCustomEndpoint.mock.calls.at(-1)?.[0]).toEqual(
        expect.objectContaining({
          api_key: 'sk-relay',
          base_url: 'https://relay.example/v1',
          model: 'deepseek-chat',
          name: 'My relay'
        })
      )
    })
  })

  it('fetches the model list for a custom API key', async () => {
    render(<ProvidersSettings onClose={vi.fn()} onViewChange={vi.fn()} view="keys" />)

    fireEvent.click(await screen.findByText('Add custom API key'))
    fireEvent.change(screen.getByLabelText('API Base URL'), { target: { value: 'https://relay.example/v1' } })
    fireEvent.change(screen.getByLabelText('API Key'), { target: { value: 'sk-relay' } })
    fireEvent.click(screen.getByRole('button', { name: 'Fetch models' }))

    await waitFor(() => expect(validateCustomEndpoint).toHaveBeenCalled())
    await waitFor(() =>
      expect((screen.getByLabelText('Default Model') as HTMLInputElement).value).toBe('deepseek-chat')
    )
  })
})
