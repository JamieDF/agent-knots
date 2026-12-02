import type { ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import { Badge } from '../../components/primitives'
import type { TaskDetail, WorkflowInfo } from '../../lib/api'
import { priorityBadge, statusBadge } from '../../lib/statusColors'
import { shortTaskId } from '../../lib/format'

const LIFECYCLE = ['draft', 'open', 'in_progress', 'review', 'done']

/** The top of a task's page, shared by the task page and edit mode as
 * in the design lab: breadcrumb with the actions, the title (an input
 * while editing), the badge row and the lifecycle chips. */
function TaskHeader({ task, workflow, actions, title }: {
  task: TaskDetail; workflow?: WorkflowInfo; actions?: ReactNode; title?: ReactNode
}) {
  const navigate = useNavigate()
  const go = (to: string) => (e: React.MouseEvent) => { e.preventDefault(); navigate(to) }
  const stageIndex = LIFECYCLE.indexOf(task.status === 'blocked' ? 'in_progress' : task.status === 'planned' ? 'open' : task.status)
  const [status, tone] = statusBadge(task.status)
  const [prio, prioTone] = priorityBadge(task.priority)
  return (
    <div className="task-head">
      <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', marginBottom: 6 }}>
        <button onClick={() => navigate('/tasks')} className="btn-ghost" aria-label="Back to tasks">← Tasks</button>
        <span style={{ fontFamily: 'var(--font-mono)', fontSize: 12.5, color: 'var(--mut)' }}>#{shortTaskId(task.id)}</span>
        {task.parent && (
          <span style={{ fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--mut)', minWidth: 0 }}>
            · part of{' '}
            <a href={`/tasks/${task.parent.id}`} onClick={go(`/tasks/${task.parent.id}`)} title={task.parent.title || task.parent.id}
              style={{ color: 'var(--acc)' }}>#{shortTaskId(task.parent.id)}</a>
          </span>
        )}
        <span style={{ flex: 1 }} />
        {actions && <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>{actions}</div>}
      </div>
      {title ?? <h1 className="page-title" style={{ overflowWrap: 'anywhere', marginBottom: 8 }}>{task.title}</h1>}
      <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', margin: '8px 0 12px' }}>
        <Badge tone={tone}>{status}</Badge>
        <Badge tone={prioTone}>{prio}</Badge>
        {task.tags.map(tag => <Badge key={tag} tone="mut">#{tag}</Badge>)}
        {workflow && <Badge tone="mut">⇄ {workflow.name}</Badge>}
        {task.project && <span style={{ fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--mut)' }}>{task.project}</span>}
      </div>
      {/* Where the task is in its lifecycle: done stages ticked, the
          current one filled, the rest quiet. */}
      <div className="ak-hscroll" style={{ display: 'flex', gap: 6, alignItems: 'center', marginBottom: 18, paddingBottom: 2 }}>
        {LIFECYCLE.map((stage, i) => {
          const past = i < stageIndex, current = i === stageIndex
          const label = stage === 'in_progress' ? 'In progress' : stage[0].toUpperCase() + stage.slice(1)
          const waiting = current && task.status === 'blocked'
          return (
            <span key={stage} style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flex: 'none' }}>
              <span style={{
                display: 'inline-flex', alignItems: 'center', gap: 4, minHeight: 30, padding: '0 10px', borderRadius: 'var(--r-sm)', fontSize: 13, whiteSpace: 'nowrap',
                fontWeight: current ? 600 : 500,
                background: current ? (waiting ? 'var(--warn-soft)' : 'var(--acc)') : past ? 'var(--ok-soft)' : 'var(--card2)',
                color: current ? (waiting ? 'var(--warn-ink)' : 'var(--acc-ink)') : past ? 'var(--ok)' : 'var(--mut)',
              }}>
                {past ? '✓ ' : current ? (waiting ? '▲ ' : '● ') : ''}{label}
              </span>
              {i < LIFECYCLE.length - 1 && <span style={{ color: 'var(--mut)' }} aria-hidden="true">→</span>}
            </span>
          )
        })}
        {(task.status === 'blocked' || task.status === 'planned' || task.status === 'abandoned') && (
          <span style={{ color: 'var(--mut)', marginLeft: 6, fontSize: 12.5, flex: 'none' }}>({task.status})</span>
        )}
      </div>
    </div>
  )
}

export default TaskHeader
