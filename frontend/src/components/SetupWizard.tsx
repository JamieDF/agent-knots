import { useState, useEffect } from 'react'
import { Card, Chip, Field, inputStyle } from './primitives'
import { fetchSettings, saveSettings, type SettingsResponse } from '../lib/api'
import { findProviderPreset, PROVIDER_PRESETS } from '../lib/providerPresets'
import { useTheme } from '../theme/ThemeContext'
import { resetSetupWizardSkip, skipSetupWizard } from '../lib/setup'

interface Props {
  onComplete: () => void
  onSkip: () => void
}

/** First-run setup wizard — shown inline in place of the Dashboard
 * until a model provider is configured. */
function SetupWizard({ onComplete, onSkip }: Props) {
  const { theme } = useTheme()
  const [settings, setSettings] = useState<SettingsResponse | null>(null)
  const [preset, setPreset] = useState('minimax')
  const [model, setModel] = useState(PROVIDER_PRESETS.minimax.model)
  const [apiKey, setApiKey] = useState('')
  const [baseUrl, setBaseUrl] = useState(PROVIDER_PRESETS.minimax.base_url)
  const [providerName, setProviderName] = useState('minimax')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    fetchSettings().then(s => {
      setSettings(s)
      const active = s.providers.find(p => p.is_default && !p.from_env)
      if (!active && !s.agent.base_url && !s.agent.api_key) return
      const detected = findProviderPreset(s.agent.base_url) || 'custom'
      const selected = active ? (PROVIDER_PRESETS[active.name] ? active.name : 'custom') : detected
      setPreset(selected)
      setProviderName(active?.name || (selected === 'custom' ? '' : selected))
      setModel(s.agent.default_model)
      setBaseUrl(s.agent.base_url)
      setApiKey(s.agent.api_key)
    }).catch(() => {})
  }, [])

  const handlePreset = (p: string) => {
    setPreset(p)
    setProviderName(p === 'custom' ? '' : p)
    const cfg = PROVIDER_PRESETS[p]
    if (cfg) { setModel(cfg.model); setBaseUrl(cfg.base_url) }
  }

  const handleSave = async () => {
    setError('')
    setSaving(true)
    try {
      await saveSettings({ provider_name: providerName, default_model: model, api_key: apiKey, base_url: baseUrl, default_mode: 'agent' })
      resetSetupWizardSkip()
      onComplete()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div style={{ display: 'flex', justifyContent: 'center', paddingTop: 20 }}>
      <Card style={{ width: 520, maxWidth: '100%' }}>
        <div style={{ textAlign: 'center', marginBottom: 20 }}>
          <div style={{
            width: 48, height: 48, borderRadius: 'var(--r)', background: 'var(--card2)',
            display: 'flex', alignItems: 'center', justifyContent: 'center',
            margin: '0 auto 12px',
          }}>
            <img src={theme === 'dark' ? '/logoDark.svg' : '/logo.svg'} alt="agent-knots" style={{ width: 28, height: 'auto' }} />
          </div>
          <div style={{ fontSize: 18, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)' }}>Welcome to agent-knots</div>
          <div style={{ fontSize: 12.5, color: 'var(--mut)', marginTop: 4 }}>
            Configure a model provider to get started.
          </div>
        </div>

        <div style={{ display: 'flex', gap: 6, marginBottom: 16, flexWrap: 'wrap', justifyContent: 'center' }}>
          {Object.keys(PROVIDER_PRESETS).map(p => (
            <Chip key={p} color={preset === p ? 'var(--acc)' : undefined} soft={preset === p} onClick={() => handlePreset(p)}>
              {p}
            </Chip>
          ))}
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {preset === 'custom' && (
            <Field label="Provider name">
              <input aria-label="Provider name" value={providerName} onChange={e => setProviderName(e.target.value)} placeholder="my-provider" style={inputStyle} />
            </Field>
          )}
          <Field label="Model ID">
            <input aria-label="Model ID" value={model} onChange={e => setModel(e.target.value)} placeholder="minimax-m2.7" style={inputStyle} />
          </Field>
          <Field label="API key">
            <input
              aria-label="API key"
              type="password"
              value={apiKey}
              onChange={e => setApiKey(e.target.value)}
              placeholder={apiKey || settings?.agent.api_key ? '•••••••• (unchanged)' : 'sk-...'}
              style={inputStyle}
            />
          </Field>
          {preset === 'custom' && (
            <Field label="Base URL">
              <input aria-label="Base URL" value={baseUrl} onChange={e => setBaseUrl(e.target.value)} placeholder="https://api.example.com/v1" style={inputStyle} />
            </Field>
          )}

          {error && <div style={{ fontSize: 11.5, color: 'var(--err)' }}>{error}</div>}

          <div style={{ fontSize: 10.5, color: 'var(--mut)', textAlign: 'center' }}>
            Stored in plain text in ~/.agent-knots/state.db. For encrypted
            credential storage, use the Vault instead.
          </div>

          <div style={{ display: 'flex', gap: 8, marginTop: 4 }}>
            <button onClick={() => { skipSetupWizard(); onSkip() }} style={{ flex: 1, padding: '9px 14px', borderRadius: 'var(--r-sm)', fontSize: 13, fontWeight: 600, color: 'var(--ink2)', background: 'var(--card2)' }}>
              Skip
            </button>
            <button
              onClick={handleSave}
              disabled={saving || !model || !providerName.trim()}
              style={{
                flex: 2, padding: '9px 14px', borderRadius: 'var(--r-sm)', fontSize: 13, fontWeight: 700,
                background: 'var(--acc)', color: 'var(--acc-ink)', opacity: saving || !model || !providerName.trim() ? 0.6 : 1,
              }}
            >
              {saving ? 'Saving…' : 'Finish setup →'}
            </button>
          </div>
        </div>
      </Card>
    </div>
  )
}

export default SetupWizard
