import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Badge, Card, inputStyle } from '../../components/primitives'
import Markdown from '../../components/Markdown'
import { editKbNote, fetchKbUnapproved, reviewKbNote, type KbDocument } from '../../lib/api'
import { timeAgo } from '../../lib/format'
import { authorText, hint, mono, rowStyle } from './shared'

const docLink = (id: string) => `/knowledge/${encodeURIComponent(id.split('/')[0])}/doc/${encodeURIComponent(id.split('/').slice(1).join('/'))}`

/** Notes agents added that wait for you. Approving one lets other
 * agents find it; rejecting keeps it out, with your reason, for audit. */
export function UnapprovedTab({ onChanged }: { onChanged: () => void }) {
  const [data, setData] = useState<{ documents: KbDocument[]; total: number } | null>(null)
  const [error, setError] = useState('')
  const [editing, setEditing] = useState<string | null>(null)
  const [draft, setDraft] = useState({ title: '', text: '' })
  const [rejecting, setRejecting] = useState<string | null>(null)
  const [reason, setReason] = useState('')
  const load = useCallback(() => {
    fetchKbUnapproved().then(setData).catch(e => setError(e instanceof Error ? e.message : 'Could not load'))
  }, [])
  useEffect(load, [load])
  const act = async (f: () => Promise<unknown>) => {
    try { await f(); setEditing(null); setRejecting(null); setError(''); load(); onChanged() } catch (e) { setError(e instanceof Error ? e.message : 'That didn’t work') }
  }
  if (!data) return <Card>{error ? <span role="alert" style={{ color: 'var(--err)' }}>{error}</span> : 'Loading…'}</Card>

  return (
    <Card style={{ padding: 0 }}>
      <div style={{ padding: '12px 14px', ...hint, fontSize: 13.5 }}>
        Notes agents added with add_to_kb, waiting for you. Other agents can't find them until you approve. Agents never change your own documents.
      </div>
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, padding: '0 14px 8px' }}>{error}</div>}
      {data.documents.length === 0 && <div style={{ ...rowStyle, textAlign: 'center', ...hint }}>Nothing waiting.</div>}
      {data.documents.map(d => (
        <div key={d.id} style={rowStyle}>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', marginBottom: 4 }}>
            <Badge tone="warn">waiting for you</Badge>
            <span style={hint}>{d.kb_name} · by {authorText(d.author)} · {timeAgo(d.indexed_at)}</span>
            {d.about && <span style={hint}>· about <Link to={docLink(d.about)}>{d.about}</Link></span>}
          </div>
          {editing === d.id ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8, margin: '6px 0 8px' }}>
              <input aria-label="Title" value={draft.title} onChange={e => setDraft({ ...draft, title: e.target.value })} style={{ ...inputStyle, minHeight: 40 }} />
              <textarea aria-label="Text" rows={8} value={draft.text} onChange={e => setDraft({ ...draft, text: e.target.value })} style={inputStyle} />
            </div>
          ) : (
            <>
              <Link to={docLink(d.id)} style={{ display: 'block', fontWeight: 600, color: 'var(--ink)', overflowWrap: 'anywhere', textDecoration: 'none' }}>
                <span style={{ ...mono, marginRight: 6 }}>kb:{d.id}</span>{d.title}
              </Link>
              <div style={{ margin: '6px 0 8px', maxHeight: 220, overflow: 'auto' }}><Markdown>{d.text ?? ''}</Markdown></div>
            </>
          )}
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
            {editing === d.id ? (
              <>
                <button className="btn-primary btn-small" onClick={() => act(async () => { await editKbNote(d.id, draft); await reviewKbNote(d.id, 'approve') })}>Save and approve</button>
                <button className="btn-secondary btn-small" onClick={() => act(() => editKbNote(d.id, draft))}>Save</button>
                <button className="btn-ghost btn-small" onClick={() => setEditing(null)}>Cancel</button>
              </>
            ) : (
              <>
                <button className="btn-primary btn-small" onClick={() => act(() => reviewKbNote(d.id, 'approve'))}>Approve</button>
                <button className="btn-secondary btn-small" onClick={() => { setEditing(d.id); setDraft({ title: d.title, text: d.text ?? '' }) }}>Edit</button>
                {rejecting === d.id ? (
                  <>
                    <input aria-label="Why reject it (optional)" placeholder="Why? (optional)" value={reason} onChange={e => setReason(e.target.value)}
                      style={{ ...inputStyle, width: 220, minHeight: 36 }} />
                    <button className="btn-danger btn-small" onClick={() => act(() => reviewKbNote(d.id, 'reject', reason))}>Reject</button>
                    <button className="btn-ghost btn-small" onClick={() => setRejecting(null)}>Cancel</button>
                  </>
                ) : <button className="btn-ghost btn-small" style={{ color: 'var(--err)' }} onClick={() => { setRejecting(d.id); setReason('') }}>Reject</button>}
              </>
            )}
          </div>
        </div>
      ))}
    </Card>
  )
}
