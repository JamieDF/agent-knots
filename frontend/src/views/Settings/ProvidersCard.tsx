import { useCallback, useEffect, useState } from 'react'
import { Badge, Card, Chip, Field, Spinner, inputStyle } from '../../components/primitives'
import { addProvider, deleteProvider, fetchModelHealth, fetchSettings, setDefaultProvider, updateProviderModel, fetchProviderModels, type ModelHealth, type ProviderInfo, type ProviderModel } from '../../lib/api'
import { PROVIDER_PRESETS } from '../../lib/providerPresets'
import { FormDialog } from './shared'

export function ProvidersCard() {
  const [providers, setProviders] = useState<ProviderInfo[]>([])
  const [health, setHealth] = useState<ModelHealth[]>([])
  const [testing, setTesting] = useState(false)
  const [showAdd, setShowAdd] = useState(false)
  const [expandedProvider, setExpandedProvider] = useState<string | null>(null)

  const load = useCallback(() => { fetchSettings().then(s => setProviders(s.providers)).catch(() => {}) }, [])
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
        <ProviderRow
          key={p.name}
          provider={p}
          health={health.find(h => h.name === p.name)}
          testing={testing}
          onTest={() => check(true)}
          expanded={expandedProvider === p.name}
          onToggleExpand={() => setExpandedProvider(expandedProvider === p.name ? null : p.name)}
          onSetDefault={() => handleSetDefault(p.name)}
          onDelete={() => handleDelete(p.name)}
          onModelChanged={() => { load(); check(true) }}
        />
      ))}
      <Card style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        <span style={{ fontWeight: 600, fontSize: 15, color: 'var(--ink)' }}>Add a provider</span>
        <span style={{ fontSize: 13, color: 'var(--mut)', lineHeight: 1.5 }}>
          Anything that speaks the OpenAI API: llama.cpp, vLLM, LM Studio, Ollama, OpenRouter… Add as many as you like.
        </span>
        <div><button className="btn-secondary btn-small" onClick={() => setShowAdd(true)}>+ Add provider</button></div>
      </Card>

      <AddProviderDialog open={showAdd} onClose={() => setShowAdd(false)} onSaved={() => { setShowAdd(false); load(); check(true) }} />
    </div>
  )
}

function HealthBadge({ h }: { h?: ModelHealth }) {
  if (!h) return <Badge tone="mut">not checked</Badge>
  return h.state === 'online' ? <Badge tone="ok">● online</Badge> : <Badge tone={h.state === 'offline' ? 'err' : 'warn'}>✕ {h.state}</Badge>
}

function Mono({ children }: { children: React.ReactNode }) {
  return <span style={{ fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--mut)', overflowWrap: 'anywhere' }}>{children}</span>
}

/** A single provider row with an expandable model browser beneath it.
 *  Clicking the chevron fetches the provider's available models from its
 *  API (GET /v1/models) and lists them inline — click "Use" to set that
 *  model as the provider's active model. */
function ProviderRow({ provider: p, health, testing, onTest, expanded, onToggleExpand, onSetDefault, onDelete, onModelChanged }: {
  provider: ProviderInfo
  health?: ModelHealth
  testing: boolean
  onTest: () => void
  expanded: boolean
  onToggleExpand: () => void
  onSetDefault: () => void
  onDelete: () => void
  onModelChanged: () => void
}) {
  const [models, setModels] = useState<ProviderModel[] | null>(null)
  const [loadingModels, setLoadingModels] = useState(false)
  const [modelError, setModelError] = useState('')

  const handleExpand = async () => {
    onToggleExpand()
    if (!expanded && models === null) {
      setLoadingModels(true)
      setModelError('')
      try {
        const res = await fetchProviderModels(p.name)
        setModels(res.models.sort((a, b) => a.id.localeCompare(b.id)))
      } catch (e) {
        setModelError(e instanceof Error ? e.message : 'Failed to fetch models')
        setModels([])
      } finally {
        setLoadingModels(false)
      }
    }
  }

  const handleUseModel = async (modelId: string) => {
    await updateProviderModel(p.name, modelId)
    onModelChanged()
  }

  return (
    <Card style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <span style={{ fontWeight: 600, fontSize: 15, color: 'var(--ink)', flex: 1, minWidth: 0, overflowWrap: 'anywhere' }}>{p.name}</span>
        {p.is_default && <Badge tone="acc">default</Badge>}
        <HealthBadge h={health} />
      </div>
      <Mono>{p.base_url || 'https://api.openai.com/v1'}</Mono>
      <Mono>{p.model}</Mono>
      {!p.key_set && <span style={{ fontSize: 12, color: 'var(--warn-ink)' }}>No API key set</span>}
      <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', alignItems: 'center', marginTop: 4 }}>
        {p.key_set && <button className="btn-secondary btn-small" onClick={handleExpand} aria-expanded={expanded} title="Browse and switch this provider's models">{expanded ? 'Close' : 'Change model'}</button>}
        <button className="btn-ghost btn-small" onClick={onTest} disabled={testing}>{testing ? 'Testing…' : 'Test'}</button>
        {!p.is_default && <button className="btn-ghost btn-small" onClick={onSetDefault}>Set default</button>}
        <button className="btn-ghost btn-small" onClick={onDelete} aria-label={`Remove ${p.name}`} title="Remove this provider" style={{ color: 'var(--err)', marginLeft: 'auto' }}>✕</button>
      </div>

      {/* Expanded model browser */}
      {expanded && (
        <div style={{ padding: 10, borderRadius: 'var(--r-sm)', background: 'var(--card2)' }}>
          {loadingModels && <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '4px 0' }}><Spinner /> <span style={{ fontSize: 12, color: 'var(--mut)' }}>Fetching models…</span></div>}
          {modelError && <div style={{ fontSize: 12, color: 'var(--err)', padding: '4px 0' }}>{modelError}</div>}
          {models && models.length > 0 && (
            <>
              <div style={{ fontSize: 10, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--mut2)', marginBottom: 6 }}>{models.length} models available</div>
              <div style={{ maxHeight: 240, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 2 }}>
                {models.map(m => (
                  <div key={m.id} style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '3px 6px', borderRadius: 'var(--r-sm)', background: m.id === p.model ? 'var(--acc-soft)' : 'transparent' }}>
                    <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11.5, color: m.id === p.model ? 'var(--acc)' : 'var(--ink2)', flex: 1 }}>{m.id}</span>
                    {m.id === p.model ? (
                      <span style={{ fontSize: 9, fontWeight: 700, color: 'var(--acc)', textTransform: 'uppercase' }}>active</span>
                    ) : (
                      <button onClick={() => handleUseModel(m.id)} style={{ fontSize: 10, fontWeight: 600, color: 'var(--acc)', background: 'none', border: 'none', cursor: 'pointer' }}>Use</button>
                    )}
                  </div>
                ))}
              </div>
            </>
          )}
          {models && models.length === 0 && !modelError && !loadingModels && (
            <div style={{ fontSize: 12, color: 'var(--mut)' }}>No models returned.</div>
          )}
        </div>
      )}
    </Card>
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
