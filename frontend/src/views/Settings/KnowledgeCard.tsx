import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Card, Toggle, inputStyle } from '../../components/primitives'
import {
  fetchKnowledgeSettings, fetchMemorySettings, fetchRunSettings, fetchSettings, saveKnowledgeSettings, testKnowledgeSummaries,
  type KnowledgeSettings, type ProviderInfo,
} from '../../lib/api'

const title: React.CSSProperties = { fontWeight: 600, fontSize: 16, color: 'var(--ink)', fontFamily: 'var(--font-head)' }
const hint: React.CSSProperties = { fontSize: 12.5, color: 'var(--mut)' }
const row: React.CSSProperties = { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px 16px', padding: '10px 0', borderTop: 'var(--bw) solid var(--line)' }
const select: React.CSSProperties = { ...inputStyle, width: 'auto', minHeight: 40 }
const num: React.CSSProperties = { ...inputStyle, width: 100, minHeight: 40 }

function Setting({ name, help, children }: { name: string; help?: string; children: React.ReactNode }) {
  return (
    <div style={row}>
      <div style={{ flex: '1 1 240px', minWidth: 0 }}>
        <div style={{ fontWeight: 600, fontSize: 13.5, color: 'var(--ink)' }}>{name}</div>
        {help && <div style={hint}>{help}</div>}
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>{children}</div>
    </div>
  )
}

/** A number that saves when you leave the field. */
function Num({ label, value, step = 1, onSave }: { label: string; value: number; step?: number; onSave: (v: number) => void }) {
  const [v, setV] = useState(String(value))
  useEffect(() => setV(String(value)), [value])
  return <input type="number" aria-label={label} step={step} value={v} style={num} onChange={e => setV(e.target.value)}
    onBlur={() => { const n = Number(v); if (!Number.isNaN(n) && n !== value) onSave(n) }} />
}

/** Settings → Knowledge. The embedding and reranker models are memory's. */
export function KnowledgeCard() {
  const [s, setS] = useState<KnowledgeSettings | null>(null)
  const [providers, setProviders] = useState<ProviderInfo[]>([])
  const [curatorName, setCuratorName] = useState('')
  const [helperName, setHelperName] = useState('')
  const [error, setError] = useState('')
  const [test, setTest] = useState<{ ok: boolean; ms: number; detail: string } | null>(null)
  useEffect(() => {
    fetchKnowledgeSettings().then(setS).catch(e => setError(e instanceof Error ? e.message : 'Could not load'))
    fetchSettings().then(r => setProviders(r.providers)).catch(() => {})
    fetchMemorySettings().then(m => setCuratorName(m.curator.provider || '')).catch(() => {})
    fetchRunSettings().then(r => setHelperName(r.compaction_provider || '')).catch(() => {})
  }, [])
  if (!s) return <Card>{error ? <span role="alert" style={{ color: 'var(--err)' }}>{error}</span> : 'Loading…'}</Card>
  const save = async (change: Parameters<typeof saveKnowledgeSettings>[0]) => {
    try { setS(await saveKnowledgeSettings(change)); setError('') } catch (e) { setError(e instanceof Error ? e.message : 'Could not save') }
  }
  const def = providers.find(p => p.is_default)

  return (
    <>
      <Card>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 6 }}>
          <div style={{ ...title, flex: 1 }}>Knowledge bases</div>
          <Toggle checked={s.enabled} label="Knowledge bases on" onChange={v => save({ enabled: v })} />
        </div>
        <div style={{ ...hint, marginBottom: 6 }}>
          Searching uses the embedding and reranker models from <Link to="/settings/memory">Settings → Memory</Link>.
          The knowledge bases themselves are on the <Link to="/knowledge">Knowledge page</Link>.
        </div>
        {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13 }}>{error}</div>}
        <Setting name="Hints a message" help="How many “Related docs” lines a session gets at start and with each message. 0 turns hints off; search still works.">
          <Num label="Hint limit" value={s.hints.limit} onSave={v => save({ hints: { limit: v } })} />
        </Setting>
        <Setting name="Hint cut-off" help="The lowest relevance a chunk needs to become a hint: cosine similarity without a reranker, its score with one.">
          <Num label="Cut-off without reranker" value={s.hints.cutoff} step={0.01} onSave={v => save({ hints: { cutoff: v } })} />
          <Num label="Cut-off with reranker" value={s.hints.rerank_cutoff} step={0.005} onSave={v => save({ hints: { rerank_cutoff: v } })} />
        </Setting>
      </Card>
      <Card>
        <div style={{ ...title, marginBottom: 6 }}>Indexing</div>
        <Setting name="Chunk size" help="About this many tokens a chunk, overlapping the one before. Changes apply to documents indexed from now on.">
          <Num label="Chunk tokens" value={s.chunk_tokens} onSave={v => save({ chunk_tokens: v })} />
          <Num label="Overlap tokens" value={s.overlap_tokens} onSave={v => save({ overlap_tokens: v })} />
        </Setting>
        <Setting name="Check sources every" help="Hours between checks of folders, repos and web pages for changes. Unchanged files aren't read again.">
          <Num label="Refresh hours" value={s.refresh_hours} step={0.5} onSave={v => save({ refresh_hours: v })} />
        </Setting>
        <Setting name="Largest file" help="Files over this size, in MB, are skipped.">
          <Num label="Max file MB" value={s.max_file_mb} step={0.5} onSave={v => save({ max_file_mb: v })} />
        </Setting>
        <Setting name="Pages per web source" help="The most pages one crawl reads.">
          <Num label="Max pages" value={s.max_pages} onSave={v => save({ max_pages: v })} />
        </Setting>
        <Setting name="One-line summaries" help="One model call per new or changed document, for the summary agents see in search results.">
          <Toggle checked={s.summaries} label="Summaries on" onChange={v => save({ summaries: v })} />
          <select aria-label="Summary model" style={{ ...select, maxWidth: '100%' }} value={s.summary_provider} onChange={e => { setTest(null); save({ summary_provider: e.target.value }) }}>
            <option value="">
              {curatorName
                ? `Same as Memory curator (${curatorName})`
                : helperName
                  ? `Helper model (${helperName})`
                  : 'Same as Memory curator / Helper model'}
            </option>
            {providers.map(p => <option key={p.name} value={p.name}>{p.name}{p.model ? ` · ${p.model}` : ''}{p.is_default ? ' (default)' : ''}</option>)}
          </select>
          <button className="btn-secondary btn-small" onClick={async () => {
            setTest(null)
            try { setTest(await testKnowledgeSummaries(s.summary_provider)) } catch (e) { setTest({ ok: false, ms: 0, detail: e instanceof Error ? e.message : 'Test failed' }) }
          }}>Test</button>
          {test && <span role="status" style={{ fontSize: 12.5, fontWeight: 600, color: test.ok ? 'var(--ok)' : 'var(--err)' }}>{test.ok ? `✓ ${test.ms.toLocaleString()} ms · ${test.detail}` : `✕ ${test.detail}`}</span>}
          {!def && !s.summary_provider && <span style={hint}>No default model yet: add one in Settings → Models.</span>}
        </Setting>
      </Card>
      <Card>
        <div style={{ ...title, marginBottom: 6 }}>Agent notes</div>
        <div style={hint}>Whether a knowledge base takes notes, and whether they wait for approval, is set on each knowledge base.</div>
        <Setting name="Notes per session" help="The most notes one session can add.">
          <Num label="Notes per session" value={s.max_additions} onSave={v => save({ max_additions: v })} />
        </Setting>
        <Setting name="Longest note" help="In tokens. Longer notes are refused.">
          <Num label="Longest note" value={s.max_addition_tokens} onSave={v => save({ max_addition_tokens: v })} />
        </Setting>
      </Card>
    </>
  )
}
