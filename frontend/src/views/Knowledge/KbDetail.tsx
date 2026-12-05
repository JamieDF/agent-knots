import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import DeskLayout from '../../components/DeskLayout'
import { Badge, Card, Toggle, inputStyle } from '../../components/primitives'
import {
  addKbNote, addKbSource, deleteKbSource, deleteKnowledgeBase, fetchKbDocuments, fetchKnowledgeBase, indexKnowledgeBase,
  saveKbAttachments, searchKnowledgeBase, updateKnowledgeBase, uploadKbFile,
  type KbAdditions, type KbDocument, type KbHit, type KnowledgeBase,
} from '../../lib/api'
import { timeAgo } from '../../lib/format'
import { MemoryTabs } from '../Memory/shared'
import {
  AttachmentsEditor, KIND_LABEL, SourceForm, StatusBadge, UploadBox, authorText, hint, mono, rowStyle, select, sourceText, useTargets,
} from './shared'

const err = (e: unknown) => e instanceof Error ? e.message : 'That didn’t work'

export function KbDetail({ id }: { id: string }) {
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') ?? 'documents'
  const targets = useTargets()
  const [kb, setKb] = useState<KnowledgeBase | null>(null)
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)
  const load = useCallback(() => {
    fetchKnowledgeBase(id).then(k => { setKb(k); setError('') }).catch(e => setError(err(e)))
  }, [id])
  useEffect(load, [load])
  const busy = kb && kb.status.state !== 'idle'
  useEffect(() => {
    if (!busy) return
    const t = setInterval(() => { load(); setReload(r => r + 1) }, 2000)
    return () => clearInterval(t)
  }, [busy, load])

  if (!kb) {
    return <DeskLayout scale="wide"><Card>{error ? <span role="alert" style={{ color: 'var(--err)' }}>{error}</span> : 'Loading…'}</Card></DeskLayout>
  }
  const act = async (f: () => Promise<unknown>) => {
    try { await f(); setError(''); load() } catch (e) { setError(err(e)) }
  }
  const tabs = [
    { id: 'documents', label: 'Documents', count: kb.counts.documents },
    { id: 'search', label: 'Search' },
    { id: 'sources', label: 'Sources', count: kb.sources.length },
    { id: 'applies', label: 'Where it applies', count: kb.attachments.length },
    { id: 'activity', label: 'Activity' },
  ]
  const s = kb.status

  return (
    <DeskLayout scale="wide">
      <div className="page-head">
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={hint}><Link to="/knowledge">Knowledge</Link> ›</div>
          <h1 className="page-title" style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            {kb.name} <StatusBadge kb={kb} />
          </h1>
          <div className="page-sub">
            {kb.description || 'No description.'} <span style={mono}>{kb.id}</span>
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <label style={{ ...hint, display: 'flex', alignItems: 'center', gap: 6 }}>
            <Toggle checked={kb.enabled} label="In use" onChange={v => act(() => updateKnowledgeBase(id, { enabled: v }))} /> In use
          </label>
          <button className="btn-secondary btn-small" disabled={!!busy} onClick={() => act(() => indexKnowledgeBase(id))}>Refresh now</button>
        </div>
      </div>
      {s.state === 'indexing' && (
        <div role="status" style={{ ...hint, marginBottom: 10 }}>
          {s.phase === 'summaries' ? 'Writing summaries' : 'Reading sources'}{s.total ? `: ${s.done ?? 0} of ${s.total}` : ''}
          {s.current ? ` · ${s.current}` : ''}
        </div>
      )}
      {kb.counts.held > 0 && (
        <div role="status" style={{ marginBottom: 10, fontSize: 13.5 }}>
          <Badge tone="warn">{kb.counts.held} agent note{kb.counts.held === 1 ? '' : 's'} waiting</Badge>{' '}
          <Link to="/knowledge?tab=unapproved">Review them</Link>
        </div>
      )}
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, marginBottom: 10 }}>{error}</div>}
      <MemoryTabs tabs={tabs} value={tab} onChange={t => setParams(t === 'documents' ? {} : { tab: t })} />
      {tab === 'documents' && <DocumentsTab key={reload} kb={kb} />}
      {tab === 'search' && <SearchTab kb={kb} />}
      {tab === 'sources' && (
        <SourcesTab kb={kb} targets={targets} onChanged={load} onError={setError}
          onDelete={async () => { await deleteKnowledgeBase(id); navigate('/knowledge') }}
          onSave={change => act(() => updateKnowledgeBase(id, change))} />
      )}
      {tab === 'applies' && (
        <Card>
          <div style={{ ...hint, marginBottom: 10 }}>Sessions in these places get hints from this knowledge base and can search it.</div>
          <AttachmentsEditor value={kb.attachments} targets={targets} onChange={v => act(() => saveKbAttachments(id, v))} />
        </Card>
      )}
      {tab === 'activity' && (
        <Card style={{ padding: 0 }}>
          {(kb.activity ?? []).length === 0 && <div style={{ ...rowStyle, borderTop: 'none', ...hint }}>Nothing yet.</div>}
          {(kb.activity ?? []).map(a => (
            <div key={a.id} style={{ ...rowStyle }}>
              <div style={{ fontWeight: 600, fontSize: 13.5, color: 'var(--ink)' }}>{a.title}</div>
              <div style={hint}>{timeAgo(a.ts)}{a.detail ? ` · ${a.detail}` : ''}</div>
            </div>
          ))}
        </Card>
      )}
    </DeskLayout>
  )
}

function DocumentsTab({ kb }: { kb: KnowledgeBase }) {
  const [q, setQ] = useState('')
  const [state, setState] = useState('active')
  const [data, setData] = useState<{ documents: KbDocument[]; total: number } | null>(null)
  const [adding, setAdding] = useState(false)
  const [note, setNote] = useState({ title: '', text: '' })
  const [error, setError] = useState('')
  const load = useCallback(() => {
    fetchKbDocuments(kb.id, { q, state, limit: 200 }).then(setData).catch(e => setError(err(e)))
  }, [kb.id, q, state])
  useEffect(load, [load])

  return (
    <Card style={{ padding: 0 }}>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', padding: '12px 14px', alignItems: 'center' }}>
        <input aria-label="Filter documents" placeholder="Filter by title or path" value={q} onChange={e => setQ(e.target.value)}
          style={{ ...inputStyle, flex: '1 1 220px', width: 'auto', minHeight: 40 }} />
        <select aria-label="State" style={select} value={state} onChange={e => setState(e.target.value)}>
          <option value="active">In use</option>
          <option value="held">Waiting for approval</option>
          <option value="rejected">Rejected</option>
          <option value="">All</option>
        </select>
        <button className="btn-secondary btn-small" onClick={() => setAdding(a => !a)}>Add a note</button>
      </div>
      {adding && (
        <div style={{ ...rowStyle, display: 'flex', flexDirection: 'column', gap: 8 }}>
          <input aria-label="Note title" placeholder="Title" value={note.title} onChange={e => setNote({ ...note, title: e.target.value })} style={{ ...inputStyle, minHeight: 40 }} />
          <textarea aria-label="Note text" placeholder="Markdown" rows={6} value={note.text} onChange={e => setNote({ ...note, text: e.target.value })} style={inputStyle} />
          <div style={{ display: 'flex', gap: 8 }}>
            <button className="btn-primary btn-small" disabled={!note.title.trim() || !note.text.trim()} onClick={async () => {
              try { await addKbNote(kb.id, note); setNote({ title: '', text: '' }); setAdding(false); load() } catch (e) { setError(err(e)) }
            }}>Save note</button>
            <button className="btn-ghost btn-small" onClick={() => setAdding(false)}>Cancel</button>
          </div>
        </div>
      )}
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, padding: '0 14px 8px' }}>{error}</div>}
      {data && data.documents.length === 0 && <div style={{ ...rowStyle, ...hint, textAlign: 'center' }}>
        {kb.status.state !== 'idle' ? 'Indexing…' : 'No documents here.'}
      </div>}
      {data?.documents.map(d => (
        <Link key={d.id} to={`/knowledge/${encodeURIComponent(kb.id)}/doc/${encodeURIComponent(d.id.split('/').slice(1).join('/'))}`}
          className="ak-list-row" style={{ ...rowStyle, display: 'block', color: 'inherit', textDecoration: 'none' }}>
          <div style={{ fontWeight: 600, color: 'var(--ink)', fontSize: 14, overflowWrap: 'anywhere' }}>{d.title || d.path}</div>
          {d.summary && <div style={{ fontSize: 13, color: 'var(--ink2)', marginTop: 2 }}>{d.summary}</div>}
          <div style={{ ...hint, display: 'flex', flexWrap: 'wrap', gap: '2px 12px', marginTop: 4 }}>
            <span style={{ ...mono, overflowWrap: 'anywhere' }}>{d.path}</span>
            <span>{d.chunks} chunk{d.chunks === 1 ? '' : 's'}</span>
            <span>hinted {d.hinted} · opened {d.opened}</span>
            {d.source_kind === 'agent' && <span>note by {authorText(d.author)}</span>}
            {d.state === 'held' && <Badge tone="warn">waiting for approval</Badge>}
            {d.state === 'rejected' && <Badge>rejected</Badge>}
          </div>
        </Link>
      ))}
      {data && data.total > data.documents.length && <div style={{ ...rowStyle, ...hint }}>Showing {data.documents.length} of {data.total}. Filter to narrow it down.</div>}
    </Card>
  )
}

/** What an agent would get for a query, with the scores behind it. */
function SearchTab({ kb }: { kb: KnowledgeBase }) {
  const [q, setQ] = useState('')
  const [r, setR] = useState<{ hits: KbHit[]; below_cutoff: KbHit[]; mode: string; cutoff: number; note: string } | null>(null)
  const [error, setError] = useState('')
  const run = async () => {
    try { setR(await searchKnowledgeBase(kb.id, q)); setError('') } catch (e) { setError(err(e)) }
  }
  const row = (h: KbHit, dim = false) => (
    <Link key={h.chunk.id} to={`/knowledge/${encodeURIComponent(kb.id)}/chunk/${h.chunk.id.split('#')[1]}`}
      style={{ ...rowStyle, display: 'block', color: 'inherit', textDecoration: 'none', opacity: dim ? 0.6 : 1 }}>
      <div style={{ fontWeight: 600, color: 'var(--ink)', fontSize: 13.5, overflowWrap: 'anywhere' }}>
        <span style={{ ...mono, marginRight: 6 }}>kb:{h.chunk.id}</span>{h.chunk.heading || h.document.title}
      </div>
      <div style={{ ...hint, marginTop: 2 }}>
        relevance {h.relevance.toFixed(3)}
        {h.similarity !== null && ` · similarity ${h.similarity.toFixed(3)}`}
        {h.rerank !== null && ` · rerank ${h.rerank.toFixed(3)}`}
        {h.keyword_rank !== null && ` · keyword #${h.keyword_rank}`}
      </div>
      <div style={{ fontSize: 13, color: 'var(--ink2)', marginTop: 4, display: '-webkit-box', WebkitLineClamp: 3, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>{h.chunk.text}</div>
    </Link>
  )
  return (
    <Card style={{ padding: 0 }}>
      <form onSubmit={e => { e.preventDefault(); if (q.trim()) run() }} style={{ display: 'flex', gap: 8, padding: '12px 14px' }}>
        <input aria-label="Search this knowledge base" placeholder="Ask what an agent might ask" value={q} onChange={e => setQ(e.target.value)}
          style={{ ...inputStyle, flex: 1, minHeight: 40 }} />
        <button className="btn-primary btn-small" disabled={!q.trim()}>Search</button>
      </form>
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, padding: '0 14px 8px' }}>{error}</div>}
      {r && (
        <>
          <div style={{ ...hint, padding: '0 14px 10px' }}>
            {r.mode} search · hint cut-off {r.cutoff} · {r.hits.length} would be hints{r.note ? ` · ${r.note}` : ''}
          </div>
          {r.hits.map(h => row(h))}
          {r.below_cutoff.length > 0 && <div style={{ ...rowStyle, fontSize: 12, fontWeight: 700, color: 'var(--mut)' }}>Below the cut-off (search_kb still finds these)</div>}
          {r.below_cutoff.slice(0, 8).map(h => row(h, true))}
        </>
      )}
    </Card>
  )
}

function SourcesTab({ kb, targets, onChanged, onError, onDelete, onSave }: {
  kb: KnowledgeBase; targets: ReturnType<typeof useTargets>; onChanged: () => void; onError: (e: string) => void
  onDelete: () => Promise<void>; onSave: (c: Partial<Pick<KnowledgeBase, 'name' | 'description' | 'agent_additions'>>) => void
}) {
  const [uploading, setUploading] = useState('')
  const [confirm, setConfirm] = useState(false)
  const [name, setName] = useState(kb.name)
  const [description, setDescription] = useState(kb.description)
  const upload = async (files: File[]) => {
    try {
      for (const [i, f] of files.entries()) { setUploading(`Uploading ${i + 1} of ${files.length}…`); await uploadKbFile(kb.id, f) }
      onChanged()
    } catch (e) { onError(err(e)) }
    setUploading('')
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <Card style={{ padding: 0 }}>
        {kb.sources.length === 0 && <div style={{ ...rowStyle, borderTop: 'none', ...hint }}>No sources yet.</div>}
        {kb.sources.map((s, i) => (
          <div key={s.id} style={{ ...rowStyle, borderTop: i ? rowStyle.borderTop : 'none', display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
            <span style={{ ...hint, width: 90, flex: 'none' }}>{KIND_LABEL[s.kind]}</span>
            <div style={{ flex: '1 1 240px', minWidth: 0 }}>
              <div style={{ fontSize: 13.5, overflowWrap: 'anywhere', color: 'var(--ink)' }}>{sourceText(s, targets)}</div>
              <div style={hint}>{s.checked_at ? `checked ${timeAgo(s.checked_at)}` : 'not checked yet'}</div>
              {s.error && <div role="alert" style={{ color: 'var(--err)', fontSize: 12.5 }}>{s.error}</div>}
            </div>
            <button className="btn-ghost btn-small" style={{ color: 'var(--err)' }} onClick={async () => {
              try { await deleteKbSource(s.id); onChanged() } catch (e) { onError(err(e)) }
            }}>Remove</button>
          </div>
        ))}
      </Card>
      <Card>
        <div style={{ fontWeight: 600, fontSize: 15, color: 'var(--ink)', marginBottom: 10 }}>Add a source</div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <SourceForm targets={targets} onAdd={async s => { try { await addKbSource(kb.id, s); onChanged() } catch (e) { onError(err(e)) } }} />
          <UploadBox onFiles={upload} busy={uploading} />
        </div>
      </Card>
      <Card>
        <div style={{ fontWeight: 600, fontSize: 15, color: 'var(--ink)', marginBottom: 10 }}>About this knowledge base</div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          <input aria-label="Name" value={name} onChange={e => setName(e.target.value)} style={{ ...inputStyle, minHeight: 40 }} />
          <input aria-label="Description" value={description} onChange={e => setDescription(e.target.value)} placeholder="What's in it and when it helps" style={{ ...inputStyle, minHeight: 40 }} />
          <div><button className="btn-secondary btn-small" disabled={name === kb.name && description === kb.description}
            onClick={() => onSave({ name, description })}>Save</button></div>
        </div>
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', marginTop: 14 }}>
          <span style={{ flex: '1 1 240px', fontSize: 13.5 }}>
            <b>Agent notes</b>
            <span style={{ ...hint, display: 'block' }}>Notes agents add with add_to_kb. They never change your documents.</span>
          </span>
          <select aria-label="Agent additions" style={select} value={kb.agent_additions} onChange={e => onSave({ agent_additions: e.target.value as KbAdditions })}>
            <option value="hold">Hold for my approval</option>
            <option value="use">Use straight away</option>
            <option value="off">Off</option>
          </select>
        </div>
        <div style={{ marginTop: 16, display: 'flex', gap: 8, alignItems: 'center' }}>
          {confirm ? (
            <>
              <button className="btn-danger btn-small" onClick={() => onDelete().catch(e => onError(err(e)))}>Delete it and its index</button>
              <button className="btn-ghost btn-small" onClick={() => setConfirm(false)}>Keep it</button>
              <span style={hint}>Your source files aren't touched.</span>
            </>
          ) : <button className="btn-ghost btn-small" style={{ color: 'var(--err)' }} onClick={() => setConfirm(true)}>Delete knowledge base</button>}
        </div>
      </Card>
    </div>
  )
}
