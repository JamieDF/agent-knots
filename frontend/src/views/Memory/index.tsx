import { useCallback, useEffect, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import DeskLayout from '../../components/DeskLayout'
import { fetchMemoryStats, type MemoryStats } from '../../lib/api'
import { AllTab } from './AllTab'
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

  const tabs = [{ id: 'all', label: 'All', count: stats?.total }]

  return (
    <DeskLayout scale="wide">
      <div className="page-head">
        <div style={{ flex: 1, minWidth: 0 }}>
          <h1 className="page-title">Memory</h1>
          <div className="page-sub">What agents remember, where it came from, and whether it helps.</div>
        </div>
        <Link to="/settings/memory" className="btn-secondary btn-small" style={{ textDecoration: 'none' }}>Settings</Link>
      </div>
      <MemoryTabs tabs={tabs} value={tab} onChange={t => setParams(t === 'all' ? {} : { tab: t })} />
      {tab === 'all' && <AllTab names={names} workspaces={list} onChanged={loadStats} />}
    </DeskLayout>
  )
}

export default MemoryPage
