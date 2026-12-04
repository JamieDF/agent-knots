import { useEffect, useState } from 'react'
import { Card, Field, inputStyle } from '../../components/primitives'
import {
  addMemory, fetchMemories, searchMemories, type Memory, type MemoryHit, type Workspace,
} from '../../lib/api'
import { FormDialog } from '../Settings/shared'
import { KINDS, KIND_LABEL, MemoryRow, hint, mono, selectStyle } from './shared'

type StateFilter = 'in_use' | 'held' | 'archived' | 'superseded' | 'all'
const STATE_PARAM: Record<StateFilter, string> = {
  in_use: 'active,conflict', held: 'held', archived: 'archived', superseded: 'superseded',
  all: 'active,conflict,held,archived,superseded',
}

function scoreLine(h: MemoryHit): string {
  const parts = [h.score.toFixed(2)]
  parts.push(`keyword ${h.keyword_rank ?? '–'}`)
  parts.push(`meaning ${h.meaning_rank ?? '–'}`)
  if (h.similarity !== null) parts.push(`similarity ${h.similarity.toFixed(2)}`)
  if (h.graph_rank !== null) parts.push(`graph ${h.graph_rank}`)
  if (h.rerank !== null) parts.push(`rerank ${h.rerank.toFixed(2)}`)
  return parts.join(' · ')
}

/** Every memory, filtered and searched the way agents search. */
export function AllTab({ names, workspaces, onChanged }: {
  names: Record<string, string>; workspaces: Workspace[]; onChanged: () => void
}) {
  const [q, setQ] = useState('')
  const [debounced, setDebounced] = useState('')
  const [workspace, setWorkspace] = useState('')
  const [kind, setKind] = useState('')
  const [state, setState] = useState<StateFilter>('in_use')
  const [sort, setSort] = useState('used')
  const [items, setItems] = useState<Memory[] | null>(null)
  const [total, setTotal] = useState(0)
  const [found, setFound] = useState<{ mode: string; note: string; cutoff: number; hits: MemoryHit[] } | null>(null)
  const [showWeak, setShowWeak] = useState(false)
  const [adding, setAdding] = useState(false)
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)

  useEffect(() => {
    const t = setTimeout(() => setDebounced(q.trim()), 300)
    return () => clearTimeout(t)
  }, [q])

  useEffect(() => {
    let live = true
    setError('')
    const params = { kind, workspace: workspace === '' ? undefined : workspace === '*' ? '' : workspace, state: STATE_PARAM[state], sort }
    if (debounced) {
      searchMemories({ ...params, q: debounced, limit: 30 })
        .then(d => { if (live) { setFound(d); setItems(null) } })
        .catch(e => { if (live) setError(e instanceof Error ? e.message : 'Search failed') })
    } else {
      fetchMemories({ ...params, limit: 200 })
        .then(d => { if (live) { setItems(d.items); setTotal(d.total); setFound(null) } })
        .catch(e => { if (live) setError(e instanceof Error ? e.message : 'Could not load memories') })
    }
    return () => { live = false }
  }, [debounced, workspace, kind, state, sort, reload])

  const strong = found?.hits.filter(h => h.relevance >= found.cutoff) ?? []
  const weak = found?.hits.filter(h => h.relevance < found.cutoff) ?? []

  return (
    <>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 12, alignItems: 'center' }}>
        <input aria-label="Search memories" value={q} onChange={e => setQ(e.target.value)}
          placeholder="Search memories, as agents do…" style={{ ...inputStyle, flex: '1 1 260px', maxWidth: 420, minHeight: 40 }} />
        <select aria-label="Workspace" value={workspace} onChange={e => setWorkspace(e.target.value)} style={selectStyle}>
          <option value="">All workspaces</option>
          <option value="*">Everywhere only</option>
          {workspaces.map(w => <option key={w.id} value={w.id}>{w.name || w.id}</option>)}
        </select>
        <select aria-label="Kind" value={kind} onChange={e => setKind(e.target.value)} style={selectStyle}>
          <option value="">All kinds</option>
          {KINDS.map(k => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
        </select>
        <select aria-label="State" value={state} onChange={e => setState(e.target.value as StateFilter)} style={selectStyle}>
          <option value="in_use">In use</option>
          <option value="held">Held for approval</option>
          <option value="archived">Archived</option>
          <option value="superseded">No longer true</option>
          <option value="all">Everything</option>
        </select>
        {!debounced && (
          <select aria-label="Sort" value={sort} onChange={e => setSort(e.target.value)} style={selectStyle}>
            <option value="used">Most used</option>
            <option value="new">Newest</option>
            <option value="confidence">Most confident</option>
            <option value="unused">Least opened</option>
          </select>
        )}
        <button className="btn-secondary btn-small" style={{ marginLeft: 'auto' }} onClick={() => setAdding(true)}>+ Add memory</button>
      </div>

      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, marginBottom: 8 }}>{error}</div>}

      {found && (
        <Card style={{ padding: 0 }}>
          <div style={{ padding: '10px 14px', ...hint }}>
            {strong.length ? `${strong.length} result${strong.length === 1 ? '' : 's'}, best first. The score shows why each matched.` : 'Nothing scores above the cut-off.'}
            {found.mode === 'keyword' && ' Keyword search only.'} {found.note}
          </div>
          {strong.map(h => <MemoryRow key={h.memory.id} m={h.memory} names={names} extra={<span style={{ ...mono, whiteSpace: 'nowrap' }}>{scoreLine(h)}</span>} />)}
          {weak.length > 0 && (
            <div style={{ padding: '10px 14px', borderTop: 'var(--bw) dashed var(--line2)', ...hint }}>
              {weak.length} more scored under the cut-off ({found.cutoff}). Agents never get these as hints.{' '}
              <button className="btn-ghost btn-small" onClick={() => setShowWeak(!showWeak)} aria-expanded={showWeak}>{showWeak ? 'Hide them' : 'Show them'}</button>
            </div>
          )}
          {showWeak && weak.map(h => <MemoryRow key={h.memory.id} m={h.memory} names={names} extra={<span style={{ ...mono, whiteSpace: 'nowrap' }}>{scoreLine(h)}</span>} />)}
        </Card>
      )}

      {items && (
        <Card style={{ padding: 0 }}>
          {items.length === 0 && (
            <div style={{ padding: 20, textAlign: 'center', ...hint }}>
              {state === 'in_use' && !kind && !workspace
                ? 'Nothing remembered yet. Agents save memories with remember, and you can add one here.'
                : 'No memories match these filters.'}
            </div>
          )}
          {items.map(m => <MemoryRow key={m.id} m={m} names={names} />)}
          {total > items.length && <div style={{ padding: '10px 14px', ...hint }}>Showing {items.length} of {total}. Search or filter to narrow it down.</div>}
        </Card>
      )}

      <AddMemoryDialog open={adding} onClose={() => setAdding(false)} workspaces={workspaces}
        onAdded={() => { setReload(r => r + 1); onChanged() }} />
    </>
  )
}

function AddMemoryDialog({ open, onClose, workspaces, onAdded }: {
  open: boolean; onClose: () => void; workspaces: Workspace[]; onAdded: () => void
}) {
  const [hintText, setHintText] = useState('')
  const [summary, setSummary] = useState('')
  const [points, setPoints] = useState('')
  const [kind, setKind] = useState('preference')
  const [scope, setScope] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => { if (open) { setHintText(''); setSummary(''); setPoints(''); setError('') } }, [open])

  const save = async () => {
    setSaving(true)
    setError('')
    try {
      await addMemory({ hint: hintText, summary, points: points.split('\n').map(p => p.trim()).filter(Boolean), kind, scope })
      onAdded()
      onClose()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save')
    } finally {
      setSaving(false)
    }
  }

  return (
    <FormDialog open={open} onClose={onClose} title="Add a memory" width={520} onSave={save}
      saveDisabled={!hintText.trim()} saving={saving} error={error} saveLabel="Save" savingLabel="Saving…">
      <Field label="Hint" hint="One line agents see, such as “Run pytest through uv”.">
        <input aria-label="Hint" autoFocus value={hintText} onChange={e => setHintText(e.target.value)} style={inputStyle} />
      </Field>
      <Field label="Summary" hint="A few sentences. Optional.">
        <textarea aria-label="Summary" value={summary} onChange={e => setSummary(e.target.value)} rows={3} style={{ ...inputStyle, resize: 'vertical' }} />
      </Field>
      <Field label="Key points" hint="One per line, up to 5.">
        <textarea aria-label="Key points" value={points} onChange={e => setPoints(e.target.value)} rows={3} style={{ ...inputStyle, resize: 'vertical' }} />
      </Field>
      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
        <Field label="Kind">
          <select aria-label="Kind" value={kind} onChange={e => setKind(e.target.value)} style={selectStyle}>
            {KINDS.map(k => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
          </select>
        </Field>
        <Field label="Used in">
          <select aria-label="Scope" value={scope} onChange={e => setScope(e.target.value)} style={selectStyle}>
            <option value="">Everywhere</option>
            {workspaces.map(w => <option key={w.id} value={w.id}>{w.name || w.id} only</option>)}
          </select>
        </Field>
      </div>
    </FormDialog>
  )
}
