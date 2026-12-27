import { useEffect, useState } from 'react'
import { Card } from './primitives'
import { ProviderSetupFlow, type ProviderSetupResult } from './ProviderSetupFlow'
import { fetchSettings, saveSettings } from '../lib/api'
import { DEFAULT_PROVIDER_PRESET, findProviderPreset, PROVIDER_PRESETS } from '../lib/providerPresets'
import { useTheme } from '../theme/ThemeContext'
import { resetSetupWizardSkip, skipSetupWizard } from '../lib/setup'

interface Props {
  onComplete: () => void
  onSkip: () => void
}

interface InitialConfig {
  preset: string
  name?: string
  baseUrl?: string
  apiKey?: string
  model?: string
}

/** First-run setup wizard — shown inline in place of the Dashboard
 * until a model provider is configured. Uses the provider-first 2-step
 * flow: connect a provider first, fetch its live models, then pick one. */
function SetupWizard({ onComplete, onSkip }: Props) {
  const { theme } = useTheme()
  const [initial, setInitial] = useState<InitialConfig>({ preset: DEFAULT_PROVIDER_PRESET })

  useEffect(() => {
    fetchSettings().then(s => {
      const active = s.providers.find(p => p.is_default && !p.from_env)
      if (!active && !s.agent.base_url && !s.agent.api_key) return
      const detected = findProviderPreset(s.agent.base_url) || 'custom'
      const selected = active ? (PROVIDER_PRESETS[active.name] ? active.name : 'custom') : detected
      setInitial({
        preset: selected,
        name: active?.name || (selected === 'custom' ? '' : selected),
        baseUrl: s.agent.base_url,
        apiKey: s.agent.api_key,
        model: s.agent.default_model,
      })
    }).catch(() => {})
  }, [])

  const handleSubmit = async (result: ProviderSetupResult) => {
    await saveSettings({
      provider_name: result.name,
      default_model: result.model,
      api_key: result.apiKey,
      base_url: result.baseUrl,
      default_mode: 'agent',
    })
    resetSetupWizardSkip()
    onComplete()
  }

  return (
    <div style={{ display: 'flex', justifyContent: 'center', paddingTop: 20, paddingBottom: 32 }}>
      <Card style={{ width: 640, maxWidth: '100%' }}>
        <div style={{ textAlign: 'center', marginBottom: 18 }}>
          <div style={{
            width: 48, height: 48, borderRadius: 'var(--r)', background: 'var(--card2)',
            display: 'flex', alignItems: 'center', justifyContent: 'center',
            margin: '0 auto 12px',
          }}>
            <img src={theme === 'dark' ? '/logoDark.svg' : '/logo.svg'} alt="agent-knots" style={{ width: 28, height: 'auto' }} />
          </div>
          <div style={{ fontSize: 18, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)' }}>
            Welcome to agent-knots
          </div>
          <div style={{ fontSize: 12.5, color: 'var(--mut)', marginTop: 4 }}>
            Connect a model provider, then choose from its available models.
          </div>
        </div>

        <ProviderSetupFlow
          key={`${initial.preset}:${initial.name ?? ''}:${initial.baseUrl ?? ''}`}
          initialPreset={initial.preset}
          initialName={initial.name}
          initialBaseUrl={initial.baseUrl}
          initialApiKey={initial.apiKey}
          initialModel={initial.model}
          submitLabel="Finish setup →"
          submittingLabel="Saving…"
          secondaryLabel="Skip"
          onSecondary={() => { skipSetupWizard(); onSkip() }}
          onSubmit={handleSubmit}
          storageNote="Stored in plain text in ~/.agent-knots/state.db. For encrypted credential storage, use the Vault instead."
        />
      </Card>
    </div>
  )
}

export default SetupWizard
