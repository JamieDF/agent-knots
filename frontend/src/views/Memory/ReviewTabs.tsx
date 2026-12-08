import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Badge, Card, inputStyle } from '../../components/primitives'
import {
  approveAllMemories, deleteMemory, fetchMemories, fetchMemoryActivity, fetchMemoryConflicts, memoryAction,
  mergeMemory, settleMemoryConflict, undoMemoryActivity,
  type ConflictItem, type Memory, type MemoryActivity, type MemorySource,
} from '../../lib/api'
import { timeAgo } from '../../lib/format'
import { KindBadge, NEVER_OPENED_FLAG, hint, mono, scopeLabel } from './shared'

const rowStyle: React.CSSProperties = { padding: '12px 14px', borderTop: 'var(--bw) solid var(--line)' }
const sectionLabel: React.CSSProperties = { fontSize: 12, fontWeight: 700, color: 'var(--mut)', margin: '0 0 8px' }

function originText(o: MemorySource | null | undefined): string {
  if (!o) return 'origin not recorded'
  const who = o.who === 'you' ? 'you' : o.who === 'curator' ? 'curator' : o.who === 'curator:user' ? 'you, picked up by the curator' : o.who.startsWith('agent:') ? `${o.who.slice(6)} remember()` : o.who || 'unknown'
  return `${who}${o.label ? ` · from “${o.label}”` : ''} · ${timeAgo(o.ts)}`
}

function useLoad<T>(f: () => Promise<T>) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState('')
  const load = useCallback(() => { f().then(d => { setData(d); setError('') }).catch(e => setError(e instanceof Error ? e.message : 'Could not load')) }, [f])
  useEffect(load, [load])
  return { data, error, load, setError }
}

/** Everything not approved yet. Most are already in use: approving just
 * marks one as checked. */
export function UnapprovedTab({ names, onChanged }: { names: Record<string, string>; onChanged: () => void }) {
  const fetcher = useCallback(() => fetchMemories({ approved: 'false', state: 'active,held,conflict', sort: 'new', limit: 200, origin: true }), [])
  const { data, error, load, setError } = useLoad(fetcher)
  const [merging, setMerging] = useState<string | null>(null)
  const [mergeInto, setMergeInto] = useState('')
  const [discarding, setDiscarding] = useState<string | null>(null)

  const act = async (f: () => Promise<unknown>) => {
    try { await f(); setMerging(null); setDiscarding(null); load(); onChanged() } catch (e) { setError(e instanceof Error ? e.message : 'That didn’t work') }
  }
  if (!data) return <Card>{error ? <span role="alert" style={{ color: 'var(--err)' }}>{error}</span> : 'Loading…'}</Card>

  return (
    <Card style={{ padding: 0 }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px 14px', padding: '12px 14px' }}>
        <span style={{ flex: '1 1 260px', ...hint, fontSize: 13.5 }}>
          Memories you haven't approved yet. Most are already in use, because your approval setting lets them in. Approving one just marks it as checked.
        </span>
        {data.items.length > 1 && <button className="btn-secondary btn-small" onClick={() => act(approveAllMemories)}>Approve all {data.total}</button>}
      </div>
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, padding: '0 14px 8px' }}>{error}</div>}
      {data.items.length === 0 && <div style={{ ...rowStyle, textAlign: 'center', ...hint }}>Nothing waiting. Every memory has been approved.</div>}
      {data.items.map((m: Memory) => (
        <div key={m.id} style={rowStyle}>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', marginBottom: 4 }}>
            <KindBadge kind={m.kind} />
            {m.state === 'held' ? <Badge tone="warn">held: waiting for you</Badge> : <Badge tone="ok">in use</Badge>}
            {m.state === 'conflict' && <Badge tone="warn">▲ in conflict</Badge>}
            <span style={hint}>{scopeLabel(m.scope, names)} · {originText(m.origin)}</span>
          </div>
          {m.state === 'held' && m.reason && <div style={{ ...hint, fontSize: 13, marginBottom: 4, overflowWrap: 'anywhere' }}>{m.reason}</div>}
          <Link to={`/memory/${encodeURIComponent(m.id)}`} style={{ display: 'block', fontWeight: 600, color: 'var(--ink)', overflowWrap: 'anywhere', marginBottom: 8, textDecoration: 'none' }}>
            <span style={{ ...mono, marginRight: 6 }}>{m.id}</span>{m.hint}
          </Link>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
            <button className="btn-primary btn-small" onClick={() => act(() => memoryAction(m.id, 'approve'))}>Approve</button>
            <Link to={`/memory/${encodeURIComponent(m.id)}`} className="btn-secondary btn-small" style={{ textDecoration: 'none' }}>Edit</Link>
            {merging === m.id ? (
              <>
                <input aria-label="Merge into memory id" placeholder="m-12" value={mergeInto} onChange={e => setMergeInto(e.target.value)}
                  style={{ ...inputStyle, width: 90, minHeight: 36, fontFamily: 'var(--font-mono)' }} />
                <button className="btn-secondary btn-small" disabled={!mergeInto.trim()} onClick={() => act(() => mergeMemory(m.id, mergeInto.trim()))}>Merge</button>
                <button className="btn-ghost btn-small" onClick={() => setMerging(null)}>Cancel</button>
              </>
            ) : <button className="btn-secondary btn-small" onClick={() => { setMerging(m.id); setMergeInto('') }}>Merge with…</button>}
            {discarding === m.id ? (
              <>
                <button className="btn-danger btn-small" onClick={() => act(() => deleteMemory(m.id))}>Discard for good</button>
                <button className="btn-ghost btn-small" onClick={() => setDiscarding(null)}>Keep it</button>
              </>
            ) : <button className="btn-ghost btn-small" style={{ color: 'var(--err)' }} onClick={() => setDiscarding(m.id)}>Discard</button>}
          </div>
        </div>
      ))}
    </Card>
  )
}

function Side({ label, colour, m, meta }: { label: string; colour: string; m: Memory; meta: string }) {
  return (
    <Link to={`/memory/${encodeURIComponent(m.id)}`} style={{
      flex: '1 1 260px', minWidth: 0, display: 'block', textDecoration: 'none',
      border: 'var(--bw) solid var(--line)', borderLeft: `4px solid ${colour}`, borderRadius: 'var(--r-sm)', padding: '10px 12px',
    }}>
      <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--mut)', marginBottom: 4 }}>{label}</div>
      <div style={{ fontWeight: 600, color: 'var(--ink)', overflowWrap: 'anywhere' }}><span style={{ ...mono, marginRight: 6 }}>{m.id}</span>{m.hint}</div>
      <div style={{ ...hint, marginTop: 4 }}>{meta}</div>
    </Link>
  )
}

/** Unclear contradictions. Both stay in use while one settles by itself;
 * the buttons settle it now. */
export function ConflictsTab({ onChanged }: { onChanged: () => void }) {
  const { data, error, load, setError } = useLoad(fetchMemoryConflicts)
  const settle = async (id: number, outcome: 'keep_old' | 'take_new' | 'both') => {
    try { await settleMemoryConflict(id, outcome); load(); onChanged() } catch (e) { setError(e instanceof Error ? e.message : 'That didn’t work') }
  }
  if (!data) return <Card>{error ? <span role="alert" style={{ color: 'var(--err)' }}>{error}</span> : 'Loading…'}</Card>

  return (
    <Card style={{ padding: 0 }}>
      <div style={{ padding: '12px 14px', ...hint, fontSize: 13.5 }}>
        A contradiction that isn't clearly an exception or a change you asked for. Both stay in use, and agents see a “may have changed recently” note. Each one settles by itself; you only step in if you want to.
      </div>
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, padding: '0 14px 8px' }}>{error}</div>}
      {data.conflicts.length === 0 && <div style={{ ...rowStyle, textAlign: 'center', ...hint }}>No conflicts open.</div>}
      {data.conflicts.map((c: ConflictItem) => {
        const k = c.conflict.days_seen, total = c.conflict.needed
        const src = c.new_source
        return (
          <div key={c.conflict.id} style={{ ...rowStyle, padding: 14 }}>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10 }}>
              <Side label={`Established · seen in ${c.old.evidence} session${c.old.evidence === 1 ? '' : 's'}`} colour="var(--acc)" m={c.old} meta={`confidence ${c.old.confidence.toFixed(2)}`} />
              <Side label={`New · seen in ${c.new.evidence} session${c.new.evidence === 1 ? '' : 's'}`} colour="var(--warn)" m={c.new}
                meta={src ? originText(src) : `opened ${timeAgo(c.conflict.opened_at)}`} />
            </div>
            <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px 14px', marginTop: 10 }}>
              <div style={{ flex: '1 1 260px' }}>
                <div style={{ fontSize: 13, color: 'var(--ink)' }}>
                  Settling: the new way needs {total} more session{total === 1 ? '' : 's'} on different days{c.old.evidence >= 5 ? ' to replace one this established' : ''}. Seen {k} so far. If the old way shows up again first, the new one is treated as an exception.
                </div>
                <div aria-label={`${k} of ${total}`} style={{ display: 'flex', gap: 4, marginTop: 6 }}>
                  {Array.from({ length: total }, (_, i) => <span key={i} style={{ width: 28, height: 8, borderRadius: 4, background: i < k ? 'var(--acc)' : 'var(--line2)' }} />)}
                </div>
              </div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                <button className="btn-secondary btn-small" onClick={() => settle(c.conflict.id, 'keep_old')}>Keep old</button>
                <button className="btn-secondary btn-small" onClick={() => settle(c.conflict.id, 'take_new')}>Take new</button>
                <button className="btn-secondary btn-small" onClick={() => settle(c.conflict.id, 'both')}>Both, for different cases</button>
              </div>
            </div>
          </div>
        )
      })}
    </Card>
  )
}

const OUTCOME: Record<string, string> = {
  added: 'added', updated: 'updated', repeat: 'repeat', exception: 'skipped as an exception', conflict: 'conflict opened',
  replaced: 'replaced an older one', per_workspace: 'added for one workspace', keep_old: 'kept the old way',
  take_new: 'took the new way', both: 'kept both', merged: 'merged',
  'disputed (held)': 'disputed, out of use until you look', 'disputed (flagged)': 'disputed, still in use (yours)',
}

function ActivityRow({ a, onUndo }: { a: MemoryActivity; onUndo: () => void }) {
  const [open, setOpen] = useState(false)
  const when = new Date(a.ts * 1000)
  const stamp = Date.now() - when.getTime() < 86400000 ? timeAgo(a.ts) : when.toLocaleString(undefined, { weekday: 'short', hour: '2-digit', minute: '2-digit' })
  return (
    <div style={{ padding: '10px 0', borderTop: 'var(--bw) solid var(--line)' }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px 12px', alignItems: 'flex-start' }}>
        <span style={{ width: 96, flex: 'none', ...hint }}>{stamp}</span>
        <div style={{ flex: '1 1 220px', minWidth: 0 }}>
          <div style={{ fontWeight: 600, color: 'var(--ink)' }}>{a.title}{a.undone_at ? <span style={{ ...hint, fontWeight: 400 }}> · undone</span> : null}</div>
          <div style={{ ...hint, fontSize: 13 }}>{a.detail}</div>
        </div>
        {a.items.length > 0 && <button className="btn-ghost btn-small" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'Hide' : 'Details'}</button>}
        {a.can_undo && <button className="btn-ghost btn-small" onClick={onUndo}>Undo</button>}
      </div>
      {open && (
        <div style={{ margin: '6px 0 0 108px' }}>
          {a.items.map((it, i) => (
            <div key={i} style={{ padding: '4px 0', fontSize: 13, color: 'var(--ink)' }}>
              <Link to={`/memory/${encodeURIComponent(it.memory_id)}`} style={mono}>{it.memory_id}</Link> {it.hint}
              <span style={hint}> · {OUTCOME[it.outcome] ?? it.outcome}{it.other_id ? ` (${it.other_id})` : ''}{it.session ? ` · from “${it.session}”` : ''}</span>
              {it.why && <div style={{ ...hint, fontStyle: 'italic' }}>{it.why}</div>}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

/** What the curator did, with Undo, and whether memory helps. */
export function ActivityTab({ onChanged }: { onChanged: () => void }) {
  const { data, error, load, setError } = useLoad(fetchMemoryActivity)
  const undo = async (id: number) => {
    try { await undoMemoryActivity(id); load(); onChanged() } catch (e) { setError(e instanceof Error ? e.message : 'Undo failed') }
  }
  if (!data) return <Card>{error ? <span role="alert" style={{ color: 'var(--err)' }}>{error}</span> : 'Loading…'}</Card>
  const { hinted, opened } = data.last_30_days
  const rate = hinted ? Math.round((opened / hinted) * 100) : 0

  const log = (
    <Card large>
      <div style={sectionLabel}>Curator activity</div>
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, marginBottom: 8 }}>{error}</div>}
      {data.activity.length === 0 && <div style={hint}>Nothing yet. The curator logs each pass here.</div>}
      {data.activity.map(a => <ActivityRow key={a.id} a={a} onUndo={() => undo(a.id)} />)}
    </Card>
  )
  const help = (
    <Card large>
      <div style={sectionLabel}>Is memory helping? Last 30 days</div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 18, marginBottom: 10 }}>
        {[['Hints shown', hinted.toLocaleString()], ['Opened by agents', opened.toLocaleString()], ['Open rate', hinted ? `${rate}%` : '–']].map(([k, v]) => (
          <div key={k}><div style={hint}>{k}</div><div style={{ fontSize: 22, fontWeight: 700, color: 'var(--ink)' }}>{v}</div></div>
        ))}
      </div>
      {data.per_memory.map(p => {
        const r = p.hinted ? p.opened / p.hinted : 0
        const flag = p.hinted >= NEVER_OPENED_FLAG && p.opened === 0
        return (
          <Link key={p.memory.id} to={`/memory/${encodeURIComponent(p.memory.id)}`} style={{ display: 'grid', gridTemplateColumns: 'minmax(0,1fr) 90px 44px', gap: 8, alignItems: 'center', padding: '5px 0', fontSize: 13, textDecoration: 'none' }}>
            <span style={{ color: 'var(--ink)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{p.memory.hint}</span>
            <span style={{ height: 8, borderRadius: 4, background: 'var(--line2)', overflow: 'hidden' }}>
              <span style={{ display: 'block', height: '100%', width: `${Math.max(2, Math.round(r * 100))}%`, background: flag ? 'var(--err)' : 'var(--acc)' }} />
            </span>
            <span style={{ textAlign: 'right', color: flag ? 'var(--err)' : 'var(--mut)', fontVariantNumeric: 'tabular-nums' }}>{Math.round(r * 100)}%</span>
          </Link>
        )
      })}
      {data.per_memory.length === 0 && <div style={hint}>No hints shown in the last 30 days.</div>}
      <div style={{ ...hint, marginTop: 8 }}>Hinted {NEVER_OPENED_FLAG}+ times and never opened: flagged in red.</div>
    </Card>
  )
  return <div className="memory-activity">{log}{help}</div>
}
