import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import DeskLayout from '../../components/DeskLayout'
import { MEMORY_EXPORT_URL, fetchMemoryStats, importMemories, type MemoryStats } from '../../lib/api'
import { AllTab } from './AllTab'
import { GraphTab } from './GraphTab'
import { MapTab } from './MapTab'
import { ActivityTab, ConflictsTab, UnapprovedTab } from './ReviewTabs'
import { UnreadBanner } from './UnreadBanner'
import { MemoryDetail } from './MemoryDetail'
import { MemoryTabs, useWorkspaceNames } from './shared'

/** Memory: what agents remember, where it came from, and whether it
 * helps. /memory/:id opens one memory. */
function MemoryPage() {
  const { id } = useParams<{ id?: string }>()
  if (id) return <MemoryDetail key={id} id={id} />
  return <MemoryHome />
}

function MemoryHome() {
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') ?? 'all'
  const { names, list } = useWorkspaceNames()
  const [stats, setStats] = useState<MemoryStats | null>(null)
  const loadStats = useCallback(() => { fetchMemoryStats().then(setStats).catch(() => {}) }, [])
  useEffect(loadStats, [loadStats])

  const [reload, setReload] = useState(0)
  const changed = useCallback(() => { loadStats(); setReload(r => r + 1) }, [loadStats])
  const tabs = [
    { id: 'all', label: 'All', count: stats?.total },
    { id: 'unapproved', label: 'Unapproved', count: stats?.unapproved },
    { id: 'conflicts', label: 'Conflicts', count: stats?.open_conflicts },
    { id: 'activity', label: 'Activity' },
    { id: 'map', label: 'Map' },
    { id: 'graph', label: 'Graph' },
  ]
  const [note, setNote] = useState('')
  const fileRef = useRef<HTMLInputElement>(null)
  const onImport = async (f: File | undefined) => {
    if (!f) return
    setNote('Importing…')
    try {
      const r = await importMemories(JSON.parse(await f.text()))
      setNote(`Imported ${r.added} memor${r.added === 1 ? 'y' : 'ies'}${r.skipped ? `; ${r.skipped} already here or unreadable` : ''}.`)
      changed()
    } catch (e) { setNote(e instanceof Error ? e.message : 'That file isn’t a memory export.') }
    if (fileRef.current) fileRef.current.value = ''
  }

  return (
    <DeskLayout scale="wide">
      <div className="page-head">
        <div style={{ flex: 1, minWidth: 0 }}>
          <h1 className="page-title">Memory</h1>
          <div className="page-sub">What agents remember, where it came from, and whether it helps.</div>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <a href={MEMORY_EXPORT_URL} download className="btn-secondary btn-small" style={{ textDecoration: 'none' }}>Export</a>
          <button className="btn-secondary btn-small" onClick={() => fileRef.current?.click()}>Import</button>
          <input ref={fileRef} type="file" accept="application/json,.json" aria-label="Import memories" hidden onChange={e => onImport(e.target.files?.[0])} />
          <Link to="/settings/memory" className="btn-secondary btn-small" style={{ textDecoration: 'none' }}>Settings</Link>
        </div>
      </div>
      <MemoryTabs tabs={tabs} value={tab} onChange={t => setParams(t === 'all' ? {} : { tab: t })} />
      {note && <div role="status" style={{ fontSize: 13, color: 'var(--mut)', marginBottom: 10 }}>{note}</div>}
      <UnreadBanner onDone={changed} />
      {tab === 'all' && <AllTab key={reload} names={names} workspaces={list} onChanged={loadStats} />}
      {tab === 'unapproved' && <UnapprovedTab key={reload} names={names} onChanged={loadStats} />}
      {tab === 'conflicts' && <ConflictsTab key={reload} onChanged={loadStats} />}
      {tab === 'activity' && <ActivityTab key={reload} onChanged={changed} />}
      {tab === 'map' && <MapTab key={reload} />}
      {tab === 'graph' && <GraphTab entity={params.get('entity') ?? ''} onEntity={id => setParams(id ? { tab: 'graph', entity: id } : { tab: 'graph' })} />}
    </DeskLayout>
  )
}

export default MemoryPage
