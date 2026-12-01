import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import type { TaskSummary } from '../../lib/api'
import { statusStyle } from '../../lib/statusColors'
import { priorityColor } from '../../lib/priorityColors'
import { computeAgentState, AGENT_STATE_TOKENS } from '../../lib/agentState'
import { useTaskList } from '../../lib/useTaskList'
import { createdByLabel, shortTaskId, timeAgo } from '../../lib/format'
import { Card, Spinner } from '../../components/primitives'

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
    .filter(t => matches(t, query))
    .sort((a, b) => Number(b.waiting_on_you) - Number(a.waiting_on_you) || b.updated_at - a.updated_at)

  const scopes: [Scope, string][] = [
    ['active', `Active ${counts.active}`], ['all', `All ${counts.all}`],
    ['mine', 'By you'], ['agents', 'By the lead and agents'],
  ]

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
        <div role="radiogroup" aria-label="Which tasks" style={{ display: 'inline-flex', gap: 2, padding: 3, borderRadius: 'var(--r-sm)', background: 'var(--card2)', flexWrap: 'wrap' }}>
          {scopes.map(([k, label]) => (
            <button key={k} role="radio" aria-checked={scope === k} onClick={() => setScope(k)}
              style={{
                minHeight: 34, padding: '0 12px', borderRadius: 'var(--r-xs)', fontSize: 12.5, fontWeight: 600,
                background: scope === k ? 'var(--card)' : 'transparent',
                color: scope === k ? 'var(--ink)' : 'var(--ink2)',
                boxShadow: scope === k ? 'var(--shadow)' : undefined,
              }}>
              {label}
            </button>
          ))}
        </div>
        <select aria-label="Priority" value={priority} onChange={e => setPriority(e.target.value)}
          style={{ minHeight: 40, padding: '0 10px', fontSize: 13, background: 'var(--card)', color: 'var(--ink)', border: 'var(--bw) solid var(--line2)', borderRadius: 'var(--r-sm)' }}>
          <option value="">Any priority</option>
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
              <div>Task</div><div>Status</div><div>Priority</div><div>Agent</div><div>Updated</div>
            </div>
            {shown.map(t => <Row key={t.id} t={t} onOpen={() => navigate(`/tasks/${t.id}`)} />)}
          </>
        )}
      </Card>
    </div>
  )
}

function Row({ t, onOpen }: { t: TaskSummary; onOpen: () => void }) {
  const s = statusStyle(t.status)
  const agentState = computeAgentState(!!t.agent_name, t.agent_running, t.agent_error)
  const st = agentState ? AGENT_STATE_TOKENS[agentState] : null
  return (
    <a
      href={`/tasks/${t.id}`}
      onClick={e => { e.preventDefault(); onOpen() }}
      className="task-row ak-list-row"
      style={{ background: t.waiting_on_you ? 'var(--warn-soft)' : undefined }}
    >
      <div style={{ minWidth: 0 }}>
        <div className="task-title" title={t.title}>{t.title}</div>
        <div className="task-meta">
          <span>#{shortTaskId(t.id)}</span>
          {t.project && <span>{t.project}</span>}
          {t.tags.slice(0, 3).map(tag => <span key={tag}>#{tag}</span>)}
          <span>by {createdByLabel(t.created_by)}</span>
          {t.criteria_count > 0 && <span>{t.criteria_met_count}/{t.criteria_count} criteria</span>}
          {t.blocked_by_deps && <span title="Waiting on an unfinished dependency">waits on another task</span>}
        </div>
      </div>
      <div className="task-cell">
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5, color: t.waiting_on_you ? 'var(--warn-ink)' : s.color, fontWeight: 600, fontSize: 12 }}>
          <span aria-hidden="true">{t.waiting_on_you ? '▲' : s.glyph}</span>
          {t.waiting_on_you ? 'Waiting on you' : s.label}
        </span>
      </div>
      <div className="task-cell">
        <span style={{ fontSize: 12, fontWeight: 600, color: priorityColor(t.priority), textTransform: 'capitalize' }}>{t.priority}</span>
      </div>
      <div className="task-cell" style={{ minWidth: 0 }}>
        {st ? (
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 12, minWidth: 0 }}>
            <span className={agentState === 'running' ? 'ak-pulse' : undefined}
              style={{ width: 7, height: 7, borderRadius: '50%', background: st.color, color: st.color, flexShrink: 0, position: 'relative' }} />
            <span style={{ fontFamily: 'var(--font-mono)', color: 'var(--ink2)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={t.agent_name}>{t.agent_name}</span>
          </span>
        ) : <span style={{ fontSize: 12, color: 'var(--mut)' }}>—</span>}
      </div>
      <div className="task-cell" style={{ fontSize: 12, color: 'var(--mut)', fontFamily: 'var(--font-mono)' }}>{timeAgo(t.updated_at)}</div>
    </a>
  )
}

export default List
