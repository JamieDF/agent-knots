import { useCallback, useEffect, useState } from 'react'
import { Badge, Card, Dialog, Field, Seg, inputStyle } from '../../components/primitives'
import { ProviderLogo } from '../../components/ProviderLogo'
import { ProviderSetupFlow, type ProviderSetupResult } from '../../components/ProviderSetupFlow'
import {
  addProvider, copyEnvProvider, deleteProvider, fetchModelHealth, fetchProviderModels, fetchSettings, fetchWorkflows,
  probeProviderModels, saveRouting, setDefaultProvider, updateProvider, updateRole,
  type ModelHealth, type ProviderInfo, type ProviderModel, type RoleInfo, type Routing,
} from '../../lib/api'
import { isLocalBaseUrl } from '../../lib/providerPresets'
import { FormDialog } from './shared'

export function ProvidersCard() {
  const [providers, setProviders] = useState<ProviderInfo[]>([])
  const [routing, setRouting] = useState<Routing>({ lead: '', lead_model: '', agents: '', agent_model: '', offline: 'try' })
  const [health, setHealth] = useState<ModelHealth[]>([])
  const [modelsByProvider, setModelsByProvider] = useState<Record<string, ProviderModel[]>>({})
  const [testing, setTesting] = useState(false)
  const [showAdd, setShowAdd] = useState(false)
  const [editing, setEditing] = useState<ProviderInfo | null>(null)

  const loadModels = useCallback(async (list: ProviderInfo[]) => {
    const entries = await Promise.all(
      list
        .filter(p => !p.from_env && (p.key_set || isLocalBaseUrl(p.base_url)))
        .map(async p => {
          try {
            const res = await fetchProviderModels(p.name)
            return [p.name, [...res.models].sort((a, b) => a.id.localeCompare(b.id))] as const
          } catch {
            return [p.name, [] as ProviderModel[]] as const
          }
        }),
    )
    setModelsByProvider(prev => {
      const next = { ...prev }
      for (const [name, list] of entries) {
        if (list.length > 0 || !(name in next)) next[name] = list
      }
      return next
    })
  }, [])

  const load = useCallback(() => {
    fetchSettings().then(s => {
      setProviders(s.providers)
      if (s.routing) setRouting(s.routing)
      loadModels(s.providers)
    }).catch(() => {})
  }, [loadModels])

  const check = useCallback(async (refresh = false) => {
    setTesting(refresh)
    try { setHealth((await fetchModelHealth(refresh)).models) } catch { /* keep the last answer */ }
    setTesting(false)
  }, [])

  useEffect(() => { load(); check() }, [load, check])

  const handleSetDefault = async (name: string) => { await setDefaultProvider(name); load(); check(true) }
  const handleDelete = async (name: string) => {
    try {
      await deleteProvider(name)
    } catch (e) {
      console.warn(`Failed to delete provider "${name}":`, e)
    }
    load()
  }

  // With no saved providers, agents run on the one set in the
  // environment; health reports it as "primary".
  const fromEnv = providers.length === 0 ? health : []

  return (
    <>
      {/* 1. Providers (connections & credentials) */}
      <Card style={{ padding: 0, overflow: 'hidden' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '14px 16px', flexWrap: 'wrap' }}>
          <div style={{ flex: '1 1 260px', minWidth: 0 }}>
            <div style={{ fontWeight: 600, fontSize: 16, color: 'var(--ink)', fontFamily: 'var(--font-head)' }}>
              Providers <span style={{ fontSize: 13, fontWeight: 500, color: 'var(--mut)' }}>· {providers.length || fromEnv.length}</span>
            </div>
            <div style={{ fontSize: 13, color: 'var(--mut)', marginTop: 2 }}>
              Connect a cloud API or local server once. Available models are discovered from each provider and selected below.
            </div>
          </div>
          <button
            className="btn-ghost btn-small"
            onClick={() => { check(true); loadModels(providers) }}
            disabled={testing}
            style={{ color: 'var(--acc)' }}
          >
            {testing ? 'Testing…' : 'Test all'}
          </button>
          <button className="btn-primary btn-small" onClick={() => setShowAdd(true)}>+ Add provider</button>
        </div>
        <div role="list" aria-label="Providers">
          {fromEnv.map(m => (
            <ProviderRow key={m.name} name={m.name} model={m.model} url={m.host} isDefault health={m}
              note="Set by environment variables. Add a provider to manage it here." />
          ))}
          {providers.map(p => {
            const h = health.find(x => x.name === p.name)
            const local = isLocalBaseUrl(p.base_url)
            const discovered = modelsByProvider[p.name]
            const note = p.from_env
              ? 'From environment variables'
              : local && !p.key_set
                ? 'Local server · no key needed'
                : !p.key_set
                  ? 'No API key set'
                  : undefined
            return (
              <ProviderRow
                key={p.name}
                name={p.name}
                model={p.model}
                url={p.base_url || 'https://api.openai.com/v1'}
                isDefault={p.is_default}
                health={h}
                modelCount={discovered?.length}
                note={note}
                warn={!p.from_env && !local && !p.key_set}
              >
                {!p.is_default && (
                  <button className="btn-ghost btn-small" onClick={() => handleSetDefault(p.name)} style={{ color: 'var(--acc)' }}>
                    Make default
                  </button>
                )}
                <button className="btn-secondary btn-small" onClick={() => setEditing(p)} style={{ minWidth: 100, justifyContent: 'center' }}>
                  {p.from_env ? 'Copy to edit' : 'Edit'}
                </button>
              </ProviderRow>
            )
          })}
          {providers.length === 0 && fromEnv.length === 0 && (
            <div style={{ padding: '20px 16px', fontSize: 13, color: 'var(--mut)', borderTop: 'var(--bw) solid var(--line)' }}>
              No providers connected yet. Click <strong>+ Add provider</strong> to connect one and discover its models.
            </div>
          )}
        </div>
      </Card>

      {/* 2. Models & routing (separated from provider credentials) */}
      {providers.length > 0 && (
        <ModelsAndRoutingCard
          providers={providers}
          routing={routing}
          modelsByProvider={modelsByProvider}
          onRoutingChange={r => setRouting(r)}
          onDefaultChange={() => { load(); check(true) }}
        />
      )}

      <AddProviderDialog
        open={showAdd}
        existingNames={providers.map(p => p.name)}
        onClose={() => setShowAdd(false)}
        onSaved={() => { setShowAdd(false); load(); check(true) }}
      />
      {editing && (
        <EditProviderDialog
          provider={editing}
          names={providers.map(p => p.name)}
          initialModels={modelsByProvider[editing.name] ?? []}
          onClose={() => setEditing(null)}
          onSaved={() => { setEditing(null); load(); check(true) }}
          onDelete={() => { const n = editing.name; setEditing(null); handleDelete(n).then(() => check(true)) }}
        />
      )}
    </>
  )
}

function HealthBadge({ h }: { h?: ModelHealth }) {
  if (!h) return <Badge tone="mut">not checked</Badge>
  return h.state === 'online' ? <Badge tone="ok">● online</Badge> : <Badge tone={h.state === 'offline' ? 'err' : 'warn'}>✕ {h.state}</Badge>
}

/** One provider connection row: brand logo, name & endpoint, discovered
 * model count, live health, and connection actions. */
function ProviderRow({ name, model, url, isDefault, health, modelCount, note, warn, children }: {
  name: string; model: string; url: string; isDefault: boolean; health?: ModelHealth
  modelCount?: number; note?: string; warn?: boolean; children?: React.ReactNode
}) {
  return (
    <div role="listitem" className="provider-row">
      <ProviderLogo provider={name} baseUrl={url} size={36} />
      <div style={{ flex: '1 1 220px', minWidth: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <span style={{ fontWeight: 600, fontSize: 14.5, color: 'var(--ink)', overflowWrap: 'anywhere' }}>{name}</span>
          {isDefault && <Badge tone="ok">default</Badge>}
          {typeof modelCount === 'number' && modelCount > 0 && (
            <Badge tone="mut">{modelCount} model{modelCount === 1 ? '' : 's'}</Badge>
          )}
        </div>
        <div style={{ fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--ink2)', marginTop: 2, overflowWrap: 'anywhere' }}>{model}</div>
        <div style={{ fontFamily: 'var(--font-mono)', fontSize: 11.5, color: 'var(--mut)', overflowWrap: 'anywhere' }}>
          {url}{note && <span style={{ fontFamily: 'var(--font-body, inherit)', color: warn ? 'var(--warn-ink)' : 'var(--mut)' }}> · {note}</span>}
        </div>
      </div>
      <div className="provider-health" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <HealthBadge h={health} />
        {health?.state === 'online' && <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11.5, color: 'var(--mut)' }}>{health.latency_ms} ms</span>}
      </div>
      {children && <div className="provider-actions">{children}</div>}
    </div>
  )
}

/** Edit a saved provider's connection (base URL, API key) and its
 * default model, with live model discovery / refresh. */
function EditProviderDialog({ provider: p, names, initialModels, onClose, onSaved, onDelete }: {
  provider: ProviderInfo; names: string[]; initialModels: ProviderModel[]
  onClose: () => void; onSaved: () => void; onDelete: () => void
}) {
  const [confirmRemove, setConfirmRemove] = useState(false)
  const [name, setName] = useState(p.from_env ? 'local' : p.name)
  const [model, setModel] = useState(p.model)
  const [baseUrl, setBaseUrl] = useState(p.base_url)
  const [apiKey, setApiKey] = useState('')
  const [models, setModels] = useState<ProviderModel[]>(initialModels)
  const [refreshing, setRefreshing] = useState(false)
  const [probeNote, setProbeNote] = useState('')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (p.from_env || initialModels.length > 0) return
    if (!p.key_set && !isLocalBaseUrl(p.base_url)) return
    fetchProviderModels(p.name)
      .then(r => setModels([...r.models].sort((a, b) => a.id.localeCompare(b.id))))
      .catch(() => {})
  }, [p, initialModels.length])

  const refreshModels = async () => {
    setRefreshing(true); setProbeNote(''); setError('')
    try {
      const res = await probeProviderModels({
        base_url: baseUrl.trim(),
        api_key: apiKey.trim(),
        provider_name: p.name,
      })
      if (res.ok) {
        const sorted = [...res.models].sort((a, b) => a.id.localeCompare(b.id))
        setModels(sorted)
        setProbeNote(`Found ${sorted.length} model${sorted.length === 1 ? '' : 's'} (${res.latency_ms} ms).`)
      } else {
        setProbeNote(res.detail)
      }
    } catch (e) {
      setProbeNote(e instanceof Error ? e.message : 'Could not fetch models')
    } finally {
      setRefreshing(false)
    }
  }

  const save = async () => {
    setSaving(true); setError('')
    try {
      if (p.from_env) {
        if (names.includes(name.trim())) throw new Error(`There's already a provider called ${name.trim()}.`)
        await copyEnvProvider(name.trim())
      } else {
        await updateProvider(p.name, { model, base_url: baseUrl, ...(apiKey ? { api_key: apiKey } : {}) })
      }
      onSaved()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed')
    } finally {
      setSaving(false)
    }
  }

  if (p.from_env) {
    return (
      <FormDialog open onClose={onClose} title="Copy the environment's provider" onSave={save} saveDisabled={!name.trim()} saving={saving} error={error} saveLabel="Copy" savingLabel="Copying…">
        <div style={{ fontSize: 13, color: 'var(--ink2)', lineHeight: 1.5 }}>
          This one comes from AGENT_KNOTS_* environment variables, so it can't be changed here. Save a copy (key included) to edit it in the app, then make the copy the default.
        </div>
        <Field label="Name"><input aria-label="Provider name" value={name} onChange={e => setName(e.target.value)} style={inputStyle} /></Field>
      </FormDialog>
    )
  }

  const local = isLocalBaseUrl(baseUrl)
  return (
    <FormDialog open onClose={onClose} title={`Edit ${p.name}`} width={480} onSave={save} saving={saving} error={error} saveLabel="Save" savingLabel="Saving…">
      <Field label="Base URL">
        <input aria-label="Base URL" value={baseUrl} onChange={e => setBaseUrl(e.target.value)} placeholder="https://api.openai.com/v1" style={{ ...inputStyle, fontFamily: 'var(--font-mono)', fontSize: 12.5 }} />
      </Field>
      <Field label={local ? 'API key (optional)' : 'API key'}>
        <input
          aria-label="API key"
          type="password"
          value={apiKey}
          onChange={e => setApiKey(e.target.value)}
          placeholder={p.key_set ? 'Leave empty to keep the current key' : local ? 'Optional for local server' : 'sk-...'}
          style={inputStyle}
        />
      </Field>
      <Field
        label="Default model ID"
        hint={probeNote || (models.length > 0 ? `${models.length} models available — pick from the list or type any ID.` : undefined)}
      >
        <div style={{ display: 'flex', gap: 6 }}>
          <input
            aria-label="Model ID"
            value={model}
            onChange={e => setModel(e.target.value)}
            list="provider-models"
            style={{ ...inputStyle, flex: 1, fontFamily: 'var(--font-mono)', fontSize: 12.5 }}
          />
          <button
            type="button"
            className="btn-secondary btn-small"
            onClick={refreshModels}
            disabled={refreshing}
            style={{ whiteSpace: 'nowrap' }}
          >
            {refreshing ? 'Fetching…' : 'Fetch models'}
          </button>
        </div>
        <datalist id="provider-models">{models.map(m => <option key={m.id} value={m.id} />)}</datalist>
      </Field>
      <div>
        {confirmRemove ? (
          <span style={{ display: 'inline-flex', gap: 8, alignItems: 'center', fontSize: 12.5, color: 'var(--err)' }}>
            Remove {p.name}? Anything routed to it goes back to the default.
            <button className="btn-ghost btn-small" onClick={onDelete} style={{ color: 'var(--err)', fontWeight: 700 }}>Remove</button>
            <button className="btn-ghost btn-small" onClick={() => setConfirmRemove(false)}>Keep</button>
          </span>
        ) : (
          <button className="btn-ghost btn-small" onClick={() => setConfirmRemove(true)} style={{ color: 'var(--err)', paddingLeft: 0 }}>Remove this provider</button>
        )}
      </div>
    </FormDialog>
  )
}

const OFFLINE: { value: Routing['offline']; label: string }[] = [
  { value: 'try', label: 'Try anyway' },
  { value: 'fallback', label: 'Use one that’s online' },
  { value: 'stop', label: 'Don’t start it' },
]

/** Split model selection & routing card: pick a provider AND any of its
 * discovered models independently for Default, Lead, Agents, and each
 * workflow role — so one API key can serve multiple models. */
function ModelsAndRoutingCard({
  providers, routing, modelsByProvider, onRoutingChange, onDefaultChange,
}: {
  providers: ProviderInfo[]
  routing: Routing
  modelsByProvider: Record<string, ProviderModel[]>
  onRoutingChange: (r: Routing) => void
  onDefaultChange: () => void
}) {
  const [roles, setRoles] = useState<RoleInfo[]>([])
  const [workflow, setWorkflow] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    fetchWorkflows().then(d => {
      const w = d.workflows.find(x => x.is_default) ?? d.workflows[0]
      if (w) { setRoles(w.roles); setWorkflow(w.name) }
    }).catch(() => {})
  }, [])

  const def = providers.find(p => p.is_default) ?? providers[0]

  const route = async (change: Partial<Routing>) => {
    setError('')
    try { onRoutingChange((await saveRouting(change)).routing) }
    catch (e) { setError(e instanceof Error ? e.message : 'Save failed') }
  }

  const routeRole = async (key: string, change: { provider?: string; model?: string }) => {
    setError('')
    try {
      const r = await updateRole(key, change)
      setRoles(rs => rs.map(x => (x.key === key ? r : x)))
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed')
    }
  }

  const changeDefaultProvider = async (name: string) => {
    if (!name || name === def?.name) return
    setError('')
    try {
      await setDefaultProvider(name)
      onDefaultChange()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed')
    }
  }

  const changeDefaultModel = async (model: string) => {
    if (!def || def.from_env || !model.trim()) return
    setError('')
    try {
      await updateProvider(def.name, { model: model.trim() })
      onDefaultChange()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed')
    }
  }

  return (
    <Card style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
      <div style={{ fontWeight: 600, fontSize: 16, color: 'var(--ink)', fontFamily: 'var(--font-head)' }}>
        Models &amp; routing
      </div>
      <div style={{ fontSize: 13, color: 'var(--mut)', marginBottom: 6 }}>
        Pick a provider and any of its available models per role. One provider connection can run different models for Lead, Agents, and workflow roles.
      </div>

      {/* Default provider + default model */}
      {def && (
        <ModelRouteRow
          title="Default model"
          sub="Used whenever a role or workspace doesn’t override it"
          providerValue={def.name}
          modelValue={def.model}
          isDefaultRow
          defaultProvider={def}
          providers={providers}
          modelsByProvider={modelsByProvider}
          modelReadOnly={Boolean(def.from_env)}
          onPickProvider={changeDefaultProvider}
          onPickModel={changeDefaultModel}
        />
      )}

      {/* Lead (chat) */}
      <ModelRouteRow
        title="Lead (chat)"
        sub="Plans, decides, talks to you"
        providerValue={routing.lead}
        modelValue={routing.lead_model || ''}
        defaultProvider={def}
        providers={providers}
        modelsByProvider={modelsByProvider}
        onPickProvider={v => route({ lead: v, lead_model: '' })}
        onPickModel={m => route({ lead_model: m })}
      />

      {/* Agents */}
      <ModelRouteRow
        title="Agents"
        sub="Agents you or the lead start"
        providerValue={routing.agents}
        modelValue={routing.agent_model || ''}
        defaultProvider={def}
        providers={providers}
        modelsByProvider={modelsByProvider}
        onPickProvider={v => route({ agents: v, agent_model: '' })}
        onPickModel={m => route({ agent_model: m })}
      />

      {/* Workflow roles */}
      {roles.map(r => (
        <ModelRouteRow
          key={r.key}
          title={r.name}
          sub={`${workflow} workflow${r.enabled ? '' : ' · off'}`}
          providerValue={r.provider}
          modelValue={r.model}
          defaultProvider={def}
          providers={providers}
          modelsByProvider={modelsByProvider}
          onPickProvider={v => routeRole(r.key, { provider: v, model: '' })}
          onPickModel={m => routeRole(r.key, { model: m })}
        />
      ))}

      {error && <div role="alert" style={{ fontSize: 12.5, color: 'var(--err)' }}>{error}</div>}
      <div className="section-label" style={{ marginTop: 12 }}>When a provider is offline</div>
      <div style={{ minWidth: 0, overflowX: 'auto' }}>
        <Seg label="When a provider is offline" options={OFFLINE} value={routing.offline} onChange={v => route({ offline: v })} />
      </div>
      <div style={{ fontSize: 12, color: 'var(--mut)' }}>
        {routing.offline === 'try' ? 'The agent starts anyway; its requests fail until the provider is back.'
          : routing.offline === 'fallback' ? 'The agent starts on another provider that answers, default first.'
          : "The agent doesn't start, and you're told which provider is down."}
        {' '}Checked as an agent starts; a running agent doesn't switch.
      </div>
    </Card>
  )
}

function ModelRouteRow({
  title, sub, providerValue, modelValue, isDefaultRow = false, modelReadOnly = false,
  defaultProvider, providers, modelsByProvider, onPickProvider, onPickModel,
}: {
  title: string
  sub: string
  providerValue: string
  modelValue: string
  isDefaultRow?: boolean
  modelReadOnly?: boolean
  defaultProvider?: ProviderInfo
  providers: ProviderInfo[]
  modelsByProvider: Record<string, ProviderModel[]>
  onPickProvider: (provider: string) => void
  onPickModel: (model: string) => void
}) {
  const effectiveProvider = providers.find(p => p.name === providerValue) ?? defaultProvider
  const discovered = effectiveProvider ? (modelsByProvider[effectiveProvider.name] ?? []) : []

  // Build unique model options: provider's default model + any current override + live discovered models.
  const modelIds: string[] = []
  const pushUnique = (id: string) => { if (id && !modelIds.includes(id)) modelIds.push(id) }
  if (effectiveProvider?.model) pushUnique(effectiveProvider.model)
  if (modelValue) pushUnique(modelValue)
  for (const m of discovered) pushUnique(m.id)

  const [customEntry, setCustomEntry] = useState(false)
  const [draftModel, setDraftModel] = useState(modelValue)

  const commitCustom = () => {
    setCustomEntry(false)
    if (draftModel.trim() !== modelValue) onPickModel(draftModel.trim())
  }

  return (
    <div style={{
      display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap',
      minHeight: 54, padding: '8px 0', borderTop: 'var(--bw) solid var(--line)',
    }}>
      <div style={{ flex: '1 1 190px', minWidth: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <span style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink)' }}>{title}</span>
          {isDefaultRow && <Badge tone="ok">default</Badge>}
        </div>
        <div style={{ fontSize: 12, color: 'var(--mut)' }}>
          {sub}{!isDefaultRow && !providerValue && !modelValue ? ' · uses default' : ''}
        </div>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        {effectiveProvider && <ProviderLogo provider={effectiveProvider.name} baseUrl={effectiveProvider.base_url} size={24} />}
        <select
          aria-label={`Provider for ${title}`}
          value={providerValue}
          onChange={e => onPickProvider(e.target.value)}
          style={{ ...inputStyle, width: 'auto', minHeight: 36, padding: '6px 10px', fontSize: 12.5 }}
        >
          {!isDefaultRow && (
            <option value="">Default ({defaultProvider?.name ?? 'none'})</option>
          )}
          {providers.map(p => (
            <option key={p.name} value={p.name}>{p.name}</option>
          ))}
        </select>

        {customEntry ? (
          <input
            autoFocus
            aria-label={`Model for ${title}`}
            value={draftModel}
            onChange={e => setDraftModel(e.target.value)}
            onBlur={commitCustom}
            onKeyDown={e => {
              if (e.key === 'Enter') commitCustom()
              if (e.key === 'Escape') { setDraftModel(modelValue); setCustomEntry(false) }
            }}
            placeholder={effectiveProvider?.model || 'model-id'}
            style={{ ...inputStyle, width: 210, minHeight: 36, padding: '6px 10px', fontFamily: 'var(--font-mono)', fontSize: 12 }}
          />
        ) : (
          <select
            aria-label={`Model for ${title}`}
            disabled={modelReadOnly}
            value={isDefaultRow ? (effectiveProvider?.model || '') : modelValue}
            onChange={e => {
              if (e.target.value === '__custom__') {
                setDraftModel(modelValue || effectiveProvider?.model || '')
                setCustomEntry(true)
              } else {
                onPickModel(e.target.value)
              }
            }}
            style={{
              ...inputStyle, width: 'auto', maxWidth: 240, minHeight: 36, padding: '6px 10px',
              fontFamily: 'var(--font-mono)', fontSize: 12,
              opacity: modelReadOnly ? 0.65 : 1,
            }}
          >
            {!isDefaultRow && (
              <option value="">Provider default ({effectiveProvider?.model || '—'})</option>
            )}
            {modelIds.map(id => (
              <option key={id} value={id}>{id}</option>
            ))}
            {!modelReadOnly && <option value="__custom__">Custom model ID…</option>}
          </select>
        )}
      </div>
    </div>
  )
}

function AddProviderDialog({ open, existingNames, onClose, onSaved }: {
  open: boolean; existingNames: string[]; onClose: () => void; onSaved: () => void
}) {
  const handleSubmit = async (result: ProviderSetupResult) => {
    await addProvider({
      name: result.name,
      model: result.model,
      api_key: result.apiKey,
      base_url: result.baseUrl,
    })
    onSaved()
  }

  return (
    <Dialog open={open} onClose={onClose} width={620}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 14 }}>
        <div style={{ fontSize: 16, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)' }}>
          + Add provider
        </div>
        <button type="button" onClick={onClose} aria-label="Close" style={{ fontSize: 14, color: 'var(--mut)', padding: '2px 6px' }}>
          ✕
        </button>
      </div>
      {open && (
        <ProviderSetupFlow
          existingNames={existingNames}
          submitLabel="Add provider"
          submittingLabel="Adding…"
          secondaryLabel="Cancel"
          onSecondary={onClose}
          onSubmit={handleSubmit}
        />
      )}
    </Dialog>
  )
}
