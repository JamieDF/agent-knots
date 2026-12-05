import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import DeskLayout from '../../components/DeskLayout'
import { Badge, Card } from '../../components/primitives'
import Markdown from '../../components/Markdown'
import { deleteKbDocument, fetchKbChunk, fetchKbDocument, type KbChunk, type KbDocument } from '../../lib/api'
import { timeAgo } from '../../lib/format'
import { authorText, hint, mono, rowStyle } from './shared'

type Doc = Omit<KbDocument, 'chunks'> & { where: string; chunks: KbChunk[]; notes: KbDocument[]; text: string }
const kbOf = (id: string) => id.split(/[/#]/)[0]
const chunkLink = (c: KbChunk) => `/knowledge/${encodeURIComponent(c.kb_id)}/chunk/${c.id.split('#')[1]}`
const docLink = (id: string) => `/knowledge/${encodeURIComponent(kbOf(id))}/doc/${encodeURIComponent(id.split('/').slice(1).join('/'))}`

function Crumbs({ kb, doc }: { kb: string; doc?: KbDocument | null }) {
  return (
    <div style={hint}>
      <Link to="/knowledge">Knowledge</Link> › <Link to={`/knowledge/${encodeURIComponent(kb)}`}>{kb}</Link> ›
      {doc && <> <Link to={docLink(doc.id)}>{doc.title || doc.path}</Link> ›</>}
    </div>
  )
}

/** One document: where it came from, its summary, and its chunks as
 * agents see them. */
export function DocView({ id }: { id: string }) {
  const navigate = useNavigate()
  const [doc, setDoc] = useState<Doc | null>(null)
  const [error, setError] = useState('')
  useEffect(() => { fetchKbDocument(id).then(setDoc).catch(e => setError(e instanceof Error ? e.message : 'Could not load')) }, [id])
  if (!doc) return <DeskLayout scale="wide"><Card>{error ? <span role="alert" style={{ color: 'var(--err)' }}>{error}</span> : 'Loading…'}</Card></DeskLayout>
  const removable = doc.source_kind === 'upload' || doc.source_kind === 'agent'
  return (
    <DeskLayout scale="wide">
      <div className="page-head">
        <div style={{ flex: 1, minWidth: 0 }}>
          <Crumbs kb={doc.kb_id} />
          <h1 className="page-title" style={{ overflowWrap: 'anywhere' }}>{doc.title || doc.path}</h1>
          <div className="page-sub" style={{ overflowWrap: 'anywhere' }}>{doc.where}</div>
        </div>
        {removable && (
          <button className="btn-ghost btn-small" style={{ color: 'var(--err)' }} onClick={async () => {
            try { await deleteKbDocument(doc.id); navigate(`/knowledge/${encodeURIComponent(doc.kb_id)}`) } catch (e) { setError(e instanceof Error ? e.message : 'Could not delete') }
          }}>Delete</button>
        )}
      </div>
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, marginBottom: 10 }}>{error}</div>}
      <Card style={{ marginBottom: 14 }}>
        <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--mut)', marginBottom: 4 }}>Summary (shown in tool previews)</div>
        <div style={{ fontSize: 14, color: 'var(--ink)' }}>{doc.summary || <span style={hint}>Not summarised yet.</span>}</div>
        <div style={{ ...hint, display: 'flex', flexWrap: 'wrap', gap: '2px 12px', marginTop: 10 }}>
          <span>{doc.chunks.length} chunks</span>
          <span>indexed {timeAgo(doc.indexed_at)}</span>
          <span>hinted {doc.hinted} · opened {doc.opened}</span>
          {doc.source_kind === 'agent' && <span>note by {authorText(doc.author)}</span>}
          {doc.state === 'held' && <Badge tone="warn">waiting for approval</Badge>}
          {doc.state === 'rejected' && <Badge>rejected{doc.reason ? `: ${doc.reason}` : ''}</Badge>}
        </div>
        {doc.about && <div style={{ ...hint, marginTop: 8 }}>About <Link to={docLink(doc.about)}>{doc.about}</Link></div>}
      </Card>
      {doc.notes.length > 0 && (
        <Card style={{ marginBottom: 14 }}>
          <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--mut)', marginBottom: 6 }}>Agent notes on this document</div>
          {doc.notes.map(n => (
            <div key={n.id} style={{ fontSize: 13.5, padding: '4px 0' }}>
              <Link to={docLink(n.id)}>{n.title}</Link> <span style={hint}>by {authorText(n.author)}</span>{' '}
              {n.state === 'held' && <Badge tone="warn">waiting</Badge>}
            </div>
          ))}
        </Card>
      )}
      {doc.text && doc.source_kind === 'agent' && (
        <Card style={{ marginBottom: 14 }}><Markdown>{doc.text}</Markdown></Card>
      )}
      <Card style={{ padding: 0 }}>
        {doc.chunks.map((c, i) => (
          <Link key={c.id} to={chunkLink(c)} style={{ ...rowStyle, borderTop: i ? rowStyle.borderTop : 'none', display: 'block', color: 'inherit', textDecoration: 'none' }}>
            <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink)' }}>
              <span style={{ ...mono, marginRight: 6 }}>kb:{c.id}</span>{c.heading}
            </div>
            <div style={{ fontSize: 13, color: 'var(--ink2)', marginTop: 4, whiteSpace: 'pre-wrap', display: '-webkit-box', WebkitLineClamp: 4, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>{c.text}</div>
            <div style={{ ...hint, marginTop: 4 }}>~{c.tokens} tokens{c.has_embedding ? '' : ' · not embedded yet'}</div>
          </Link>
        ))}
      </Card>
    </DeskLayout>
  )
}

/** One chunk, exactly as read_kb shows it to an agent. */
export function ChunkView({ id }: { id: string }) {
  const [data, setData] = useState<{ chunk: KbChunk; document: KbDocument | null; where: string; as_agent_sees: string } | null>(null)
  const [around, setAround] = useState(1)
  const [error, setError] = useState('')
  useEffect(() => { fetchKbChunk(id, around).then(setData).catch(e => setError(e instanceof Error ? e.message : 'Could not load')) }, [id, around])
  if (!data) return <DeskLayout scale="wide"><Card>{error ? <span role="alert" style={{ color: 'var(--err)' }}>{error}</span> : 'Loading…'}</Card></DeskLayout>
  return (
    <DeskLayout scale="wide">
      <div className="page-head">
        <div style={{ flex: 1, minWidth: 0 }}>
          <Crumbs kb={kbOf(id)} doc={data.document} />
          <h1 className="page-title" style={{ overflowWrap: 'anywhere' }}>{data.chunk.heading || data.document?.title}</h1>
          <div className="page-sub"><span style={mono}>kb:{data.chunk.id}</span> · {data.where}</div>
        </div>
        <label style={{ ...hint, display: 'flex', gap: 6, alignItems: 'center' }}>Chunks around it
          <select aria-label="Chunks around it" value={around} onChange={e => setAround(Number(e.target.value))}
            style={{ minHeight: 40, borderRadius: 'var(--r-sm)', border: 'var(--bw) solid var(--line2)', background: 'var(--card)', color: 'var(--ink)' }}>
            {[0, 1, 2, 3].map(n => <option key={n} value={n}>{n}</option>)}
          </select>
        </label>
      </div>
      <Card>
        <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--mut)', marginBottom: 8 }}>What read_kb returns</div>
        <pre style={{ whiteSpace: 'pre-wrap', fontFamily: 'var(--font-mono)', fontSize: 12.5, color: 'var(--ink)', margin: 0 }}>{data.as_agent_sees}</pre>
      </Card>
    </DeskLayout>
  )
}
