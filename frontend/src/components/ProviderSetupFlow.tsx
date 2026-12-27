import { useMemo, useState } from 'react'
import { Badge, Field, Spinner, inputStyle } from './primitives'
import { ProviderLogo } from './ProviderLogo'
import { probeProviderModels, type ProviderModel } from '../lib/api'
import {
  DEFAULT_PROVIDER_PRESET,
  PROVIDER_CATALOG,
  getProviderPreset,
  isLocalBaseUrl,
  type ProviderGroup,
  type ProviderPreset,
} from '../lib/providerPresets'

export interface ProviderSetupResult {
  presetId: string
  name: string
  baseUrl: string
  apiKey: string
  model: string
}

interface Props {
  /** Preset pre-selected on mount (defaults to DeepSeek). */
  initialPreset?: string
  initialName?: string
  initialBaseUrl?: string
  initialApiKey?: string
  initialModel?: string
  /** Existing provider names that cannot be duplicated (for "+ Add provider"). */
  existingNames?: string[]
  /** Label for the final submit button. */
  submitLabel?: string
  submittingLabel?: string
  /** Optional secondary button shown on Step 1 (e.g. "Skip" or "Cancel"). */
  secondaryLabel?: string
  onSecondary?: () => void
  /** Called once the user picks (or enters) a model and confirms. */
  onSubmit: (result: ProviderSetupResult) => Promise<void>
  /** Footer note shown on Step 1 (e.g. storage caveat in Setup Wizard). */
  storageNote?: string
}

const GROUPS: { key: ProviderGroup; label: string }[] = [
  { key: 'cloud', label: 'Cloud providers' },
  { key: 'local', label: 'Local servers' },
  { key: 'custom', label: 'Custom' },
]

/** Reusable 2-step provider-first flow shared by the first-run Setup
 * Wizard and Settings' "+ Add provider" modal:
 *
 *   Step 1 — Pick provider + credentials/endpoint → probe /v1/models
 *   Step 2 — Pick from live discovered models (or manual fallback) → save
 */
export function ProviderSetupFlow({
  initialPreset = DEFAULT_PROVIDER_PRESET,
  initialName,
  initialBaseUrl,
  initialApiKey = '',
  initialModel,
  existingNames = [],
  submitLabel = 'Finish setup →',
  submittingLabel = 'Saving…',
  secondaryLabel,
  onSecondary,
  onSubmit,
  storageNote,
}: Props) {
  const startPreset = getProviderPreset(initialPreset) ?? getProviderPreset(DEFAULT_PROVIDER_PRESET)!
  const [step, setStep] = useState<1 | 2>(1)
  const [presetId, setPresetId] = useState(startPreset.id)
  const [providerName, setProviderName] = useState(
    initialName !== undefined ? initialName : (startPreset.id === 'custom' ? '' : startPreset.id),
  )
  const [baseUrl, setBaseUrl] = useState(initialBaseUrl !== undefined ? initialBaseUrl : startPreset.base_url)
  const [apiKey, setApiKey] = useState(initialApiKey)
  const [showAdvanced, setShowAdvanced] = useState(startPreset.group !== 'cloud')

  const [probing, setProbing] = useState(false)
  const [probeError, setProbeError] = useState('')
  const [probeLatency, setProbeLatency] = useState<number | null>(null)
  const [manualFallbackReason, setManualFallbackReason] = useState('')

  const [models, setModels] = useState<ProviderModel[]>([])
  const [modelSearch, setModelSearch] = useState('')
  const [selectedModel, setSelectedModel] = useState(initialModel !== undefined ? initialModel : startPreset.model)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')

  const preset: ProviderPreset = getProviderPreset(presetId) ?? startPreset
  const localEndpoint = !preset.needsKey || isLocalBaseUrl(baseUrl)

  const handleSelectPreset = (p: ProviderPreset) => {
    setPresetId(p.id)
    setProviderName(p.id === 'custom' ? '' : p.id)
    setBaseUrl(p.base_url)
    setSelectedModel(p.model)
    setShowAdvanced(p.group !== 'cloud')
    setProbeError('')
    setManualFallbackReason('')
  }

  const validateStep1 = (): string | null => {
    const name = providerName.trim()
    if (!name) return 'Enter a provider name (e.g. my-provider).'
    if (name === 'environment' || name.includes('/') || name.includes('\\')) {
      return "Provider name cannot be 'environment' or contain slashes."
    }
    if (existingNames.includes(name)) {
      return `There's already a provider called "${name}". Pick a different name.`
    }
    if (preset.id === 'custom' && !baseUrl.trim()) {
      return 'Enter a Base URL for your custom endpoint.'
    }
    if (!localEndpoint && !apiKey.trim()) {
      return `Enter your ${preset.label} API key to connect.`
    }
    return null
  }

  const pickDefaultFromList = (list: ProviderModel[]): string => {
    if (selectedModel && list.some(m => m.id === selectedModel)) return selectedModel
    if (preset.model && list.some(m => m.id === preset.model)) return preset.model
    return list[0]?.id || preset.model || ''
  }

  const handleConnect = async () => {
    const validation = validateStep1()
    if (validation) {
      setProbeError(validation)
      return
    }
    setProbeError('')
    setManualFallbackReason('')
    setProbing(true)
    try {
      const res = await probeProviderModels({
        base_url: baseUrl.trim(),
        api_key: apiKey.trim(),
        provider_name: providerName.trim(),
      })
      if (res.ok) {
        const sorted = [...res.models].sort((a, b) => {
          // Bubble preset's suggested model to the top when present.
          if (preset.model && a.id === preset.model) return -1
          if (preset.model && b.id === preset.model) return 1
          return a.id.localeCompare(b.id)
        })
        setModels(sorted)
        setProbeLatency(res.latency_ms)
        setSelectedModel(pickDefaultFromList(sorted))
        if (sorted.length === 0) {
          setManualFallbackReason('Connected, but the provider returned an empty model list. Enter a model ID manually below.')
        }
        setModelSearch('')
        setStep(2)
      } else if (res.canManualFallback) {
        setModels([])
        setProbeLatency(null)
        setManualFallbackReason(res.detail)
        if (!selectedModel && preset.model) setSelectedModel(preset.model)
        setStep(2)
      } else {
        setProbeError(res.detail)
      }
    } catch (e) {
      setProbeError(e instanceof Error ? e.message : 'Could not connect to provider')
    } finally {
      setProbing(false)
    }
  }

  const handleManualStep = () => {
    const validation = validateStep1()
    if (validation) {
      setProbeError(validation)
      return
    }
    setProbeError('')
    setModels([])
    setProbeLatency(null)
    setManualFallbackReason('Skipped live model lookup — type the model ID you want to use below.')
    if (!selectedModel && preset.model) setSelectedModel(preset.model)
    setStep(2)
  }

  const handleSave = async () => {
    if (!selectedModel.trim()) return
    setSaveError('')
    setSaving(true)
    try {
      await onSubmit({
        presetId,
        name: providerName.trim(),
        baseUrl: baseUrl.trim(),
        apiKey: apiKey.trim(),
        model: selectedModel.trim(),
      })
    } catch (e) {
      setSaveError(e instanceof Error ? e.message : 'Save failed')
    } finally {
      setSaving(false)
    }
  }

  const filteredModels = useMemo(() => {
    const q = modelSearch.trim().toLowerCase()
    if (!q) return models
    return models.filter(m =>
      m.id.toLowerCase().includes(q) || (m.owned_by || '').toLowerCase().includes(q),
    )
  }, [models, modelSearch])

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* Stepper indicator */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
        <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12 }}>
          <Badge tone={step === 1 ? 'acc' : 'ok'}>{step === 1 ? '1. Provider' : '✓ Provider'}</Badge>
          <span style={{ color: 'var(--mut)' }}>→</span>
          <Badge tone={step === 2 ? 'acc' : 'mut'}>2. Model</Badge>
        </div>
        <span style={{ fontSize: 12, color: 'var(--mut)' }}>
          {step === 1 ? 'Connect a provider to discover models' : 'Choose the model to use'}
        </span>
      </div>

      {step === 1 ? (
        <>
          {/* Categorized provider catalog */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            {GROUPS.map(group => {
              const items = PROVIDER_CATALOG.filter(p => p.group === group.key)
              return (
                <div key={group.key} style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <div style={{
                    fontSize: 10.5, fontWeight: 700, textTransform: 'uppercase',
                    letterSpacing: '0.06em', color: 'var(--mut)',
                  }}>
                    {group.label}
                  </div>
                  <div style={{
                    display: 'grid',
                    gridTemplateColumns: group.key === 'custom'
                      ? '1fr'
                      : 'repeat(auto-fill, minmax(150px, 1fr))',
                    gap: 8,
                  }}>
                    {items.map(item => {
                      const active = item.id === presetId
                      return (
                        <button
                          key={item.id}
                          type="button"
                          aria-pressed={active}
                          onClick={() => handleSelectPreset(item)}
                          style={{
                            display: 'flex',
                            alignItems: 'center',
                            gap: 10,
                            padding: '8px 10px',
                            borderRadius: 'var(--r-sm)',
                            border: `var(--bw) solid ${active ? 'var(--acc)' : 'var(--line2)'}`,
                            background: active ? 'var(--acc-soft)' : 'var(--card2)',
                            textAlign: 'left',
                            transition: 'border-color 0.12s, background 0.12s',
                          }}
                        >
                          <ProviderLogo provider={item.id} size={28} />
                          <div style={{ minWidth: 0, flex: 1 }}>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
                              <span style={{
                                fontSize: 13, fontWeight: 600, color: 'var(--ink)',
                                overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
                              }}>
                                {item.label}
                              </span>
                            </div>
                            <div style={{
                              fontSize: 11, color: 'var(--mut)',
                              overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
                            }}>
                              {item.description}
                            </div>
                          </div>
                        </button>
                      )
                    })}
                  </div>
                </div>
              )
            })}
          </div>

          {/* Connection panel for the selected provider */}
          <div style={{
            padding: 14,
            borderRadius: 'var(--r-sm)',
            background: 'var(--card2)',
            border: 'var(--bw) solid var(--line)',
            display: 'flex',
            flexDirection: 'column',
            gap: 12,
          }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <ProviderLogo provider={preset.id} size={24} />
                <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink)' }}>{preset.label}</span>
                {localEndpoint && <Badge tone="ok">No key needed</Badge>}
              </div>
              {preset.group === 'cloud' && (
                <button
                  type="button"
                  onClick={() => setShowAdvanced(v => !v)}
                  style={{ fontSize: 12, color: 'var(--acc)', fontWeight: 600 }}
                >
                  {showAdvanced ? 'Hide endpoint & name' : 'Edit endpoint & name'}
                </button>
              )}
            </div>

            <Field
              label={localEndpoint ? 'API key (optional)' : 'API key'}
              hint={localEndpoint ? 'Leave blank unless your local server requires a token.' : undefined}
            >
              <input
                aria-label="API key"
                type="password"
                value={apiKey}
                onChange={e => { setApiKey(e.target.value); setProbeError('') }}
                onKeyDown={e => { if (e.key === 'Enter' && !probing) handleConnect() }}
                placeholder={preset.keyPlaceholder || 'sk-...'}
                style={{ ...inputStyle, background: 'var(--card)' }}
              />
            </Field>

            {showAdvanced && (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10 }}>
                <Field label="Provider name">
                  <input
                    aria-label="Provider name"
                    value={providerName}
                    onChange={e => { setProviderName(e.target.value); setProbeError('') }}
                    placeholder={preset.id === 'custom' ? 'my-provider' : preset.id}
                    style={{ ...inputStyle, background: 'var(--card)' }}
                  />
                </Field>
                <Field label="Base URL">
                  <input
                    aria-label="Base URL"
                    value={baseUrl}
                    onChange={e => { setBaseUrl(e.target.value); setProbeError('') }}
                    placeholder="https://api.example.com/v1"
                    style={{ ...inputStyle, background: 'var(--card)', fontFamily: 'var(--font-mono)', fontSize: 12 }}
                  />
                </Field>
              </div>
            )}

            {probeError && (
              <div role="alert" style={{
                fontSize: 12, color: 'var(--err)',
                background: 'color-mix(in srgb, var(--err) 10%, var(--card))',
                padding: '8px 10px', borderRadius: 'var(--r-sm)',
                display: 'flex', flexDirection: 'column', gap: 6,
              }}>
                <span>{probeError}</span>
                <div>
                  <button
                    type="button"
                    onClick={handleManualStep}
                    style={{ fontSize: 12, fontWeight: 600, color: 'var(--acc)', textDecoration: 'underline' }}
                  >
                    Continue and enter model ID manually →
                  </button>
                </div>
              </div>
            )}
          </div>

          {storageNote && (
            <div style={{ fontSize: 11, color: 'var(--mut)', textAlign: 'center' }}>
              {storageNote}
            </div>
          )}

          {/* Step 1 actions */}
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            {secondaryLabel && onSecondary && (
              <button
                type="button"
                onClick={onSecondary}
                style={{
                  flex: 1, padding: '9px 14px', borderRadius: 'var(--r-sm)',
                  fontSize: 13, fontWeight: 600, color: 'var(--ink2)', background: 'var(--card2)',
                }}
              >
                {secondaryLabel}
              </button>
            )}
            <button
              type="button"
              onClick={handleConnect}
              disabled={probing}
              style={{
                flex: 2, padding: '9px 14px', borderRadius: 'var(--r-sm)',
                fontSize: 13, fontWeight: 700,
                background: 'var(--acc)', color: 'var(--acc-ink)',
                opacity: probing ? 0.7 : 1,
                display: 'inline-flex', alignItems: 'center', justifyContent: 'center', gap: 8,
              }}
            >
              {probing ? (<><Spinner size={14} /> Connecting…</>) : 'Connect & fetch models →'}
            </button>
          </div>
          <div style={{ textAlign: 'center', marginTop: -4 }}>
            <button
              type="button"
              onClick={handleManualStep}
              style={{ fontSize: 11.5, color: 'var(--mut)', textDecoration: 'underline' }}
            >
              Or enter model ID manually without testing
            </button>
          </div>
        </>
      ) : (
        <>
          {/* Step 2: Connected provider summary */}
          <div style={{
            display: 'flex', alignItems: 'center', justifyContent: 'space-between',
            gap: 10, flexWrap: 'wrap', padding: '10px 12px',
            borderRadius: 'var(--r-sm)', background: 'var(--card2)',
            border: 'var(--bw) solid var(--line)',
          }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0 }}>
              <ProviderLogo provider={preset.id} baseUrl={baseUrl} size={24} />
              <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink)' }}>{providerName.trim() || preset.label}</span>
              {models.length > 0 ? (
                <Badge tone="ok">
                  ● {models.length} model{models.length === 1 ? '' : 's'}
                  {probeLatency !== null ? ` · ${probeLatency} ms` : ''}
                </Badge>
              ) : (
                <Badge tone="warn">Manual model</Badge>
              )}
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <button
                type="button"
                onClick={handleConnect}
                disabled={probing}
                style={{ fontSize: 12, fontWeight: 600, color: 'var(--acc)' }}
              >
                {probing ? 'Refreshing…' : 'Refresh'}
              </button>
              <button
                type="button"
                onClick={() => { setStep(1); setSaveError('') }}
                style={{ fontSize: 12, fontWeight: 600, color: 'var(--ink2)' }}
              >
                ← Change provider
              </button>
            </div>
          </div>

          {manualFallbackReason && (
            <div style={{
              fontSize: 12, color: 'var(--warn-ink)', background: 'var(--warn-soft)',
              padding: '8px 10px', borderRadius: 'var(--r-sm)',
            }}>
              {manualFallbackReason}
            </div>
          )}

          {/* Live fetched models list */}
          {models.length > 0 && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
                <span style={{
                  fontSize: 10.5, fontWeight: 700, textTransform: 'uppercase',
                  letterSpacing: '0.06em', color: 'var(--mut)',
                }}>
                  Available models
                </span>
                {models.length > 6 && (
                  <input
                    aria-label="Filter models"
                    value={modelSearch}
                    onChange={e => setModelSearch(e.target.value)}
                    placeholder="Filter models…"
                    style={{ ...inputStyle, width: 200, padding: '5px 8px', fontSize: 12 }}
                  />
                )}
              </div>
              <div
                role="listbox"
                aria-label="Available models"
                style={{
                  display: 'flex', flexDirection: 'column', gap: 5,
                  maxHeight: 220, overflowY: 'auto', paddingRight: 2,
                }}
              >
                {filteredModels.map(m => {
                  const chosen = m.id === selectedModel
                  const isSuggested = Boolean(preset.model && m.id === preset.model)
                  return (
                    <button
                      key={m.id}
                      type="button"
                      role="option"
                      aria-selected={chosen}
                      onClick={() => setSelectedModel(m.id)}
                      style={{
                        display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8,
                        padding: '8px 10px', borderRadius: 'var(--r-sm)',
                        border: `var(--bw) solid ${chosen ? 'var(--acc)' : 'var(--line)'}`,
                        background: chosen ? 'var(--acc-soft)' : 'var(--card2)',
                        textAlign: 'left',
                      }}
                    >
                      <div style={{ minWidth: 0 }}>
                        <div style={{
                          fontFamily: 'var(--font-mono)', fontSize: 12.5, fontWeight: 600,
                          color: 'var(--ink)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
                        }}>
                          {m.id}
                        </div>
                        {m.owned_by && (
                          <div style={{ fontSize: 11, color: 'var(--mut)' }}>{m.owned_by}</div>
                        )}
                      </div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexShrink: 0 }}>
                        {isSuggested && <Badge tone="acc">Suggested</Badge>}
                        {chosen && <Badge tone="ok">Selected</Badge>}
                      </div>
                    </button>
                  )
                })}
                {filteredModels.length === 0 && (
                  <div style={{ fontSize: 12, color: 'var(--mut)', textAlign: 'center', padding: '12px 0' }}>
                    No models match &ldquo;{modelSearch}&rdquo;. You can still type a model ID below.
                  </div>
                )}
              </div>
            </div>
          )}

          {/* Selected / manual model ID input */}
          <Field
            label="Model ID"
            hint={models.length > 0 ? 'Click a model above or enter any custom model ID.' : 'Enter the exact bare model ID expected by this provider.'}
          >
            <input
              aria-label="Model ID"
              value={selectedModel}
              onChange={e => setSelectedModel(e.target.value)}
              onKeyDown={e => { if (e.key === 'Enter' && selectedModel.trim() && !saving) handleSave() }}
              placeholder={preset.model || 'e.g. deepseek-chat'}
              style={{ ...inputStyle, fontFamily: 'var(--font-mono)', fontSize: 12.5 }}
            />
          </Field>

          {saveError && (
            <div role="alert" style={{ fontSize: 12, color: 'var(--err)' }}>{saveError}</div>
          )}

          {/* Step 2 actions */}
          <div style={{ display: 'flex', gap: 8, marginTop: 2 }}>
            <button
              type="button"
              onClick={() => { setStep(1); setSaveError('') }}
              style={{
                flex: 1, padding: '9px 14px', borderRadius: 'var(--r-sm)',
                fontSize: 13, fontWeight: 600, color: 'var(--ink2)', background: 'var(--card2)',
              }}
            >
              ← Back
            </button>
            <button
              type="button"
              onClick={handleSave}
              disabled={saving || !selectedModel.trim()}
              style={{
                flex: 2, padding: '9px 14px', borderRadius: 'var(--r-sm)',
                fontSize: 13, fontWeight: 700,
                background: 'var(--acc)', color: 'var(--acc-ink)',
                opacity: saving || !selectedModel.trim() ? 0.6 : 1,
              }}
            >
              {saving ? submittingLabel : submitLabel}
            </button>
          </div>
        </>
      )}
    </div>
  )
}
