import { useCallback, useEffect, useState } from 'react'
import { Badge, Card, Chip, Field, Seg, inputStyle } from '../../components/primitives'
import { ProviderChip } from '../../components/ProviderChip'
import {
  addProvider, copyEnvProvider, deleteProvider, fetchModelHealth, fetchProviderModels, fetchSettings, fetchWorkflows, saveRouting,
  setDefaultProvider, updateProvider, updateRole,
  type ModelHealth, type ProviderInfo, type ProviderModel, type RoleInfo, type Routing,
} from '../../lib/api'
import { PROVIDER_PRESETS } from '../../lib/providerPresets'
import { FormDialog } from './shared'

export function ProvidersCard() {
  const [providers, setProviders] = useState<ProviderInfo[]>([])
  const [routing, setRouting] = useState<Routing>({ lead: '', agents: '', offline: 'try' })
  const [health, setHealth] = useState<ModelHealth[]>([])
  const [testing, setTesting] = useState(false)
  const [showAdd, setShowAdd] = useState(false)
  const [editing, setEditing] = useState<ProviderInfo | null>(null)

  const load = useCallback(() => {
    fetchSettings().then(s => { setProviders(s.providers); if (s.routing) setRouting(s.routing) }).catch(() => {})
  }, [])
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
      <div className="provider-grid">
        {fromEnv.map(m => (
          <Card key={m.name} style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <span style={{ fontWeight: 600, fontSize: 15, color: 'var(--ink)', flex: 1 }}>{m.name}</span>
              <HealthBadge h={m} />
            </div>
            <Mono>{m.host}</Mono>
            <Mono>{m.model}</Mono>
            <div style={{ fontSize: 12.5, color: 'var(--mut)', marginTop: 4 }}>Set by environment variables. Add a provider here to manage it in the app.</div>
            <div><button className="btn-ghost btn-small" onClick={() => check(true)} disabled={testing}>{testing ? 'Testing…' : 'Test'}</button></div>
          </Card>
        ))}
        {providers.map(p => (
          <ProviderCard
            key={p.name}
            provider={p}
            health={health.find(h => h.name === p.name)}
            testing={testing}
            onTest={() => check(true)}
            onEdit={() => setEditing(p)}
            onSetDefault={() => handleSetDefault(p.name)}
          />
        ))}
        <Card style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <span style={{ fontWeight: 600, fontSize: 15, color: 'var(--ink)' }}>Add a provider</span>
          <span style={{ fontSize: 13, color: 'var(--mut)', lineHeight: 1.5 }}>
            Anything that speaks the OpenAI API: llama.cpp, vLLM, LM Studio, Ollama, OpenRouter… Add as many as you like.
          </span>
          <div><button className="btn-secondary btn-small" onClick={() => setShowAdd(true)}>+ Add provider</button></div>
        </Card>
      </div>

      {providers.length > 0 && (
        <RoutingCard providers={providers} routing={routing} onChange={r => setRouting(r)} />
      )}

      <AddProviderDialog open={showAdd} onClose={() => setShowAdd(false)} onSaved={() => { setShowAdd(false); load(); check(true) }} />
      {editing && (
        <EditProviderDialog provider={editing} names={providers.map(p => p.name)} onClose={() => setEditing(null)}
          onSaved={() => { setEditing(null); load(); check(true) }}
          onDelete={() => { const n = editing.name; setEditing(null); handleDelete(n).then(() => check(true)) }} />
      )}
    </>
  )
}

function HealthBadge({ h }: { h?: ModelHealth }) {
  if (!h) return <Badge tone="mut">not checked</Badge>
  return h.state === 'online' ? <Badge tone="ok">● online</Badge> : <Badge tone={h.state === 'offline' ? 'err' : 'warn'}>✕ {h.state}</Badge>
}

function Mono({ children }: { children: React.ReactNode }) {
  return <span style={{ fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--mut)', overflowWrap: 'anywhere' }}>{children}</span>
}

/** One provider: where it is, its model, whether it answers, and Edit /
 * Test / Set default. The environment's provider can't be edited here
 * (it comes from environment variables); Edit offers to copy it into
 * the app instead. */
function ProviderCard({ provider: p, health, testing, onTest, onEdit, onSetDefault }: {
  provider: ProviderInfo; health?: ModelHealth; testing: boolean
  onTest: () => void; onEdit: () => void; onSetDefault: () => void
}) {
  return (
    <Card style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <span style={{ fontWeight: 600, fontSize: 15, color: 'var(--ink)', flex: 1, minWidth: 0, overflowWrap: 'anywhere' }}>{p.name}</span>
        {p.is_default && <Badge tone="acc">default</Badge>}
        <HealthBadge h={health} />
      </div>
      <Mono>{p.base_url || 'https://api.openai.com/v1'}</Mono>
      <Mono>{p.model}{health && health.state === 'online' ? ` · ${health.latency_ms} ms` : ''}</Mono>
      {p.from_env && <span style={{ fontSize: 12, color: 'var(--mut)' }}>From environment variables</span>}
      {!p.key_set && <span style={{ fontSize: 12, color: 'var(--warn-ink)' }}>No API key set</span>}
      <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', alignItems: 'center', marginTop: 4 }}>
        <button className="btn-secondary btn-small" onClick={onEdit}>{p.from_env ? 'Copy to edit' : 'Edit'}</button>
        <button className="btn-ghost btn-small" onClick={onTest} disabled={testing} style={{ color: 'var(--acc)' }}>{testing ? 'Testing…' : 'Test'}</button>
        {!p.is_default && <button className="btn-ghost btn-small" onClick={onSetDefault} style={{ color: 'var(--acc)' }}>Set default</button>}
      </div>
    </Card>
  )
}

/** Edit a saved provider: its model (with the provider's own list to
 * pick from), base URL, and a new API key if you want to replace it.
 * For the environment's provider: save a copy under a name. */
function EditProviderDialog({ provider: p, names, onClose, onSaved, onDelete }: {
  provider: ProviderInfo; names: string[]; onClose: () => void; onSaved: () => void; onDelete: () => void
}) {
  const [confirmRemove, setConfirmRemove] = useState(false)
  const [name, setName] = useState(p.from_env ? 'local' : p.name)
  const [model, setModel] = useState(p.model)
  const [baseUrl, setBaseUrl] = useState(p.base_url)
  const [apiKey, setApiKey] = useState('')
  const [models, setModels] = useState<ProviderModel[]>([])
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  useEffect(() => {
    if (p.from_env || !p.key_set) return
    fetchProviderModels(p.name).then(r => setModels(r.models.sort((a, b) => a.id.localeCompare(b.id)))).catch(() => {})
  }, [p])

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
  return (
    <FormDialog open onClose={onClose} title={`Edit ${p.name}`} onSave={save} saving={saving} error={error} saveLabel="Save" savingLabel="Saving…">
      <Field label="Model ID">
        <input aria-label="Model ID" value={model} onChange={e => setModel(e.target.value)} list="provider-models" style={inputStyle} />
        <datalist id="provider-models">{models.map(m => <option key={m.id} value={m.id} />)}</datalist>
      </Field>
      {models.length > 0 && <div style={{ fontSize: 12, color: 'var(--mut)', marginTop: -6 }}>{models.length} models available from this provider; start typing to pick one.</div>}
      <Field label="Base URL"><input aria-label="Base URL" value={baseUrl} onChange={e => setBaseUrl(e.target.value)} placeholder="https://api.openai.com/v1" style={inputStyle} /></Field>
      <Field label="API key"><input aria-label="API key" type="password" value={apiKey} onChange={e => setApiKey(e.target.value)} placeholder={p.key_set ? 'Leave empty to keep the current key' : 'sk-...'} style={inputStyle} /></Field>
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

/** Who runs what: the lead, agents you or the lead start, and each
 * workflow agent, each on a provider; plus what to do when that
 * provider is offline as an agent starts. */
function RoutingCard({ providers, routing, onChange }: { providers: ProviderInfo[]; routing: Routing; onChange: (r: Routing) => void }) {
  const [roles, setRoles] = useState<RoleInfo[]>([])
  const [workflow, setWorkflow] = useState('')
  const [error, setError] = useState('')
  useEffect(() => {
    fetchWorkflows().then(d => {
      const w = d.workflows.find(x => x.is_default) ?? d.workflows[0]
      if (w) { setRoles(w.roles); setWorkflow(w.name) }
    }).catch(() => {})
  }, [])
  const def = providers.find(p => p.is_default)

  const route = async (change: Partial<Routing>) => {
    setError('')
    try { onChange((await saveRouting(change)).routing) } catch (e) { setError(e instanceof Error ? e.message : 'Save failed') }
  }
  const routeRole = async (key: string, provider: string) => {
    setError('')
    try {
      const r = await updateRole(key, { provider })
      setRoles(rs => rs.map(x => (x.key === key ? r : x)))
    } catch (e) { setError(e instanceof Error ? e.message : 'Save failed') }
  }

  return (
    <Card style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
      <div style={{ fontWeight: 600, fontSize: 16, color: 'var(--ink)', fontFamily: 'var(--font-head)' }}>Who runs what</div>
      <div style={{ fontSize: 13, color: 'var(--mut)', marginBottom: 6 }}>A workspace can pick its own provider; you can also pick one per task when you approve a plan.</div>
      <RouteRow title="Lead (chat)" sub="Plans, decides, talks to you" value={routing.lead} def={def} providers={providers} onPick={v => route({ lead: v })} />
      <RouteRow title="Agents" sub="Agents you or the lead start" value={routing.agents} def={def} providers={providers} onPick={v => route({ agents: v })} />
      {roles.map(r => (
        <RouteRow key={r.key} title={r.name} sub={`${workflow} workflow${r.enabled ? '' : ' · off'}`} value={r.provider} def={def}
          providers={providers} onPick={v => routeRole(r.key, v)} />
      ))}
      {error && <div role="alert" style={{ fontSize: 12.5, color: 'var(--err)' }}>{error}</div>}
      <div className="section-label" style={{ marginTop: 12 }}>When a provider is offline</div>
      <div style={{ minWidth: 0, overflowX: 'auto' }}><Seg label="When a provider is offline" options={OFFLINE} value={routing.offline} onChange={v => route({ offline: v })} /></div>
      <div style={{ fontSize: 12, color: 'var(--mut)' }}>
        {routing.offline === 'try' ? 'The agent starts anyway; its requests fail until the provider is back.'
          : routing.offline === 'fallback' ? 'The agent starts on another provider that answers, default first.'
          : "The agent doesn't start, and you're told which provider is down."}
        {' '}Checked as an agent starts; a running agent doesn't switch.
      </div>
    </Card>
  )
}

function RouteRow({ title, sub, value, def, providers, onPick }: {
  title: string; sub: string; value: string; def?: ProviderInfo; providers: ProviderInfo[]; onPick: (v: string) => void
}) {
  const [changing, setChanging] = useState(false)
  const shown = providers.find(p => p.name === value) ?? def
  return (
    <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', minHeight: 52, padding: '6px 0', borderTop: 'var(--bw) solid var(--line)' }}>
      <div style={{ flex: '1 1 180px', minWidth: 0 }}>
        <div style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink)' }}>{title}</div>
        <div style={{ fontSize: 12, color: 'var(--mut)' }}>{sub}</div>
      </div>
      {changing ? (
        <select autoFocus aria-label={`Provider for ${title}`} value={value} onBlur={() => setChanging(false)}
          onChange={e => { setChanging(false); onPick(e.target.value) }} style={{ ...inputStyle, width: 'auto', minHeight: 40 }}>
          <option value="">The default{def ? ` (${def.name})` : ''}</option>
          {providers.map(p => <option key={p.name} value={p.name}>{p.name} · {p.model}</option>)}
        </select>
      ) : (
        <>
          {shown && <ProviderChip name={shown.name} model={shown.model.split('/').pop()} isDefault={shown.is_default} />}
          {!value && <span style={{ fontSize: 12, color: 'var(--mut)' }}>follows the default</span>}
          <button onClick={() => setChanging(true)} style={{ minHeight: 40, padding: '0 6px', fontSize: 13, fontWeight: 600, color: 'var(--acc)' }}>Change</button>
        </>
      )}
    </div>
  )
}

function AddProviderDialog({ open, onClose, onSaved }: { open: boolean; onClose: () => void; onSaved: () => void }) {
  const [preset, setPreset] = useState('minimax')
  const [name, setName] = useState('')
  const [model, setModel] = useState(PROVIDER_PRESETS.minimax.model)
  const [apiKey, setApiKey] = useState('')
  const [baseUrl, setBaseUrl] = useState(PROVIDER_PRESETS.minimax.base_url)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)

  const handlePreset = (p: string) => {
    setPreset(p)
    const cfg = PROVIDER_PRESETS[p]
    if (cfg) { setModel(cfg.model); setBaseUrl(cfg.base_url) }
    if (!name) setName(p)
  }

  const reset = () => { setName(''); setApiKey(''); setError(''); handlePreset('minimax') }
  const close = () => { reset(); onClose() }

  const handleSave = async () => {
    if (!name.trim()) return
    setSaving(true); setError('')
    try {
      await addProvider({ name: name.trim(), model, api_key: apiKey, base_url: baseUrl })
      reset()
      onSaved()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to add provider')
    } finally {
      setSaving(false)
    }
  }

  return (
    <FormDialog
      open={open} onClose={close} title="+ Add provider" width={440}
      onSave={handleSave} saveDisabled={!name.trim()} saving={saving} error={error}
      headerExtra={
        <div style={{ display: 'flex', gap: 6, marginBottom: 14, flexWrap: 'wrap' }}>
          {Object.keys(PROVIDER_PRESETS).map(p => (
            <Chip key={p} color={preset === p ? 'var(--acc)' : undefined} soft={preset === p} onClick={() => handlePreset(p)}>{p}</Chip>
          ))}
        </div>
      }
    >
      <Field label="Name"><input aria-label="Provider name" value={name} onChange={e => setName(e.target.value)} placeholder="minimax" style={inputStyle} /></Field>
      <Field label="Model ID"><input aria-label="Model ID" value={model} onChange={e => setModel(e.target.value)} placeholder="minimax-m2.7" style={inputStyle} /></Field>
      <Field label="API key"><input aria-label="API key" type="password" value={apiKey} onChange={e => setApiKey(e.target.value)} placeholder="sk-..." style={inputStyle} /></Field>
      <Field label="Base URL"><input aria-label="Base URL" value={baseUrl} onChange={e => setBaseUrl(e.target.value)} placeholder="optional" style={inputStyle} /></Field>
    </FormDialog>
  )
}
