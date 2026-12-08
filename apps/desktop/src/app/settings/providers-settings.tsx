import { useStore } from '@nanostores/react'
import type { ReactNode } from 'react'
import { useEffect, useMemo, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { RowButton } from '@/components/ui/row-button'
import { SearchField } from '@/components/ui/search-field'
import { SegmentedControl } from '@/components/ui/segmented-control'
import { getCustomEndpoints, saveCustomEndpoint, validateCustomEndpoint } from '@/hermes'
import { useI18n } from '@/i18n'
import { ChevronRight, Loader2, Plus, RefreshCw, Save } from '@/lib/icons'
import { normalize } from '@/lib/text'
import { cn } from '@/lib/utils'
import { $localModelsEnabled } from '@/store/local-models-flag'
import { startManualLocalEndpoint } from '@/store/onboarding'
import { $settingsRequestProfile } from '@/store/settings-scope'
import { usePortalShell } from '@/store/shell-variant'
import { notify, notifyError } from '@/store/notifications'
import type { CustomEndpoint, CustomEndpointApiMode, EnvVarInfo } from '@/types/hermes'

import { ComboboxInput } from './combobox-input'
import { isKeyVar, type KeyRowProps, ProviderKeyRows } from './credential-key-ui'
import { CustomEndpointsSettings } from './custom-endpoints-settings'
import { useEnvCredentials } from './env-credentials'
import { providerGroup, providerMeta, providerPriority } from './helpers'
import { LocalModelsSettings } from './local-models-settings'
import { SettingsContent, SettingsSkeleton } from './primitives'
import { SettingsProfileScope, useSettingsRequestScope } from './profile-scope'
import {
  SettingsAddRow,
  SettingsCard,
  SettingsCardSkeleton,
  SettingsEmptyRow,
  SettingsGroup,
  SettingsOverview
} from './settings-card'
import { useSettingsPagesCopy } from './settings-pages-copy'
import { SettingsSubviewTabs } from './settings-subview-tabs'
import { useDeepLinkHighlight } from './use-deep-link-highlight'

// Sub-views surfaced as a sidebar subnav: the API-key catalog (which also takes
// custom/relay keys), full custom-endpoint configuration, then local models
// when the launch flag allows them.
export const PROVIDER_VIEWS = ['keys', 'custom-endpoints', 'local'] as const

export type ProviderView = (typeof PROVIDER_VIEWS)[number]

// Group the env catalog by provider — one ListRow per vendor plus optional
// advanced overrides (base URL, region, etc.). Groups without a key field are
// skipped.
//
// Grouping key precedence:
//   1. Backend `provider_label` / `provider` (from the unified provider catalog
//      in hermes_cli/provider_catalog.py) — the SAME provider identity
//      `hermes model` uses. This is authoritative: a provider tagged by the
//      backend always renders a card, even with no PROVIDER_GROUPS row.
//   2. Desktop prefix match (`providerGroup`) — legacy fallback for provider
//      env vars that predate the backend tagging.
// Only entries that resolve to neither (the "Other" bucket) are skipped.
const providerKeyElementId = (name: string) => `provider-key-${name.replace(/\W+/g, '-')}`

function buildProviderKeyGroups(vars: Record<string, EnvVarInfo>): ProviderKeyGroup[] {
  const buckets = new Map<string, [string, EnvVarInfo][]>()

  for (const [key, info] of Object.entries(vars)) {
    if (info.category !== 'provider') {
      continue
    }

    // The Zero distribution has no Nous Portal subscription; never surface its key group even
    // if an old .env still carries a NOUS_* variable.
    if (key.startsWith('NOUS_')) {
      continue
    }

    // A shared credential (for example DASHSCOPE_API_KEY) can belong to more
    // than one built-in route. Expand its provider profiles into card-scoped
    // rows while keeping the same env-var key for save/remove operations.
    const scopedInfos = info.provider_profiles?.length
      ? info.provider_profiles.map(profile => ({
          ...info,
          description: profile.description || info.description,
          provider: profile.provider,
          provider_label: profile.provider_label,
          provider_primary: profile.primary,
          url: profile.url ?? info.url
        }))
      : [info]

    for (const scopedInfo of scopedInfos) {
      // Prefer the backend-supplied provider label/id so the Keys tab groups by
      // the same identity the CLI picker uses; fall back to the prefix guess.
      const name = scopedInfo.provider_label?.trim() || scopedInfo.provider?.trim() || providerGroup(key)

      if (name === 'Other') {
        continue
      }

      buckets.set(name, [...(buckets.get(name) ?? []), [key, scopedInfo]])
    }
  }

  const groups: ProviderKeyGroup[] = []

  for (const [name, entries] of buckets) {
    const primary =
      entries.find(([k, i]) => i.provider_primary && isKeyVar(k, i)) ??
      entries.find(([k, i]) => !i.advanced && isKeyVar(k, i)) ??
      entries.find(([k, i]) => isKeyVar(k, i))

    if (!primary) {
      continue
    }

    // Presentation overlay (priority, blurb, docs) is keyed by the prefix-based
    // group name; when the backend introduced this provider it may have no
    // overlay entry, so fall back to the backend/env metadata for display.
    const meta = providerMeta(name)

    groups.push({
      // Advanced = the provider's non-key knobs (base URL, region, deployment).
      // Skip redundant alias key vars (e.g. ANTHROPIC_TOKEN vs ANTHROPIC_API_KEY)
      // so we never render a second "Paste key" input — unless one is already
      // set, in which case keep it visible so it stays clearable.
      advanced: entries
        .filter(([k, i]) => k !== primary[0] && (!isKeyVar(k, i) || i.is_set))
        .sort(([a], [b]) => a.localeCompare(b)),
      description: meta?.description ?? primary[1].description,
      docsUrl: meta?.docsUrl ?? primary[1].url ?? undefined,
      hasAnySet: entries.some(([, i]) => i.is_set),
      name,
      primary,
      priority: providerPriority(name)
    })
  }

  return groups.sort((a, b) => a.priority - b.priority || a.name.localeCompare(b.name))
}

function NoProviderKeys() {
  const { t } = useI18n()

  return (
    <div className="grid min-h-32 place-items-center px-4 py-8 text-center text-[length:var(--conversation-caption-font-size)] text-muted-foreground">
      {t.settings.providers.noProviderKeys}
    </div>
  )
}

// Surfaces the "Local / custom endpoint" entry point directly in the API-keys
// tab so users can add any OpenAI-compatible endpoint (Zyphra, vLLM, Ollama…)
// from the GUI. The composer pill and the providers "have an API key" affordance
// both dead-end on the env-var-driven key catalog, which never lists a custom
// endpoint — so without this row there is no reachable Desktop path to it.
// The whole row is the button so the click target and a11y focus match the
// visible area (the chevron + gutter are inside the button, not beside it).
// Pass reason: null — the onboarding overlay renders an unmapped reason string
// verbatim as a banner (see ReasonNotice in onboarding/index.tsx), and we don't
// want a raw identifier like "providers-keys-tab" showing as literal text.
function LocalEndpointRow({ onOpen }: { onOpen: (reason: null | string) => void }) {
  const { t } = useI18n()
  const redesign = usePortalShell()
  const copy = t.settings.providers.localEndpoint

  return (
    <RowButton
      className={cn(
        'group grid grid-cols-[minmax(0,1fr)_auto] items-center gap-1 text-left transition-colors',
        redesign
          ? 'portal-row-bleed-hover w-full py-2.5'
          : 'w-full rounded-[6px] px-3 py-2.5 hover:bg-(--ui-control-hover-background)'
      )}
      onClick={() => onOpen(null)}
    >
      <div className="flex min-w-0 flex-col gap-0.5">
        <span className="truncate text-[length:var(--conversation-text-font-size)] font-semibold">{copy.title}</span>
        <span className="truncate text-[length:var(--conversation-caption-font-size)] leading-5 text-muted-foreground">
          {copy.description}
        </span>
      </div>
      <ChevronRight className="size-4 text-muted-foreground transition group-hover:text-foreground" />
    </RowButton>
  )
}

// A custom API key for a relay/aggregator is a provider entry underneath: the
// key alone is useless without its base URL and a model, so this section asks
// for those three things and saves through the custom-endpoint API. Full
// endpoint controls stay on the separate Custom Endpoints page.
function CustomApiKeySection({ profile }: { profile: null | string | undefined }) {
  const { t } = useI18n()
  const ce = t.settings.customEndpoints
  const copy = t.settings.providers.customApiKey
  const [endpoints, setEndpoints] = useState<CustomEndpoint[] | null>(null)
  const [open, setOpen] = useState(false)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [discoveredModels, setDiscoveredModels] = useState<string[]>([])
  const [form, setForm] = useState<{
    apiKey: string
    apiMode: CustomEndpointApiMode
    baseUrl: string
    model: string
    name: string
  }>({ apiKey: '', apiMode: '', baseUrl: '', model: '', name: '' })

  const apiModeOptions: readonly { id: CustomEndpointApiMode; label: string }[] = [
    { id: '', label: ce.autoDetect },
    { id: 'chat_completions', label: 'Chat Completions' },
    { id: 'codex_responses', label: 'Responses API' },
    { id: 'anthropic_messages', label: 'Anthropic Messages' }
  ]
  const modelOptions = Array.from(new Set([...discoveredModels, form.model].filter(Boolean)))

  useEffect(() => {
    let cancelled = false

    setEndpoints(null)
    getCustomEndpoints(profile)
      .then(data => {
        if (!cancelled) {
          setEndpoints(data.endpoints)
        }
      })
      .catch(() => {
        if (!cancelled) {
          setEndpoints([])
        }
      })

    return () => {
      cancelled = true
    }
  }, [profile])

  const canSave = form.name.trim() && form.baseUrl.trim() && form.model.trim()

  const save = async () => {
    if (!canSave) {
      return
    }

    setSaving(true)

    try {
      const data = await saveCustomEndpoint(
        {
          api_key: form.apiKey.trim() || undefined,
          api_mode: form.apiMode,
          base_url: form.baseUrl.trim(),
          discover_models: discoveredModels.length > 0,
          model: form.model.trim(),
          models: discoveredModels.length ? discoveredModels : undefined,
          name: form.name.trim()
        },
        profile
      )

      setEndpoints(data.endpoints)
      setDiscoveredModels([])
      setForm({ apiKey: '', apiMode: '', baseUrl: '', model: '', name: '' })
      setOpen(false)
      notify({ kind: 'success', message: copy.saved })
    } catch (error) {
      notifyError(error, copy.saveFailed)
    } finally {
      setSaving(false)
    }
  }

  const fetchModels = async () => {
    if (!form.baseUrl.trim() || testing) {
      return
    }

    setTesting(true)

    try {
      const response = await validateCustomEndpoint(
        {
          api_key: form.apiKey.trim() || undefined,
          api_mode: form.apiMode,
          base_url: form.baseUrl.trim(),
          model: form.model.trim(),
          name: form.name.trim() || form.baseUrl.trim()
        },
        profile
      )

      if (response.ok) {
        setDiscoveredModels(response.models)

        // Persist the URL that actually served /models, not the bare root the
        // user may have typed (chat requests would 404 against that root).
        const resolved = response.resolved_base_url?.trim()

        if (resolved && resolved !== form.baseUrl.trim().replace(/\/+$/, '')) {
          setForm(current => ({ ...current, baseUrl: resolved }))
        }

        if (!form.model.trim() && response.models[0]) {
          setForm(current => ({ ...current, model: response.models[0] }))
        }

        notify({
          kind: 'success',
          message: response.models.length
            ? ce.endpointReachableModels(ce.endpointReachable, response.models.length)
            : ce.endpointReachable
        })
      } else {
        notify({
          kind: response.reachable ? 'warning' : 'error',
          message: response.message || ce.endpointValidationFailed
        })
      }
    } catch (error) {
      notifyError(error, ce.validationFailed)
    } finally {
      setTesting(false)
    }
  }

  return (
    <div className="grid gap-2">
      <RowButton
        className="group grid grid-cols-[minmax(0,1fr)_auto] items-center gap-1 rounded-[6px] px-3 py-2.5 text-left transition-colors hover:bg-(--ui-control-hover-background)"
        onClick={() => setOpen(current => !current)}
      >
        <div className="flex min-w-0 flex-col gap-0.5">
          <span className="truncate text-[length:var(--conversation-text-font-size)] font-semibold">{copy.add}</span>
          <span className="truncate text-[length:var(--conversation-caption-font-size)] leading-5 text-muted-foreground">
            {copy.description}
          </span>
        </div>
        <Plus className="size-4 text-muted-foreground transition group-hover:text-foreground" />
      </RowButton>

      {endpoints && endpoints.length > 0 && (
        <div className="grid gap-1">
          {endpoints.map(endpoint => (
            <div
              className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-[6px] border border-border/50 px-3 py-2 text-xs"
              key={endpoint.id}
            >
              <span className="font-medium text-foreground">{endpoint.name}</span>
              <span className="min-w-0 truncate font-mono text-muted-foreground">{endpoint.base_url}</span>
              <span className="text-muted-foreground">{endpoint.model}</span>
              {endpoint.has_api_key && <span className="text-muted-foreground">{copy.keySet}</span>}
            </div>
          ))}
        </div>
      )}

      {open && (
        <div className="grid gap-3 rounded-[6px] border border-border/50 p-3">
          <label className="grid gap-1.5 text-xs text-muted-foreground">
            {copy.name}
            <Input
              onChange={event => setForm(current => ({ ...current, name: event.target.value }))}
              value={form.name}
            />
          </label>
          <label className="grid gap-1.5 text-xs text-muted-foreground">
            {copy.baseUrl}
            <Input
              onChange={event => {
                setDiscoveredModels([])
                setForm(current => ({ ...current, baseUrl: event.target.value }))
              }}
              placeholder="https://relay.example.com/v1"
              value={form.baseUrl}
            />
          </label>
          <label className="grid gap-1.5 text-xs text-muted-foreground">
            {copy.apiKey}
            <Input
              onChange={event => {
                setDiscoveredModels([])
                setForm(current => ({ ...current, apiKey: event.target.value }))
              }}
              placeholder="sk-..."
              type="password"
              value={form.apiKey}
            />
          </label>
          <fieldset className="grid min-w-0 gap-1.5 text-xs text-muted-foreground">
            <legend className="mb-1.5">{ce.apiMode}</legend>
            <SegmentedControl
              className="w-full max-w-full"
              onChange={apiMode => {
                setDiscoveredModels([])
                setForm(current => ({ ...current, apiMode }))
              }}
              options={apiModeOptions}
              value={form.apiMode}
            />
          </fieldset>
          <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end">
            <label className="grid gap-1.5 text-xs text-muted-foreground">
              {copy.model}
              <ComboboxInput
                onChange={model => setForm(current => ({ ...current, model }))}
                options={modelOptions}
                placeholder="deepseek-chat"
                value={form.model}
              />
            </label>
            <Button
              disabled={!form.baseUrl.trim() || testing}
              onClick={() => void fetchModels()}
              variant="outline"
            >
              {testing ? <Loader2 className="animate-spin" /> : <RefreshCw />}
              {copy.fetchModels}
            </Button>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button disabled={!canSave || saving} onClick={() => void save()}>
              {saving ? <Loader2 className="animate-spin" /> : <Save />}
              {copy.save}
            </Button>
            <Button
              onClick={() => {
                setOpen(false)
                setDiscoveredModels([])
                setForm({ apiKey: '', apiMode: '', baseUrl: '', model: '', name: '' })
              }}
              variant="ghost"
            >
              {copy.cancel}
            </Button>
          </div>
        </div>
      )}
    </div>
  )
}

export function ProvidersSettings({
  onConfigSaved,
  onMainModelChanged,
  onViewChange,
  showViewSwitcher = false,
  view
}: ProvidersSettingsProps) {
  const { t } = useI18n()
  const redesign = usePortalShell()
  const scopeProfile = useStore($settingsRequestProfile)
  const requestScope = useSettingsRequestScope(scopeProfile)
  const { rowProps, vars } = useEnvCredentials(scopeProfile)
  const [openProvider, setOpenProvider] = useState<null | string>(null)
  // Free-text filter for the API-keys view (provider name / env-var key / desc).
  const [keyQuery, setKeyQuery] = useState('')

  const keyGroupByEnv = useMemo(() => {
    const byEnv = new Map<string, string>()

    for (const group of vars ? buildProviderKeyGroups(vars) : []) {
      for (const [key] of [group.primary, ...group.advanced]) {
        byEnv.set(key, group.name)
      }
    }

    return byEnv
  }, [vars])

  const apiKeysShown = view === 'keys'

  // Deep link from a rejected-key error card (?pview=keys&key=<ENV_KEY>):
  // clear the filter, expand that provider's card and scroll to it.
  useDeepLinkHighlight({
    elementId: key => providerKeyElementId(keyGroupByEnv.get(key) ?? ''),
    onResolve: key => {
      setKeyQuery('')
      setOpenProvider(keyGroupByEnv.get(key) ?? null)
    },
    param: 'key',
    ready: key => apiKeysShown && keyGroupByEnv.has(key)
  })

  if (!vars) {
    return <SettingsSkeleton search sections={[{ rows: 6 }]} />
  }

  const keyGroups = buildProviderKeyGroups(vars)
  const viewTabs = redesign && showViewSwitcher ? (
    <SettingsSubviewTabs
      label={t.settings.nav.providers}
      onChange={onViewChange}
      tabs={[
        { id: 'keys', label: t.settings.nav.providerApiKeys },
        { id: 'custom-endpoints', label: t.settings.nav.providerCustomEndpoints },
        ...($localModelsEnabled.get()
          ? [{ id: 'local' as const, label: t.settings.nav.providerLocalModels }]
          : [])
      ]}
      value={view}
    />
  ) : null

  if (apiKeysShown && redesign) {
    return (
      <RedesignProviderKeys
        header={viewTabs}
        keyGroups={keyGroups}
        onLocalEndpoint={() => startManualLocalEndpoint(null, requestScope)}
        onQueryChange={setKeyQuery}
        onToggle={name => setOpenProvider(prev => (prev === name ? null : name))}
        openProvider={openProvider}
        profile={scopeProfile}
        query={keyQuery}
        rowProps={rowProps}
      />
    )
  }

  if (apiKeysShown) {
    const q = normalize(keyQuery)

    const visibleGroups = q
      ? keyGroups.filter(group => {
          const haystack = [group.name, group.description ?? '', group.primary[0], ...group.advanced.map(([k]) => k)]

          return haystack.some(s => s.toLowerCase().includes(q))
        })
      : keyGroups

    return (
      <SettingsContent>
        {viewTabs}
        <SettingsProfileScope className="mb-5" />
        <CustomApiKeySection profile={scopeProfile} />
        <LocalEndpointRow onOpen={reason => startManualLocalEndpoint(reason, requestScope)} />
        {keyGroups.length > 0 ? (
          <div className="grid gap-3">
            <SearchField
              aria-label={t.settings.providers.searchKeys}
              containerClassName="w-full"
              onChange={setKeyQuery}
              placeholder={t.settings.providers.searchKeys}
              value={keyQuery}
            />
            {visibleGroups.length > 0 ? (
              <div className="grid gap-2">
                {visibleGroups.map(group => (
                  <div className="scroll-mt-6 rounded-[6px]" id={providerKeyElementId(group.name)} key={group.name}>
                    <ProviderKeyRows
                      expanded={openProvider === group.name}
                      group={group}
                      onExpand={() => setOpenProvider(group.name)}
                      onToggle={() => setOpenProvider(prev => (prev === group.name ? null : group.name))}
                      rowProps={rowProps}
                    />
                  </div>
                ))}
              </div>
            ) : (
              <div className="grid min-h-24 place-items-center px-4 py-6 text-center text-[length:var(--conversation-caption-font-size)] text-muted-foreground">
                {t.settings.providers.noKeysMatch}
              </div>
            )}
          </div>
        ) : (
          <NoProviderKeys />
        )}
      </SettingsContent>
    )
  }

  if (view === 'custom-endpoints') {
    return (
      <CustomEndpointsSettings
        header={viewTabs}
        onConfigSaved={onConfigSaved}
        onMainModelChanged={onMainModelChanged}
      />
    )
  }

  if (view === 'local') {
    // Strict --local gate: without the launch flag the pane doesn't render
    // even when local models are configured; a stale ?pview=local deep link
    // falls through to the custom-endpoint controls below.
    if ($localModelsEnabled.get()) {
      return <LocalModelsSettings header={viewTabs} />
    }
  }

  // Zero fork: no OAuth accounts view. Anything else (an old ?pview=accounts link) lands on the
  // full custom-endpoint controls.
  return (
    <CustomEndpointsSettings
      header={viewTabs}
      onConfigSaved={onConfigSaved}
      onMainModelChanged={onMainModelChanged}
    />
  )
}

function matchesKeyQuery(group: ProviderKeyGroup, q: string): boolean {
  const haystack = [group.name, group.description ?? '', group.primary[0], ...group.advanced.map(([k]) => k)]

  return haystack.some(s => s.toLowerCase().includes(q))
}

interface RedesignProviderKeysProps {
  header?: ReactNode
  keyGroups: ProviderKeyGroup[]
  openProvider: null | string
  profile: null | string | undefined
  query: string
  rowProps: KeyRowProps
  onLocalEndpoint: () => void
  onQueryChange: (query: string) => void
  onToggle: (name: string) => void
}

/** API keys in the redesign (895:21016): the providers that have a key, as one card ending in
 *  "+ Add key", which opens the searchable list of every other provider (and the custom endpoint). */
function RedesignProviderKeys({
  header,
  keyGroups,
  openProvider,
  profile,
  query,
  rowProps,
  onLocalEndpoint,
  onQueryChange,
  onToggle
}: RedesignProviderKeysProps) {
  const { t } = useI18n()
  const pages = useSettingsPagesCopy()
  const [adding, setAdding] = useState(false)
  const set = keyGroups.filter(group => group.hasAnySet)
  const q = normalize(query)
  const others = keyGroups.filter(group => !group.hasAnySet && (!q || matchesKeyQuery(group, q)))
  // A deep link (?key=) or search hit on a provider without a key opens the list it lives in.
  const showOthers = adding || keyGroups.some(group => !group.hasAnySet && group.name === openProvider)

  const rows = (groups: ProviderKeyGroup[]) =>
    groups.map(group => (
      <div className="scroll-mt-6" id={providerKeyElementId(group.name)} key={group.name}>
        <ProviderKeyRows
          expanded={openProvider === group.name}
          group={group}
          onExpand={() => openProvider !== group.name && onToggle(group.name)}
          onToggle={() => onToggle(group.name)}
          rowProps={rowProps}
        />
      </div>
    ))

  return (
    <SettingsContent>
      {header}
      <SettingsProfileScope className="mb-5" />
      {/* Zero fork: relay / custom API keys stay on the redesign page too. */}
      <CustomApiKeySection profile={profile} />
      <SettingsOverview>
        <SettingsCard className="provider-keys-card">
          {set.length === 0 && <SettingsEmptyRow title={t.settings.providers.noProviderKeys} />}
          {rows(set)}
          <SettingsAddRow aria-expanded={showOthers} onClick={() => setAdding(!showOthers)}>
            {pages.providers.addKey}
          </SettingsAddRow>
        </SettingsCard>
        {showOthers && (
          <div className="grid gap-3">
            <SearchField
              aria-label={t.settings.providers.searchKeys}
              containerClassName="w-full"
              escapeClears
              onChange={onQueryChange}
              placeholder={t.settings.providers.searchKeys}
              value={query}
            />
            <SettingsCard className="provider-keys-card">
              <LocalEndpointRow onOpen={onLocalEndpoint} />
              {others.length > 0 ? rows(others) : <SettingsEmptyRow title={t.settings.providers.noKeysMatch} />}
            </SettingsCard>
          </div>
        )}
      </SettingsOverview>
    </SettingsContent>
  )
}

interface ProviderKeyGroup {
  advanced: [string, EnvVarInfo][]
  description?: string
  docsUrl?: string
  hasAnySet: boolean
  name: string
  primary: [string, EnvVarInfo]
  priority: number
}

interface ProvidersSettingsProps {
  /** The caller already renders the group heading (Agent Settings' Accounts section). */
  embedded?: boolean
  onClose: () => void
  onConfigSaved?: () => void
  onMainModelChanged?: (provider: string, model: string) => void
  onViewChange: (view: ProviderView) => void
  /** Standalone redesign page: the visible stand-in for the hidden sidebar's provider sub-nav. */
  showViewSwitcher?: boolean
  view: ProviderView
}
