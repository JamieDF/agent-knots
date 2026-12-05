import { useEffect, useState } from 'react'
import { Card, SectionLabel } from '../../components/primitives'
import { fetchMetrics, type MetricsGroup, type MetricsSummary } from '../../lib/api'
import { settingHint } from './shared'

const RANGES = [{ days: 1, label: 'Today' }, { days: 7, label: '7 days' }, { days: 30, label: '30 days' }]
const GROUPS = [{ id: 'role', label: 'By role' }, { id: 'model', label: 'By model' }] as const

function compact(n: number): string {
  if (n >= 1e6) return `${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)}M`
  if (n >= 1e3) return `${(n / 1e3).toFixed(n >= 1e4 ? 0 : 1)}K`
  return String(n)
}

function duration(ms: number): string {
  if (ms < 1000) return `${ms} ms`
  const s = ms / 1000
  if (s < 90) return `${s.toFixed(s < 10 ? 1 : 0)} s`
  const m = s / 60
  return m < 90 ? `${m.toFixed(0)} min` : `${(m / 60).toFixed(1)} h`
}

const th: React.CSSProperties = { textAlign: 'right', fontSize: 10.5, fontWeight: 700, color: 'var(--mut)', textTransform: 'uppercase', letterSpacing: '0.05em', padding: '6px 8px', whiteSpace: 'nowrap' }
const td: React.CSSProperties = { textAlign: 'right', fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--ink2)', padding: '6px 8px', whiteSpace: 'nowrap' }

/** Where run time and tokens go: model calls and tool calls, by role or
 * model. Cost shows only once a model has a price. */
export function MetricsCard() {
  const [days, setDays] = useState(1)
  const [group, setGroup] = useState<'role' | 'model'>('role')
  const [m, setM] = useState<MetricsSummary | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    fetchMetrics(days, group).then(r => { setM(r); setError('') }).catch(e => setError(e instanceof Error ? e.message : 'Could not load'))
  }, [days, group])

  const anyCost = (m?.groups ?? []).some(g => g.cost_usd > 0)
  const rows: MetricsGroup[] = m?.groups ?? []
  const pill = (on: boolean): React.CSSProperties => ({
    minHeight: 32, padding: '0 10px', borderRadius: 'var(--r-sm)', fontSize: 12.5, fontWeight: 600,
    color: on ? 'var(--acc)' : 'var(--ink2)', background: on ? 'var(--acc-soft)' : 'transparent',
  })

  return (
    <Card>
      <SectionLabel>Run metrics</SectionLabel>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', margin: '4px 0 10px' }}>
        {RANGES.map(r => <button key={r.days} style={pill(days === r.days)} aria-pressed={days === r.days} onClick={() => setDays(r.days)}>{r.label}</button>)}
        <span style={{ width: 12 }} />
        {GROUPS.map(g => <button key={g.id} style={pill(group === g.id)} aria-pressed={group === g.id} onClick={() => setGroup(g.id)}>{g.label}</button>)}
      </div>
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13 }}>{error}</div>}
      {m && rows.length === 0 && <div style={settingHint}>No agent runs in this period.</div>}
      {m && rows.length > 0 && (
        <>
          <div style={{ overflowX: 'auto' }}>
            <table style={{ borderCollapse: 'collapse', width: '100%' }}>
              <thead>
                <tr>
                  <th style={{ ...th, textAlign: 'left' }}>{group === 'role' ? 'Role' : 'Model'}</th>
                  <th style={th} title="Model calls">Calls</th>
                  <th style={th}>Tokens in</th>
                  <th style={th} title="Input tokens the server had cached">Cached</th>
                  <th style={th}>Out</th>
                  <th style={th} title="Largest single request">Largest</th>
                  <th style={th}>Model time</th>
                  {group === 'role' && <th style={th}>Tool time</th>}
                  {group === 'role' && <th style={th} title="Tool results cut to their start and end">Cut</th>}
                  <th style={th} title="Times the conversation was compacted">Compacted</th>
                  {anyCost && <th style={th}>Cost</th>}
                </tr>
              </thead>
              <tbody>
                {[...rows, ...(rows.length > 1 ? [{ ...(m.total as MetricsGroup), key: 'All' }] : [])].map(g => (
                  <tr key={g.key} style={{ borderTop: 'var(--bw) solid var(--line)', fontWeight: g.key === 'All' ? 700 : undefined }}>
                    <td style={{ ...td, textAlign: 'left', fontFamily: 'var(--font-body)', fontSize: 13, color: 'var(--ink)', maxWidth: 220, overflow: 'hidden', textOverflow: 'ellipsis' }} title={g.key}>{g.key || '—'}</td>
                    <td style={td}>{g.calls.toLocaleString()}{g.failed ? <span style={{ color: 'var(--err)' }}> ({g.failed} failed)</span> : null}</td>
                    <td style={td}>{compact(g.input_tokens)}</td>
                    <td style={td}>{g.cached_tokens ? compact(g.cached_tokens) : '—'}</td>
                    <td style={td}>{compact(g.output_tokens)}</td>
                    <td style={td}>{compact(g.max_input_tokens)}</td>
                    <td style={td}>{duration(g.model_ms)}</td>
                    {group === 'role' && <td style={td}>{duration(g.tool_ms)}</td>}
                    {group === 'role' && <td style={td}>{g.tool_cuts ? `${g.tool_cuts} of ${g.tool_calls}` : `0 of ${g.tool_calls}`}</td>}
                    <td style={td}>{g.compactions || '—'}</td>
                    {anyCost && <td style={td}>{g.cost_usd ? `$${g.cost_usd.toFixed(g.cost_usd < 1 ? 3 : 2)}` : '—'}</td>}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {m.tools.length > 0 && (
            <div style={{ marginTop: 14 }}>
              <div style={{ fontSize: 10.5, fontWeight: 700, color: 'var(--mut)', marginBottom: 6, textTransform: 'uppercase', letterSpacing: '0.05em' }}>Tools by output size</div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px 16px' }}>
                {m.tools.map(t => (
                  <span key={t.tool} style={{ fontSize: 12, color: 'var(--ink2)' }}>
                    <span style={{ fontFamily: 'var(--font-mono)' }}>{t.tool}</span>{' '}
                    <span style={{ color: 'var(--mut)' }}>{t.calls}× · {compact(t.output_chars)} chars · {duration(t.ms)}{t.cuts ? ` · ${t.cuts} cut` : ''}</span>
                  </span>
                ))}
              </div>
            </div>
          )}
          {!anyCost && <div style={{ ...settingHint, marginTop: 10 }}>Add prices to a model in Settings → Models to see cost.</div>}
        </>
      )}
    </Card>
  )
}
