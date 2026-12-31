import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ApiError, updateTask, createSession, type GateEvaluation, type TaskSummary } from '../../lib/api'
import { enabledStages, stageForStatus } from '../../lib/stages'
import { priorityBadge } from '../../lib/statusColors'
import { createdByLabel, shortTaskId } from '../../lib/format'
import { computeAgentState, AGENT_STATE_TOKENS } from '../../lib/agentState'
import { useTaskList } from '../../lib/useTaskList'
import GateFailureDialog from '../../components/GateFailureDialog'
import TaskDialog from '../../components/TaskDialog'
import { Badge, Progress, Spinner } from '../../components/primitives'

/** Board tab of the Tasks screen — stage-driven columns backed by the
 * real Workflows stage config. */
function Board({ reloadSignal }: { reloadSignal?: number } = {}) {
  const [dialogStatus, setDialogStatus] = useState<string | null>(null)
  const [draggingId, setDraggingId] = useState<string | null>(null)
  const [dragOverStage, setDragOverStage] = useState<string | null>(null)
  const [moveError, setMoveError] = useState<string | null>(null)
  const [gateBlock, setGateBlock] = useState<{ taskId: string; taskTitle: string; targetStatus: string; evaluation: GateEvaluation } | null>(null)
  const [forcingGate, setForcingGate] = useState(false)
  const [moreColumns, setMoreColumns] = useState(false)
  const scrollRef = useRef<HTMLDivElement>(null)
  const navigate = useNavigate()
  const { tasks, setTasks, load, loading, workspace, allStages } = useTaskList(reloadSignal)

  const handleMove = async (taskId: string, newStatus: string, forceGates = false) => {
    try {
      await updateTask(taskId, { status: newStatus, ...(forceGates ? { force_gates: true } : {}) })
      setTasks(prev => prev.map(t => t.id === taskId ? { ...t, status: newStatus } : t))
      setMoveError(null)
      setGateBlock(null)
    } catch (e) {
      if (e instanceof ApiError && e.gateFailure) {
        const t = tasks.find(x => x.id === taskId)
        setGateBlock({ taskId, taskTitle: t?.title ?? taskId, targetStatus: newStatus, evaluation: e.gateFailure })
        setMoveError(null)
      } else {
        setMoveError(e instanceof Error ? e.message : 'Failed to move task')
      }
    }
  }

  const confirmForceMove = async () => {
    if (!gateBlock) return
    setForcingGate(true)
    try {
      await handleMove(gateBlock.taskId, gateBlock.targetStatus, true)
    } finally {
      setForcingGate(false)
    }
  }

  const handleStart = async (task: TaskSummary, headless: boolean) => {
    const session = await createSession({ prompt: '', mode: 'agent', task_id: task.id, project_id: workspace || undefined })
    if (headless) load()
    else navigate(`/agent/${session.id}`)
  }

  const stages = enabledStages(allStages)
  const checkOverflow = useCallback(() => {
    const el = scrollRef.current
    if (el) setMoreColumns(el.scrollWidth - el.clientWidth - el.scrollLeft > 8)
  }, [])
  useEffect(() => {
    checkOverflow()
    window.addEventListener('resize', checkOverflow)
    return () => window.removeEventListener('resize', checkOverflow)
  }, [checkOverflow, loading, tasks.length, stages.length])
  const tasksForStage = (stageKey: string) =>
    tasks.filter(t => stageForStatus(allStages, t.status)?.key === stageKey)
  // A workflow can turn a stage off, or a workspace can switch workflow:
  // tasks keep their status either way, so ones whose stage isn't shown
  // get a column of their own rather than vanishing. (Abandoned tasks
  // are hidden on purpose when that stage is off.)
  const strays = tasks.filter(t => {
    if (t.status === 'abandoned') return false
    const st = stageForStatus(allStages, t.status)
    return !st || !st.enabled
  })

  if (loading) {
    return (
      <div style={{ display: 'flex', justifyContent: 'center', paddingTop: 60, flex: 1 }}>
        <Spinner />
      </div>
    )
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      {moreColumns && (
        <div role="status" style={{ flexShrink: 0, padding: '0 4px 6px', fontSize: 12, color: 'var(--mut)', textAlign: 'right' }}>
          Scroll for more columns
        </div>
      )}
	    <div ref={scrollRef} onScroll={checkOverflow} className="ak-board-scroll" style={{ display: 'flex', gap: 12, overflowX: 'auto', paddingBottom: 12, flex: 1, minHeight: 0 }}>
	      {stages.map(stage => {
	        const items = tasksForStage(stage.key)
	        return (
	          <div
	            key={stage.key}
	            onDragOver={e => { e.preventDefault(); setDragOverStage(stage.key) }}
	            onDragLeave={e => {
	              const el = e.currentTarget as HTMLElement
	              if (!el.contains(e.relatedTarget as Node)) {
	                setDragOverStage(prev => prev === stage.key ? null : prev)
	              }
	            }}
	            onDrop={e => {
	              e.preventDefault()
	              const taskId = e.dataTransfer.getData('text/plain')
	              setDragOverStage(null)
	              setDraggingId(null)
	              if (taskId) handleMove(taskId, stage.statuses[0])
	            }}
	            style={{
	              flex: '1 1 0', minWidth: 260, maxWidth: 290, display: 'flex', flexDirection: 'column',
	              borderRadius: 'var(--r)', transition: 'background 0.1s',
	              background: dragOverStage === stage.key ? 'var(--acc-soft)' : undefined,
	            }}
	          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '0 4px', minHeight: 36, marginBottom: 4 }}>
              <span className="section-label">{stage.label}</span>
              <span className="section-label" style={{ fontFamily: 'var(--font-mono)' }}>{items.length}</span>
              <button
                onClick={() => setDialogStatus(stage.statuses[0])}
                title="Add task"
                aria-label={`Add a task to ${stage.label}`}
                className="ak-col-add"
                style={{ marginLeft: 'auto', width: 32, height: 32, borderRadius: 'var(--r-sm)', color: 'var(--mut)', fontSize: 15, display: 'flex', alignItems: 'center', justifyContent: 'center' }}
              >+</button>
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: 8, padding: 4, flex: 1, minHeight: 40 }}>
              {items.map(task => (
                <TaskCard
                  key={task.id}
                  task={task}
                  dragging={draggingId === task.id}
                  onDragStart={() => setDraggingId(task.id)}
                  onDragEnd={() => { setDraggingId(null); setDragOverStage(null) }}
                  onOpen={() => navigate(`/tasks/${task.id}`)}
                  onStart={(headless: boolean) => handleStart(task, headless)}
                  onOpenAgent={() => navigate(`/agent/${task.assigned_to}`)}
                  showProject={!workspace}
                />
              ))}
              {items.length === 0 && (
                <div style={{ padding: 16, fontSize: 12, color: 'var(--mut2)', textAlign: 'center' }}>No tasks</div>
              )}
            </div>
          </div>
        )
      })}

      {strays.length > 0 && (
        <div style={{ flex: '1 1 0', minWidth: 260, maxWidth: 290, display: 'flex', flexDirection: 'column' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '0 4px', minHeight: 36, marginBottom: 4 }}
            title="These tasks' status has no stage in this workspace's workflow. Drag one into a column to move it.">
            <span className="section-label" style={{ color: 'var(--warn-ink)' }}>▲ Not in this workflow</span>
            <span className="section-label" style={{ fontFamily: 'var(--font-mono)' }}>{strays.length}</span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8, padding: 4 }}>
            {strays.map(task => (
              <TaskCard
                key={task.id}
                task={task}
                dragging={draggingId === task.id}
                onDragStart={() => setDraggingId(task.id)}
                onDragEnd={() => { setDraggingId(null); setDragOverStage(null) }}
                onOpen={() => navigate(`/tasks/${task.id}`)}
                onStart={(headless: boolean) => handleStart(task, headless)}
                onOpenAgent={() => navigate(`/agent/${task.assigned_to}`)}
                showProject={!workspace}
              />
            ))}
          </div>
        </div>
      )}

      {dialogStatus !== null && (
        <TaskDialog
          open
          initialStatus={dialogStatus}
          onClose={() => setDialogStatus(null)}
          onSaved={() => { setDialogStatus(null); load() }}
        />
      )}

      <GateFailureDialog
        open={gateBlock !== null}
        taskTitle={gateBlock?.taskTitle}
        evaluation={gateBlock?.evaluation ?? null}
        forcing={forcingGate}
        onCancel={() => setGateBlock(null)}
        onForce={confirmForceMove}
      />

      {moveError && (
        <div style={{
          position: 'fixed', bottom: 16, left: '50%', transform: 'translateX(-50%)', zIndex: 200,
          padding: '8px 16px', borderRadius: 'var(--r)', background: 'var(--err)', color: '#fff',
          fontSize: 13, fontWeight: 600, boxShadow: 'var(--shadow-lg)', cursor: 'pointer',
        }} onClick={() => setMoveError(null)}>
          {moveError}
        </div>
      )}
    </div>
    </div>
  )
}

/** A board card, as in the design lab: id and who made it, the title,
 * then badges for what the column doesn't say and the agent on it. The
 * whole card opens the task; a hover-revealed ▶ starts an agent (or
 * jumps to the thread if one's running). Drag to change stage. */
function TaskCard({ task, dragging, onDragStart, onDragEnd, onOpen, onStart, onOpenAgent, showProject }: {
  task: TaskSummary
  showProject: boolean
  dragging: boolean
  onDragStart: () => void
  onDragEnd: () => void
  onOpen: () => void
  onStart: (headless: boolean) => void
  onOpenAgent: () => void
}) {
  // agent_name is populated only when the writer is in session_manager
  // .active — task.assigned_to is never cleared on stop, so it can name
  // a session that died long ago. Key the strip off the live join, not
  // the stale id.
  const agentState = computeAgentState(!!task.agent_name, task.agent_running, task.agent_error)
  const st = agentState ? AGENT_STATE_TOKENS[agentState] : null
  const canStart = !task.assigned_to && !task.blocked_by_deps

  return (
    <div
      className="ak-card"
      draggable
      onDragStart={e => { e.dataTransfer.setData('text/plain', task.id); e.dataTransfer.effectAllowed = 'move'; onDragStart() }}
      onDragEnd={onDragEnd}
      onClick={onOpen}
      title="Open task"
      style={{
        position: 'relative',
        background: 'var(--card)', border: 'var(--bw) solid var(--line)', borderRadius: 'var(--r)',
        padding: '10px 12px', cursor: 'pointer', boxShadow: 'var(--shadow)',
        opacity: dragging ? 0.4 : 1,
        transition: 'box-shadow 0.12s ease, transform 0.12s ease',
      }}
    >
      <div style={{ display: 'flex', gap: 8, alignItems: 'baseline', fontFamily: 'var(--font-mono)', fontSize: 11.5, color: 'var(--mut)', marginBottom: 3, paddingRight: 26 }}>
        <span>#{shortTaskId(task.id)}</span>
        <span style={{ marginLeft: 'auto', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>by {createdByLabel(task.created_by)}</span>
      </div>
      <div style={{ fontSize: 14, fontWeight: 500, color: 'var(--ink)', lineHeight: 1.35 }}>{task.title}</div>

      {(showProject || task.status === 'blocked' || task.blocked_by_deps || task.status === 'planned' || (task.auto_dispatch && (task.status === 'open' || task.status === 'draft')) || (task.priority === 'high' || task.priority === 'urgent')
        || (task.steps_count > 0 && task.status !== 'done' && task.status !== 'abandoned')) && (
        <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', marginTop: 8 }}>
          {showProject && task.project && <Badge tone="mut">{task.project}</Badge>}
          {task.auto_dispatch && (task.status === 'open' || task.status === 'draft') && (
            <Badge tone="ok" title="Good to go — eligible for automatic workspace pickup">⚡ Good to go</Badge>
          )}
          {(task.priority === 'high' || task.priority === 'urgent') && <Badge tone="warn">{priorityBadge(task.priority)[0]}</Badge>}
          {/* Only the states the column doesn't already say. */}
          {task.status === 'blocked' && <Badge tone="warn">▲ Blocked</Badge>}
          {task.blocked_by_deps && <Badge tone="warn" title="Waiting on an unfinished dependency">waits on a task</Badge>}
          {task.status === 'planned' && <Badge tone="acc">Planned</Badge>}
          {/* Steps aren't ticked off when a task finishes, so a done
              task would show "0/4"; only in-flight tasks get the bar. */}
          {task.steps_count > 0 && task.status !== 'done' && task.status !== 'abandoned' && <Progress done={task.steps_done} total={task.steps_count} width={50} />}
        </div>
      )}

      {st && (
        <button
          onClick={e => { e.stopPropagation(); onOpenAgent() }}
          title={`Open ${task.agent_name}'s thread · ${st.label}`}
          style={{ display: 'inline-flex', alignItems: 'center', gap: 6, marginTop: 8, minHeight: 28, padding: '0 8px', borderRadius: 'var(--r-sm)', background: st.soft, maxWidth: '100%' }}
        >
          <span className={agentState === 'running' ? 'ak-pulse' : undefined}
            style={{ width: 7, height: 7, borderRadius: '50%', background: st.color, color: st.color, flexShrink: 0, position: 'relative' }} />
          <span style={{ fontSize: 12, fontFamily: 'var(--font-mono)', color: 'var(--ink)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{task.agent_name}</span>
        </button>
      )}

      {/* Hover-revealed action. When an agent is live, it's a single
          button jumping to the thread. When idle, it's a split button:
          a ▶ that on hover fans out into Start (watch) + Start headless.
          See .ak-card-action / .ak-split in index.css for the reveal. */}
      {st ? (
        <button
          className="ak-card-action"
          onClick={e => { e.stopPropagation(); onOpenAgent() }}
          title="Open thread"
          style={{
            position: 'absolute', right: 8, top: 9,
            width: 24, height: 24, borderRadius: 'var(--r-sm)', padding: 0,
            background: st.color, color: 'var(--acc-ink)',
            fontSize: 10, fontWeight: 700,
            display: 'flex', alignItems: 'center', justifyContent: 'center',
            cursor: 'pointer', boxShadow: 'var(--shadow)', border: 'none',
          }}
        >→</button>
      ) : (
        <div className="ak-card-action ak-split" style={{ position: 'absolute', right: 8, top: 9, display: 'flex', gap: 0 }}>
          <button
            onClick={e => { e.stopPropagation(); onStart(false) }}
            title="Start and open the thread"
            disabled={!canStart}
            style={{
              width: 24, height: 24, padding: 0, border: 'none',
              background: 'var(--acc)', color: 'var(--acc-ink)',
              fontSize: 10, fontWeight: 700, cursor: canStart ? 'pointer' : 'not-allowed',
              borderRadius: '6px 0 0 6px',
              display: 'flex', alignItems: 'center', justifyContent: 'center',
              boxShadow: 'var(--shadow)',
            }}
          >▶</button>
          {/* Headless half — hidden until the card is hovered (see
              .ak-split-headless in index.css). Uses opacity + transform
              rather than width:0 so the button stays a real layout
              element the browser can hover/click even mid-transition.
              🤖 = the agent going off to work on its own (autonomous). */}
          <button
            className="ak-split-headless"
            onClick={e => { e.stopPropagation(); onStart(true) }}
            title="Start in the background (headless)"
            disabled={!canStart}
            style={{
              height: 24, padding: 0,
              border: 'none', background: 'var(--card2)', color: 'var(--ink2)',
              fontSize: 11, fontWeight: 700, cursor: canStart ? 'pointer' : 'not-allowed',
              borderRadius: '0 6px 6px 0',
              display: 'flex', alignItems: 'center', justifyContent: 'center',
              whiteSpace: 'nowrap',
              boxShadow: 'var(--shadow)',
            }}
          >🤖</button>
        </div>
      )}
    </div>
  )
}

export default Board
