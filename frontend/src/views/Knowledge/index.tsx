import { useCallback, useEffect, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import DeskLayout from '../../components/DeskLayout'
import { Badge, Card } from '../../components/primitives'
import { fetchKnowledgeBases, type KnowledgeBase } from '../../lib/api'
import { timeAgo } from '../../lib/format'
import { MemoryTabs } from '../Memory/shared'
import { ChunkView, DocView } from './DocView'
import { KbDetail } from './KbDetail'
import { NewKb } from './NewKb'
import { UnapprovedTab } from './Unapproved'
import { StatusBadge, attachmentText, hint, useTargets } from './shared'

/** Knowledge: documents you bring in for agents, and where each set
 * applies. /knowledge/new, /knowledge/:kb, /knowledge/:kb/doc/:d and
 * /knowledge/:kb/chunk/:n open the other views. */
function KnowledgePage() {
  const { kb, d, n } = useParams<{ kb?: string; d?: string; n?: string }>()
  if (kb === 'new') return <NewKb />
  if (kb && d) return <DocView key={`${kb}/${d}`} id={`${kb}/${d}`} />
  if (kb && n) return <ChunkView key={`${kb}#${n}`} id={`${kb}#${n}`} />
  if (kb) return <KbDetail key={kb} id={kb} />
  return <KnowledgeHome />
}

function KnowledgeHome() {
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') ?? 'all'
  const targets = useTargets()
  const [data, setData] = useState<{ knowledge_bases: KnowledgeBase[]; unapproved: number } | null>(null)
  const [error, setError] = useState('')
  const load = useCallback(() => {
    fetchKnowledgeBases().then(d => { setData(d); setError('') }).catch(e => setError(e instanceof Error ? e.message : 'Could not load'))
  }, [])
  useEffect(load, [load])
  // Poll while anything is indexing, so counts and badges move.
  const busy = data?.knowledge_bases.some(k => k.status.state !== 'idle')
  useEffect(() => {
    if (!busy) return
    const t = setInterval(load, 2000)
    return () => clearInterval(t)
  }, [busy, load])

  const tabs = [
    { id: 'all', label: 'Knowledge bases', count: data?.knowledge_bases.length },
    { id: 'unapproved', label: 'Unapproved', count: data?.unapproved },
  ]
  return (
    <DeskLayout scale="wide">
      <div className="page-head">
        <div style={{ flex: 1, minWidth: 0 }}>
          <h1 className="page-title">Knowledge</h1>
          <div className="page-sub">Documents you bring in for agents: notes, runbooks, docs sites. Attach each one where it helps.</div>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <Link to="/settings/knowledge" className="btn-secondary btn-small" style={{ textDecoration: 'none' }}>Settings</Link>
          <Link to="/knowledge/new" className="btn-primary btn-small" style={{ textDecoration: 'none' }}>New knowledge base</Link>
        </div>
      </div>
      <MemoryTabs tabs={tabs} value={tab} onChange={t => setParams(t === 'all' ? {} : { tab: t })} />
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, marginBottom: 10 }}>{error}</div>}
      {tab === 'unapproved' && <UnapprovedTab onChanged={load} />}
      {tab === 'all' && !data && !error && <Card>Loading…</Card>}
      {tab === 'all' && data && data.knowledge_bases.length === 0 && (
        <Card>
          <div style={{ fontWeight: 600, color: 'var(--ink)', marginBottom: 4 }}>No knowledge bases yet</div>
          <div style={{ ...hint, marginBottom: 12 }}>
            Point one at a folder of notes, a docs folder in a repo, a docs site or some PDFs. Agents get “Related docs” hints from it and can search it.
          </div>
          <Link to="/knowledge/new" className="btn-primary btn-small" style={{ textDecoration: 'none' }}>New knowledge base</Link>
        </Card>
      )}
      {tab === 'all' && data && data.knowledge_bases.length > 0 && (
        <div className="kb-grid">
          {data.knowledge_bases.map(kb => (
            <Link key={kb.id} to={`/knowledge/${encodeURIComponent(kb.id)}`} className="kb-card" style={{ textDecoration: 'none', color: 'inherit' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 }}>
                <span style={{ fontWeight: 700, color: 'var(--ink)', fontSize: 15, flex: 1, minWidth: 0, overflowWrap: 'anywhere' }}>{kb.name}</span>
                <StatusBadge kb={kb} />
              </div>
              {kb.description && <div style={{ ...hint, marginBottom: 8 }}>{kb.description}</div>}
              <div style={{ ...hint, display: 'flex', flexWrap: 'wrap', gap: '2px 12px' }}>
                <span>{kb.counts.documents.toLocaleString()} documents</span>
                <span>{kb.counts.chunks.toLocaleString()} chunks</span>
                <span>{kb.sources.length} source{kb.sources.length === 1 ? '' : 's'}</span>
                {kb.indexed_at && <span>indexed {timeAgo(kb.indexed_at)}</span>}
              </div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 10 }}>
                {kb.attachments.length === 0
                  ? <Badge tone="warn">not attached: no agent sees it</Badge>
                  : kb.attachments.map((a, i) => <Badge key={i} tone="mut">{attachmentText(a, targets)}</Badge>)}
                {kb.counts.held > 0 && <Badge tone="warn">{kb.counts.held} note{kb.counts.held === 1 ? '' : 's'} to review</Badge>}
              </div>
              <div style={{ ...hint, marginTop: 8 }}>
                Last 30 days: hinted {kb.uses_30d.hinted ?? 0} · searched {kb.uses_30d.searched ?? 0} · opened {kb.uses_30d.opened ?? 0}
              </div>
            </Link>
          ))}
        </div>
      )}
    </DeskLayout>
  )
}

export default KnowledgePage
