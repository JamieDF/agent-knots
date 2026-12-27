import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Card, Toggle, inputStyle } from '../../components/primitives'
import {
  fetchCuratorStatus, fetchMemorySettings, fetchRunSettings, fetchSettings, reembedMemories, runMemoryTidy, runPromptReview, saveMemorySettings, testCuratorModel,
  testMemoryEndpoint, type CuratorStatus, type MemoryEndpointIn, type MemorySettings, type ProviderInfo,
} from '../../lib/api'
import { timeAgo } from '../../lib/format'

const title: React.CSSProperties = { fontWeight: 600, fontSize: 16, color: 'var(--ink)', fontFamily: 'var(--font-head)' }
const hint: React.CSSProperties = { fontSize: 12.5, color: 'var(--mut)' }
const row: React.CSSProperties = { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px 16px', padding: '10px 0', borderTop: 'var(--bw) solid var(--line)' }
const select: React.CSSProperties = { ...inputStyle, width: 'auto', minHeight: 40 }

const JOBS = {
  embeddings: {
    label: 'Embeddings', what: 'Search by meaning. Without it, memory searches by keyword only.',
    apis: [{ value: 'tei', label: 'TEI /embed' }, { value: 'openai', label: 'OpenAI-style /v1/embeddings' }],
    urlHint: 'http://models.lan:8090', modelHint: 'BAAI/bge-small-en-v1.5',
  },
  reranker: {
    label: 'Reranker', what: 'Re-scores the best matches more precisely. Optional.',
    apis: [{ value: 'tei', label: 'TEI /rerank' }, { value: 'cohere', label: 'Cohere-style /v1/rerank' }],
    urlHint: 'http://models.lan:8091', modelHint: 'cross-encoder/ms-marco-MiniLM-L-6-v2',
  },
} as const
type Job = keyof typeof JOBS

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

/** One model endpoint: API type, URL, key, model and a Test button. */
function EndpointEditor({ job, s, onSaved }: { job: Job; s: MemorySettings; onSaved: (s: MemorySettings) => void }) {
  const cur = s[job]
  const meta = JOBS[job]
  const [draft, setDraft] = useState<MemoryEndpointIn>({
    api: cur.api, url: cur.url, model: cur.model, api_key: null, allow_private: cur.allow_private,
  })
  const [test, setTest] = useState<{ ok: boolean; ms: number; detail: string } | null>(null)
  const [busy, setBusy] = useState('')
  const dirty = draft.api !== cur.api || draft.url !== cur.url || draft.model !== cur.model ||
    draft.api_key !== null || draft.allow_private !== cur.allow_private

  const save = async () => {
    setBusy('Saving…')
    try {
      onSaved(await saveMemorySettings({ [job]: draft }))
      setDraft(d => ({ ...d, api_key: null }))
      setBusy('')
    } catch (e) { setBusy(e instanceof Error ? e.message : 'Could not save') }
  }
  const runTest = async () => {
    setTest(null)
    setBusy('Testing…')
    try { setTest(await testMemoryEndpoint(job, draft)); setBusy('') } catch (e) { setBusy(e instanceof Error ? e.message : 'Test failed') }
  }

  return (
    <div style={{ padding: '12px 0', borderTop: 'var(--bw) solid var(--line)' }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'baseline', marginBottom: 8 }}>
        <b style={{ color: 'var(--ink)' }}>{meta.label}</b>
        <span style={hint}>{meta.what}</span>
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
        <select aria-label={`${meta.label} API`} value={draft.api} onChange={e => setDraft({ ...draft, api: e.target.value })} style={select}>
          {meta.apis.map(a => <option key={a.value} value={a.value}>{a.label}</option>)}
        </select>
        <input aria-label={`${meta.label} URL`} value={draft.url} placeholder={meta.urlHint} onChange={e => setDraft({ ...draft, url: e.target.value })}
          style={{ ...inputStyle, flex: '1 1 220px', fontFamily: 'var(--font-mono)', minHeight: 40 }} />
        <input aria-label={`${meta.label} model`} value={draft.model} placeholder={meta.modelHint} onChange={e => setDraft({ ...draft, model: e.target.value })}
          style={{ ...inputStyle, flex: '1 1 200px', minHeight: 40 }} />
        <input aria-label={`${meta.label} API key`} type="password" value={draft.api_key ?? ''} autoComplete="off"
          placeholder={cur.has_key ? 'Key saved (type to replace)' : 'API key, if it needs one'}
          onChange={e => setDraft({ ...draft, api_key: e.target.value })} style={{ ...inputStyle, flex: '1 1 160px', minHeight: 40 }} />
      </div>
      <label style={{ display: 'flex', alignItems: 'center', gap: 6, marginTop: 8, ...hint }}>
        <input type="checkbox" checked={draft.allow_private}
          onChange={e => setDraft({ ...draft, allow_private: e.target.checked })} />
        Allow private or local network addresses for this endpoint
      </label>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', marginTop: 8 }}>
        <button className="btn-secondary btn-small" onClick={runTest} disabled={!draft.url.trim()}>Test</button>
        {dirty && <button className="btn-primary btn-small" onClick={save}>Save</button>}
        {test && <span role="status" style={{ fontSize: 12.5, fontWeight: 600, color: test.ok ? 'var(--ok)' : 'var(--err)' }}>{test.ok ? `✓ ${test.ms} ms · ${test.detail}` : `✕ ${test.detail}`}</span>}
        {busy && <span role="status" style={hint}>{busy}</span>}
      </div>
    </div>
  )
}

/** The curator's chat model: a provider from Settings → Models. */
function CuratorModel({ s, onSave }: { s: MemorySettings; onSave: (c: MemorySettings['curator']) => void }) {
  const [providers, setProviders] = useState<ProviderInfo[]>([])
  const [helperName, setHelperName] = useState('')
  const [test, setTest] = useState<{ ok: boolean; ms: number; detail: string } | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    fetchSettings().then(r => setProviders(r.providers)).catch(() => {})
    fetchRunSettings().then(r => setHelperName(r.compaction_provider || '')).catch(() => {})
  }, [])
  const def = providers.find(p => p.is_default)
  const helper = helperName ? providers.find(p => p.name === helperName) : undefined
  const fallbackLabel = helper
    ? `Helper model (${helper.name}${helper.model ? ` · ${helper.model}` : ''})`
    : `Main default model${def ? ` (${def.name}${def.model ? ` · ${def.model}` : ''})` : ''}`
  const run = async () => {
    setBusy(true); setTest(null)
    try { setTest(await testCuratorModel(s.curator.provider)) } catch (e) { setTest({ ok: false, ms: 0, detail: e instanceof Error ? e.message : 'Test failed' }) }
    setBusy(false)
  }
  return (
    <div style={{ padding: '12px 0', borderTop: 'var(--bw) solid var(--line)' }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'baseline', marginBottom: 8 }}>
        <b style={{ color: 'var(--ink)' }}>Curator</b>
        <span style={hint}>Reads sessions for memories and judges duplicates and contradictions. Defaults to the Helper model from Settings → Runs when set.</span>
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
        <select aria-label="Curator model" value={s.curator.provider} onChange={e => { setTest(null); onSave({ ...s.curator, provider: e.target.value }) }} style={{ ...select, maxWidth: '100%' }}>
          <option value="">{fallbackLabel}</option>
          {providers.map(p => <option key={p.name} value={p.name}>{p.name}{p.model ? ` · ${p.model}` : ''}{p.is_default ? ' (default)' : ''}</option>)}
        </select>
        <button className="btn-secondary btn-small" onClick={run} disabled={busy}>Test</button>
        {busy && <span role="status" style={hint}>Testing…</span>}
        {test && <span role="status" style={{ fontSize: 12.5, fontWeight: 600, color: test.ok ? 'var(--ok)' : 'var(--err)' }}>{test.ok ? `✓ ${test.ms.toLocaleString()} ms · ${test.detail}` : `✕ ${test.detail}`}</span>}
      </div>
    </div>
  )
}

const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
const hourLabel = (h: number) => new Date(2026, 0, 1, h).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })

/** A Run now button with its result beside it. */
function RunNow({ label, run }: { label: string; run: () => Promise<{ detail: string }> }) {
  const [msg, setMsg] = useState('')
  return (
    <>
      <button className="btn-secondary btn-small" onClick={async () => {
        setMsg('Running…')
        try { setMsg((await run()).detail) } catch (e) { setMsg(e instanceof Error ? e.message : 'Failed') }
      }}>{label}</button>
      {msg && <span role="status" style={{ ...hint, flexBasis: '100%' }}>{msg}</span>}
    </>
  )
}

const APPROVAL_SOURCES: [keyof MemorySettings['approval'], string, string][] = [
  ['curator', 'Curator', 'What it finds reading sessions.'],
  ['remember', 'Agents’ remember', 'What agents save on purpose.'],
  ['task_summary', 'Task-approve summary', 'The lesson written when you approve a task.'],
]

/** Settings → Memory: setup only. The memories themselves are on the
 * Memory page. */
export function MemoryCard() {
  const [s, setS] = useState<MemorySettings | null>(null)
  const [error, setError] = useState('')
  const [reembed, setReembed] = useState('')
  const [status, setStatus] = useState<CuratorStatus | null>(null)
  useEffect(() => { fetchMemorySettings().then(setS).catch(e => setError(e instanceof Error ? e.message : 'Could not load')) }, [])
  useEffect(() => { fetchCuratorStatus().then(setStatus).catch(() => {}) }, [s?.curator.every_hours, s?.curator.enabled])

  if (!s) return <Card>{error || 'Loading…'}</Card>
  const save = async (change: Parameters<typeof saveMemorySettings>[0]) => {
    setError('')
    try { setS(await saveMemorySettings(change)) } catch (e) { setError(e instanceof Error ? e.message : 'Could not save') }
  }

  return (
    <>
      <Card large>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
          <div style={{ flex: 1, minWidth: 200 }}>
            <div style={title}>Memory</div>
            <div style={hint}>Agents save what's worth knowing and get short hints from it. See and edit everything on the <Link to="/memory">Memory page</Link>.</div>
          </div>
          <Toggle checked={s.enabled} onChange={v => save({ enabled: v })} label="Memory on" />
        </div>
        {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, marginTop: 8 }}>{error}</div>}
      </Card>

      <Card large>
        <div style={title}>Models</div>
        <div style={{ ...hint, marginBottom: 4 }}>Each points at an endpoint you choose, such as your own model box.</div>
        <EndpointEditor key={`e-${s.embeddings.url}-${s.embeddings.api}`} job="embeddings" s={s} onSaved={setS} />
        <EndpointEditor key={`r-${s.reranker.url}-${s.reranker.api}`} job="reranker" s={s} onSaved={setS} />
        <CuratorModel s={s} onSave={curator => save({ curator })} />
        <Setting name="Reranker text cap" help="Each candidate is cut to about this many tokens to fit the reranker's window.">
          <input aria-label="Reranker text cap" type="number" min={32} max={2000} value={s.rerank_cap_tokens}
            onChange={e => save({ rerank_cap_tokens: Number(e.target.value) || 240 })} style={{ ...inputStyle, width: 90, minHeight: 40 }} />
          <span style={hint}>tokens</span>
        </Setting>
        <div style={{ ...row, gap: 8 }}>
          <button className="btn-secondary btn-small" disabled={!s.embeddings.url} onClick={async () => {
            setReembed('Embedding…')
            try { const r = await reembedMemories(); setReembed(r.embedded ? `Embedded ${r.embedded} memories.` : 'Every memory already has a vector from this model.') } catch (e) { setReembed(e instanceof Error ? e.message : 'Failed') }
          }}>Re-embed memories</button>
          <span role="status" style={hint}>{reembed || 'Fills in vectors after you change the embedding model, or for memories saved while it was down.'}</span>
        </div>
      </Card>

      <Card large>
        <div style={title}>Curator</div>
        <Setting name="Read sessions automatically"
          help={status ? `${status.last_pass ? `Last pass ${timeAgo(status.last_pass)}. ` : ''}Reads sessions that have gone idle or ended. Older sessions wait for Read now on the Memory page.` : undefined}>
          <select aria-label="Curator schedule" value={s.curator.every_hours} disabled={!s.curator.enabled}
            onChange={e => save({ curator: { ...s.curator, every_hours: Number(e.target.value) } })} style={select}>
            {[1, 2, 4, 8, 12, 24].map(h => <option key={h} value={h}>Every {h} hour{h === 1 ? '' : 's'}</option>)}
          </select>
          <Toggle checked={s.curator.enabled} onChange={v => save({ curator: { ...s.curator, enabled: v } })} label="Read sessions automatically" />
        </Setting>
      </Card>

      <Card large>
        <div style={title}>Upkeep</div>
        <Setting name="Nightly tidy"
          help={`Merges near-duplicates, archives memories nobody opens, narrows scopes and fills in missing embeddings.${status?.last_tidy ? ` Last run ${timeAgo(status.last_tidy)}.` : ''}`}>
          <select aria-label="Tidy hour" value={s.upkeep.tidy_hour} disabled={!s.upkeep.tidy_enabled}
            onChange={e => save({ upkeep: { ...s.upkeep, tidy_hour: Number(e.target.value) } })} style={select}>
            {Array.from({ length: 24 }, (_, h) => <option key={h} value={h}>{hourLabel(h)}</option>)}
          </select>
          <Toggle checked={s.upkeep.tidy_enabled} onChange={v => save({ upkeep: { ...s.upkeep, tidy_enabled: v } })} label="Nightly tidy" />
          <RunNow label="Tidy now" run={runMemoryTidy} />
        </Setting>
        <Setting name="Weekly prompt review"
          help={`Suggests prompt changes from settled memories, for you to accept in Settings → Prompts.${status?.last_review ? ` Last run ${timeAgo(status.last_review)}.` : ''}`}>
          <select aria-label="Review day" value={s.upkeep.review_weekday} disabled={!s.upkeep.review_enabled}
            onChange={e => save({ upkeep: { ...s.upkeep, review_weekday: Number(e.target.value) } })} style={select}>
            {DAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}
          </select>
          <select aria-label="Review hour" value={s.upkeep.review_hour} disabled={!s.upkeep.review_enabled}
            onChange={e => save({ upkeep: { ...s.upkeep, review_hour: Number(e.target.value) } })} style={select}>
            {Array.from({ length: 24 }, (_, h) => <option key={h} value={h}>{hourLabel(h)}</option>)}
          </select>
          <Toggle checked={s.upkeep.review_enabled} onChange={v => save({ upkeep: { ...s.upkeep, review_enabled: v } })} label="Weekly prompt review" />
          <RunNow label="Review now" run={runPromptReview} />
        </Setting>
      </Card>

      <Card large>
        <div style={title}>Approval</div>
        <div style={{ ...hint, marginBottom: 4 }}>Whether new memories start being used straight away. Either way they show in Unapproved until you approve them.</div>
        {APPROVAL_SOURCES.map(([key, name, help]) => (
          <Setting key={key} name={name} help={help}>
            <select aria-label={`${name} approval`} value={s.approval[key]} onChange={e => save({ approval: { ...s.approval, [key]: e.target.value as 'use' | 'hold' } })} style={select}>
              <option value="use">Use straight away</option>
              <option value="hold">Hold until I approve</option>
            </select>
          </Setting>
        ))}
      </Card>

      <Card large>
        <div style={title}>Hints</div>
        <div style={{ ...hint, marginBottom: 4 }}>Agents get one-line hints, not whole memories, and open the ones that look relevant.</div>
        <Setting name="Hints per prompt">
          <select aria-label="Hints per prompt" value={s.hints.limit} onChange={e => save({ hints: { ...s.hints, limit: Number(e.target.value) } })} style={select}>
            {[0, 1, 2, 3, 4, 5, 6, 8, 10].map(n => <option key={n} value={n}>{n === 0 ? 'None' : n}</option>)}
          </select>
        </Setting>
        <Setting name="Score cut-off" help="Weaker matches never become hints. Without a reranker this is close to embedding similarity, so it depends on the model.">
          <input aria-label="Score cut-off" type="range" min={0} max={1} step={0.05} value={s.hints.cutoff}
            onChange={e => setS({ ...s, hints: { ...s.hints, cutoff: Number(e.target.value) } })}
            onMouseUp={() => save({ hints: s.hints })} onTouchEnd={() => save({ hints: s.hints })} onKeyUp={() => save({ hints: s.hints })}
            style={{ width: 160, accentColor: 'var(--acc)' }} />
          <span style={{ fontVariantNumeric: 'tabular-nums', color: 'var(--ink)', width: 34 }}>{s.hints.cutoff.toFixed(2)}</span>
        </Setting>
        <Setting name="Reranker cut-off" help="The same, for reranker scores, used whenever a reranker is set. Cross-encoders score a relevant memory far lower than an answer to a question, so this sits much lower.">
          <input aria-label="Reranker cut-off" type="range" min={0} max={0.2} step={0.005} value={s.hints.rerank_cutoff}
            onChange={e => setS({ ...s, hints: { ...s.hints, rerank_cutoff: Number(e.target.value) } })}
            onMouseUp={() => save({ hints: s.hints })} onTouchEnd={() => save({ hints: s.hints })} onKeyUp={() => save({ hints: s.hints })}
            style={{ width: 160, accentColor: 'var(--acc)' }} />
          <span style={{ fontVariantNumeric: 'tabular-nums', color: 'var(--ink)', width: 34 }}>{s.hints.rerank_cutoff.toFixed(3)}</span>
        </Setting>
        <Setting name="Inline a very strong match" help="Puts the top memory's full text in the prompt instead of a one-line hint.">
          <Toggle checked={s.hints.inline_strong} onChange={v => save({ hints: { ...s.hints, inline_strong: v } })} label="Inline a very strong match" />
        </Setting>
      </Card>
    </>
  )
}
