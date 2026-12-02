import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { fetchWorkflows, type TaskSummary, type WorkflowInfo } from '../../lib/api'
import { priorityBadge, statusBadge } from '../../lib/statusColors'
import { computeAgentState, AGENT_STATE_TOKENS } from '../../lib/agentState'
import { useTaskList } from '../../lib/useTaskList'
import { createdByLabel, shortTaskId, timeAgo } from '../../lib/format'
import { Badge, Card, Seg, Spinner } from '../../components/primitives'

type Scope = 'active' | 'all' | 'mine' | 'agents'

const FINISHED = new Set(['done', 'abandoned'])
const PRIORITIES = ['urgent', 'high', 'medium', 'low']

function matches(t: TaskSummary, q: string): boolean {
  if (!q) return true
  const hay = [t.title, t.id, t.agent_name, createdByLabel(t.created_by), ...t.tags].join(' ').toLowerCase()
  return q.toLowerCase().split(/\s+/).every(word => hay.includes(word.replace(/^#/, '')))
}

/** Tasks · list: the default way to find a task. Search, who-made-it
 * and priority filters, one row per task. */
function List({ reloadSignal }: { reloadSignal?: number } = {}) {
  const navigate = useNavigate()
  const { tasks, loading } = useTaskList(reloadSignal)
  const [query, setQuery] = useState('')
  const [scope, setScope] = useState<Scope>('active')
  const [priority, setPriority] = useState('')
  const [workflow, setWorkflow] = useState('')
  const [workflows, setWorkflows] = useState<WorkflowInfo[]>([])
  useEffect(() => {
    fetchWorkflows().then(d => setWorkflows(d.workflows)).catch(() => {})
  }, [])
  // Which workflow a task follows: its workspace's, else the default.
  const workflowOf = useMemo(() => {
    const def = workflows.find(w => w.is_default)
    return (t: TaskSummary) => workflows.find(w => t.project && w.used_by.includes(t.project)) ?? def
  }, [workflows])

  const counts = useMemo(() => ({
    active: tasks.filter(t => !FINISHED.has(t.status)).length,
    all: tasks.length,
    mine: tasks.filter(t => createdByLabel(t.created_by) === 'you').length,
    agents: tasks.filter(t => createdByLabel(t.created_by) !== 'you').length,
  }), [tasks])

  const shown = tasks
    .filter(t => scope === 'all' ? true
      : scope === 'active' ? !FINISHED.has(t.status)
      : scope === 'mine' ? createdByLabel(t.created_by) === 'you'
      : createdByLabel(t.created_by) !== 'you')
    .filter(t => !priority || t.priority === priority)
    .filter(t => !workflow || workflowOf(t)?.id === workflow)
    .filter(t => matches(t, query))
    .sort((a, b) => Number(b.waiting_on_you) - Number(a.waiting_on_you) || b.updated_at - a.updated_at)

  const scopes: { value: Scope; label: string }[] = [
    { value: 'active', label: `Active ${counts.active}` }, { value: 'all', label: `All ${counts.all}` },
    { value: 'mine', label: 'Mine' }, { value: 'agents', label: 'By the lead' },
  ]
  const linkSelect = { minHeight: 44, padding: '0 8px', fontSize: 13, fontWeight: 600, color: 'var(--acc)', background: 'transparent', border: 'none', cursor: 'pointer', appearance: 'none', WebkitAppearance: 'none' } as const

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        <input
          type="search" value={query} onChange={e => setQuery(e.target.value)}
          placeholder="Search tasks, tags, agents…" aria-label="Search tasks"
          style={{
            flex: '1 1 220px', maxWidth: 360, minHeight: 40, padding: '0 12px', fontSize: 13.5,
            background: 'var(--card)', color: 'var(--ink)', border: 'var(--bw) solid var(--line2)', borderRadius: 'var(--r-sm)',
          }}
        />
        <Seg label="Which tasks" value={scope} onChange={setScope} options={scopes} />
        <select aria-label="Workflow" value={workflow} onChange={e => setWorkflow(e.target.value)} style={linkSelect}>
          <option value="">Workflow ▾</option>
          {workflows.map(w => <option key={w.id} value={w.id}>{w.name}</option>)}
        </select>
        <select aria-label="Priority" value={priority} onChange={e => setPriority(e.target.value)} style={linkSelect}>
          <option value="">Priority ▾</option>
          {PRIORITIES.map(p => <option key={p} value={p}>{p[0].toUpperCase() + p.slice(1)}</option>)}
        </select>
      </div>

      <Card style={{ padding: 0, overflow: 'hidden' }}>
        {loading ? (
          <div style={{ display: 'flex', justifyContent: 'center', padding: 40 }}><Spinner /></div>
        ) : shown.length === 0 ? (
          <div style={{ padding: 40, textAlign: 'center', color: 'var(--mut)', fontSize: 13 }}>
            {tasks.length === 0 ? 'No tasks yet. Ask the lead for something, or create one.' : 'No tasks match.'}
          </div>
        ) : (
          <>
            <div className="task-row task-row-head" aria-hidden="true">
              <div>ID</div><div>Task</div><div>Status</div><div>Priority</div><div>Workflow</div><div>Agent</div><div>Updated</div>
            </div>
            {shown.map(t => <Row key={t.id} t={t} workflow={workflowOf(t)?.name ?? ''} onOpen={() => navigate(`/tasks/${t.id}`)} />)}
          </>
        )}
      </Card>
    </div>
  )
}

function Row({ t, workflow, onOpen }: { t: TaskSummary; workflow: string; onOpen: () => void }) {
  const [status, tone] = statusBadge(t.status, t.waiting_on_you)
  const [prio, prioTone] = priorityBadge(t.priority)
  const agentState = computeAgentState(!!t.agent_name, t.agent_running, t.agent_error)
  const st = agentState ? AGENT_STATE_TOKENS[agentState] : null
  return (
    <a href={`/tasks/${t.id}`} onClick={e => { e.preventDefault(); onOpen() }} className="task-row ak-list-row"
      style={{ background: t.waiting_on_you ? 'var(--acc-soft)' : undefined }}>
      <div className="task-id">#{shortTaskId(t.id)}</div>
      <div style={{ minWidth: 0 }}>
        <div className="task-title" title={t.title}>{t.title}</div>
        <div className="task-meta">
          {t.tags.slice(0, 3).map(tag => <span key={tag}>#{tag}</span>)}
          <span>by {createdByLabel(t.created_by)}</span>
          {t.criteria_count > 0 && <span>{t.criteria_met_count}/{t.criteria_count} criteria</span>}
          {t.parent && <span>part of #{shortTaskId(t.parent)}</span>}
          {t.blocked_by_deps && <span title="Waiting on an unfinished dependency">waits on another task</span>}
        </div>
      </div>
      <div className="task-cell"><Badge tone={tone}>{status}</Badge></div>
      <div className="task-cell"><Badge tone={prioTone}>{prio}</Badge></div>
      <div className="task-cell task-workflow" title={workflow}>{workflow}</div>
      <div className="task-cell" style={{ minWidth: 0 }}>
        {st ? (
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 12.5, minWidth: 0 }}>
            <span className={agentState === 'running' ? 'ak-pulse' : undefined}
              style={{ width: 7, height: 7, borderRadius: '50%', background: st.color, color: st.color, flexShrink: 0, position: 'relative' }} />
            <span style={{ fontFamily: 'var(--font-mono)', color: 'var(--ink)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={t.agent_name}>{t.agent_name}</span>
          </span>
        ) : <span style={{ fontSize: 12, color: 'var(--mut)' }}>—</span>}
      </div>
      <div className="task-cell" style={{ fontSize: 12, color: 'var(--mut)', fontFamily: 'var(--font-mono)' }}>{timeAgo(t.updated_at)}</div>
    </a>
  )
}

export default List
