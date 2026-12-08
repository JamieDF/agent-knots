import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import DeskLayout from '../../components/DeskLayout'
import { Card, inputStyle } from '../../components/primitives'
import {
  deleteMemory, editMemory, fetchMemory, memoryAction, pinMemory, restoreMemoryVersion,
  type MemoryDetail as Detail, type MemoryKind,
} from '../../lib/api'
import { timeAgo } from '../../lib/format'
import { KINDS, KIND_LABEL, KindBadge, hint, mono, scopeLabel, selectStyle, stateBadges, useWorkspaceNames } from './shared'

const label: React.CSSProperties = { fontSize: 12, fontWeight: 700, color: 'var(--mut)', margin: '0 0 6px' }
const rowLine: React.CSSProperties = { padding: '8px 0', borderTop: 'var(--bw) solid var(--line)' }

function who(w: string): string {
  if (w === 'you') return 'you'
  if (w === 'curator') return 'curator'
  if (w === 'curator:user') return 'you, picked up by the curator'
  return w.startsWith('agent:') ? w.slice(6) : w || 'unknown'
}

function howLabel(how: string): string {
  return ({ created: 'First version', edit: 'Edited', restore: 'Restored', 'adds detail': 'Added detail' } as Record<string, string>)[how] ?? how
}

/** One memory: its text (editable), scope, sources, history and use. */
export function MemoryDetail({ id }: { id: string }) {
  const navigate = useNavigate()
  const { names, list: workspaces } = useWorkspaceNames()
  const [d, setD] = useState<Detail | null>(null)
  const [error, setError] = useState('')
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState({ hint: '', summary: '', points: '', kind: 'fact' as MemoryKind, scope: '' })
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [allSources, setAllSources] = useState(false)

  const load = useCallback(() => {
    fetchMemory(id).then(setD).catch(e => setError(e instanceof Error ? e.message : 'Could not load'))
  }, [id])
  useEffect(load, [load])

  const act = async (f: () => Promise<unknown>) => {
    setError('')
    try { await f(); load() } catch (e) { setError(e instanceof Error ? e.message : 'That didn’t work') }
  }

  if (!d) {
    return <DeskLayout><Card>{error ? <span role="alert" style={{ color: 'var(--err)' }}>{error}</span> : 'Loading…'}</Card></DeskLayout>
  }
  const m = d.memory
  const startEdit = () => {
    setDraft({ hint: m.hint, summary: m.summary, points: m.points.join('\n'), kind: m.kind, scope: m.scope })
    setEditing(true)
  }
  const saveEdit = () => act(async () => {
    await editMemory(m.id, { hint: draft.hint, summary: draft.summary, points: draft.points.split('\n').map(p => p.trim()).filter(Boolean), kind: draft.kind, scope: draft.scope })
    setEditing(false)
  })
  const sources = allSources ? d.sources : d.sources.slice(0, 4)
  const rate = m.hinted ? Math.round((m.opened / m.hinted) * 100) : 0

  const main = (
    <Card large>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', marginBottom: 8 }}>
        <KindBadge kind={m.kind} />
        {m.approved && <span style={{ fontSize: 12, color: 'var(--ok)', fontWeight: 600 }}>✓ approved</span>}
        {stateBadges(m)}
        <span style={hint}>Used in: {scopeLabel(m.scope, names)}</span>
      </div>
      {d.about.length > 0 && (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', marginBottom: 10 }}>
          <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--mut)' }}>About</span>
          {d.about.map(e => (
            <Link key={e.id} to={`/memory?tab=graph&entity=${encodeURIComponent(e.id)}`} className="btn-secondary btn-small" style={{ textDecoration: 'none', minHeight: 28, padding: '0 10px', fontSize: 12.5 }}>{e.name}</Link>
          ))}
        </div>
      )}
      {editing ? (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <input aria-label="Hint" value={draft.hint} onChange={e => setDraft({ ...draft, hint: e.target.value })} style={{ ...inputStyle, fontSize: 15, fontWeight: 600 }} />
          <textarea aria-label="Summary" value={draft.summary} onChange={e => setDraft({ ...draft, summary: e.target.value })} rows={4} style={{ ...inputStyle, resize: 'vertical' }} />
          <textarea aria-label="Key points" value={draft.points} onChange={e => setDraft({ ...draft, points: e.target.value })} rows={4} placeholder="One key point per line" style={{ ...inputStyle, resize: 'vertical' }} />
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
            <select aria-label="Kind" value={draft.kind} onChange={e => setDraft({ ...draft, kind: e.target.value as MemoryKind })} style={selectStyle}>
              {KINDS.map(k => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
            </select>
            <select aria-label="Used in" value={draft.scope} onChange={e => setDraft({ ...draft, scope: e.target.value })} style={selectStyle}>
              <option value="">Everywhere</option>
              {workspaces.map(w => <option key={w.id} value={w.id}>{w.name || w.id} only</option>)}
            </select>
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            <button className="btn-primary" disabled={!draft.hint.trim()} onClick={saveEdit}>Save</button>
            <button className="btn-secondary" onClick={() => setEditing(false)}>Cancel</button>
          </div>
        </div>
      ) : (
        <>
          <div style={{ fontSize: 19, fontWeight: 700, color: 'var(--ink)', marginBottom: 10, overflowWrap: 'anywhere' }}>{m.hint}</div>
          {m.summary && <><div style={label}>Summary</div><div style={{ color: 'var(--ink)', marginBottom: 12, whiteSpace: 'pre-wrap' }}>{m.summary}</div></>}
          {m.points.length > 0 && <><div style={label}>Key points</div><ul style={{ margin: '0 0 14px 18px', color: 'var(--ink)' }}>{m.points.map((p, i) => <li key={i}>{p}</li>)}</ul></>}
          {d.conflicts.map(c => (
            <div key={c.id} style={{ fontSize: 13, color: 'var(--ink)', background: 'var(--card2)', borderLeft: '3px solid var(--warn)', padding: '8px 10px', borderRadius: 'var(--r-sm)', marginBottom: 12 }}>
              ▲ In conflict with <Link to={`/memory/${encodeURIComponent(c.other.id)}`}>{c.other.id}: {c.other.hint}</Link>.
              {' '}Both are in use while it settles: the newer one has been seen again in {c.days_seen} of the {c.needed} sessions it needs.
              {' '}<Link to="/memory?tab=conflicts">Settle it now</Link>
            </div>
          ))}
          {m.state === 'held' && m.reason && (
            <div style={{ fontSize: 13, color: 'var(--ink)', background: 'var(--card2)', borderLeft: '3px solid var(--warn)', padding: '8px 10px', borderRadius: 'var(--r-sm)', marginBottom: 12, overflowWrap: 'anywhere' }}>
              ▲ Out of use until you approve it. {m.reason}
            </div>
          )}
          {m.state === 'superseded' && (
            <div style={{ ...hint, marginBottom: 12 }}>
              No longer true since {m.superseded_at ? timeAgo(m.superseded_at) : 'a while ago'}.
              {d.superseded_by && <> Replaced by <Link to={`/memory/${d.superseded_by.id}`}>{d.superseded_by.id}: {d.superseded_by.hint}</Link>.</>} {m.reason}
            </div>
          )}
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
            <button className="btn-secondary btn-small" onClick={startEdit}>Edit</button>
            {!m.approved && m.state !== 'superseded' && <button className="btn-primary btn-small" onClick={() => act(() => memoryAction(m.id, 'approve'))}>Approve</button>}
            <button className="btn-secondary btn-small" onClick={() => act(() => pinMemory(m.id, !m.pinned))}>{m.pinned ? 'Unpin' : 'Pin'}</button>
            {m.state === 'archived'
              ? <button className="btn-secondary btn-small" onClick={() => act(() => memoryAction(m.id, 'unarchive'))}>Unarchive</button>
              : m.state !== 'superseded' && <button className="btn-secondary btn-small" onClick={() => act(() => memoryAction(m.id, 'archive'))}>Archive</button>}
            {confirmDelete ? (
              <>
                <button className="btn-danger btn-small" onClick={() => act(async () => { await deleteMemory(m.id); navigate('/memory') })}>Delete for good</button>
                <button className="btn-ghost btn-small" onClick={() => setConfirmDelete(false)}>Keep it</button>
              </>
            ) : <button className="btn-ghost btn-small" style={{ color: 'var(--err)' }} onClick={() => setConfirmDelete(true)}>Delete</button>}
          </div>
        </>
      )}
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, marginTop: 8 }}>{error}</div>}
    </Card>
  )

  const sourcesCard = (
    <Card large>
      <div style={label}>Sources · {d.source_count} session{d.source_count === 1 ? '' : 's'} (first seen, then the latest)</div>
      {d.sources.length === 0 && <div style={hint}>No source recorded.</div>}
      {sources.map(s => (
        <div key={s.id} style={rowLine}>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'baseline' }}>
            <b style={{ color: 'var(--ink)', fontSize: 13.5 }}>{s.kind === 'first' ? 'First seen' : s.kind === 'echo' ? 'Repeated after being shown it (not counted)' : 'Backed up'}</b>
            {s.session_id
              ? <Link to={`/agent/${encodeURIComponent(s.session_id)}`} style={{ fontWeight: 600, fontSize: 13.5 }}>{s.label || s.session_name || s.session_id}</Link>
              : <span style={{ fontWeight: 600, fontSize: 13.5, color: 'var(--ink)' }}>{s.label}</span>}
            <span style={hint}>{who(s.who)} · {timeAgo(s.ts)}</span>
          </div>
          {s.quote && s.quote !== m.hint && <div style={{ ...hint, fontStyle: 'italic', overflowWrap: 'anywhere' }}>“{s.quote}”</div>}
        </div>
      ))}
      {d.sources.length > 4 && <button className="btn-ghost btn-small" onClick={() => setAllSources(!allSources)}>{allSources ? 'Show fewer' : `Show all ${d.sources.length}`}</button>}
    </Card>
  )

  const useCard = (
    <Card large>
      <div style={label}>Is it helping?</div>
      <div style={{ display: 'flex', gap: 20, flexWrap: 'wrap', marginBottom: 8 }}>
        {[['Confidence', m.confidence.toFixed(2)], ['Hinted', m.hinted.toLocaleString()], ['Opened', `${m.opened.toLocaleString()}${m.hinted ? ` (${rate}%)` : ''}`]].map(([k, v]) => (
          <div key={k}><div style={hint}>{k}</div><div style={{ fontSize: 18, fontWeight: 700, color: 'var(--ink)' }}>{v}</div></div>
        ))}
      </div>
      {d.uses.length === 0 ? <div style={hint}>Not hinted to any session yet.</div> : (
        <>
          <div style={{ ...label, marginTop: 10 }}>Used in</div>
          {d.uses.slice(0, 8).map(u => (
            <div key={u.session_id} style={{ ...rowLine, display: 'flex', gap: 8, alignItems: 'baseline', flexWrap: 'wrap' }}>
              <Link to={`/agent/${encodeURIComponent(u.session_id)}`} style={{ fontSize: 13.5, fontWeight: 600 }}>{u.session_name || u.session_id}</Link>
              <span style={hint}>{u.opened ? 'opened' : 'hinted'} · {timeAgo(u.ts)}</span>
            </div>
          ))}
        </>
      )}
    </Card>
  )

  const historyCard = (
    <Card large>
      <div style={label}>History</div>
      {d.versions.map((v, i) => (
        <div key={v.id} style={{ ...rowLine, display: 'flex', gap: 10, alignItems: 'center' }}>
          <span style={{ ...hint, width: 70, flex: 'none' }}>{timeAgo(v.ts)}</span>
          <span style={{ flex: 1, minWidth: 0, color: 'var(--ink)', fontSize: 13.5 }}>
            {howLabel(v.how)}{i === 0 ? ' · current' : ''}
            <span style={{ display: 'block', ...hint, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{v.hint}</span>
          </span>
          {i > 0 && <button className="btn-ghost btn-small" onClick={() => act(() => restoreMemoryVersion(m.id, v.id))}>Restore</button>}
        </div>
      ))}
    </Card>
  )

  return (
    <DeskLayout scale="wide">
      <div style={{ ...hint, marginBottom: 8 }}><Link to="/memory">Memory</Link> › <span style={mono}>{m.id}</span></div>
      <div className="memory-split">
        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>{main}{sourcesCard}</div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>{useCard}{historyCard}</div>
      </div>
    </DeskLayout>
  )
}
