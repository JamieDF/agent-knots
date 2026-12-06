import { useCallback, useEffect, useState } from 'react'
import { Card } from '../../components/primitives'
import { fetchRunModels, saveRunSettings, type RunModel } from '../../lib/api'
import { NumField, cardTitle, settingHint } from './shared'

const SOURCE: Record<RunModel['source'], string> = {
  set: 'set here',
  reported: 'reported by its server',
  default: 'default, nothing reported',
}

function tokens(n: number): string {
  return n >= 1024 && n % 1024 === 0 ? `${n / 1024}K` : n.toLocaleString()
}

/** Settings → Models: each model's context size (which compaction
 * measures against) and, optionally, its prices. */
export function ModelContextCard() {
  const [models, setModels] = useState<RunModel[] | null>(null)
  const [fallback, setFallback] = useState(32768)
  const [error, setError] = useState('')
  const load = useCallback(() => {
    fetchRunModels().then(r => { setModels(r.models); setFallback(r.default_context_tokens) })
      .catch(e => setError(e instanceof Error ? e.message : 'Could not load'))
  }, [])
  useEffect(load, [load])
  const save = async (change: Parameters<typeof saveRunSettings>[0]) => {
    try { await saveRunSettings(change); setError(''); load() } catch (e) { setError(e instanceof Error ? e.message : 'Could not save') }
  }
  const setModel = (m: RunModel, field: 'context_tokens' | 'input_price' | 'output_price' | 'cached_price', v: number) =>
    save({ models: { [m.model]: { context_tokens: m.context_tokens, input_price: m.input_price, output_price: m.output_price, cached_price: m.cached_price, [field]: v } } })

  return (
    <Card>
      <div style={{ ...cardTitle, marginBottom: 6 }}>Context size and prices</div>
      <div style={{ ...settingHint, marginBottom: 10 }}>
        Conversations are compacted as they near a model's context size. Leave the size blank to use what the model's server reports, or {tokens(fallback)} if it reports none.
        Prices are optional, in dollars per million tokens: cost is only shown for models that have one.
      </div>
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13 }}>{error}</div>}
      {!models ? 'Loading…' : models.length === 0 ? <div style={settingHint}>No models yet: add a provider above.</div> : (
        <div style={{ display: 'flex', flexDirection: 'column' }}>
          {models.map(m => (
            <div key={m.model} style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px 16px', padding: '10px 0', borderTop: 'var(--bw) solid var(--line)' }}>
              <div style={{ flex: '1 1 220px', minWidth: 0 }}>
                <div style={{ fontWeight: 600, fontSize: 13.5, color: 'var(--ink)', overflowWrap: 'anywhere' }} title={m.model}>{m.label}</div>
                <div style={settingHint}>
                  {m.providers.length ? m.providers.join(', ') + ' · ' : ''}{tokens(m.effective_tokens)} tokens, {SOURCE[m.source]}
                  {m.source === 'set' && m.reported_tokens > 0 && ` (its server reports ${tokens(m.reported_tokens)})`}
                </div>
              </div>
              <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12.5, color: 'var(--ink2)' }}>
                Context
                <NumField label={`Context tokens for ${m.label}`} value={m.context_tokens || ''} step={1024} width={110}
                  placeholder={String(m.reported_tokens || fallback)} onSave={v => setModel(m, 'context_tokens', v)} />
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12.5, color: 'var(--ink2)' }}>
                $ in
                <NumField label={`Input price for ${m.label}`} value={m.input_price || ''} step={0.05} width={80} placeholder="0" onSave={v => setModel(m, 'input_price', v)} />
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12.5, color: 'var(--ink2)' }}>
                out
                <NumField label={`Output price for ${m.label}`} value={m.output_price || ''} step={0.05} width={80} placeholder="0" onSave={v => setModel(m, 'output_price', v)} />
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12.5, color: 'var(--ink2)' }}>
                cached
                <NumField label={`Cached input price for ${m.label}`} value={m.cached_price || ''} step={0.01} width={80} placeholder="0" onSave={v => setModel(m, 'cached_price', v)} />
              </label>
            </div>
          ))}
        </div>
      )}
    </Card>
  )
}
