import { useCallback, useEffect, useRef, useState } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import {
  fetchTask, updateTask, deleteTask, toggleCriterion, createSession, fetchTaskAgents, fetchTaskHistory, answerAgent,
  mergeTask, openTaskPullRequest, pushWorkspaceBranch, fetchWorkflows,
  type TaskDetail as TDetail, type WorkflowInfo, type AgentInfo, type PastSession,
} from '../lib/api'
import { useWorkspaceScope } from '../lib/workspaceContext'
import { priorityBadge, statusBadge, statusStyle } from '../lib/statusColors'
import { computeAgentState, AGENT_STATE_TOKENS } from '../lib/agentState'
import { createdByLabel, shortTaskId, timeAgo } from '../lib/format'
import { useClickOutside } from '../lib/useClickOutside'
import { Badge, Card, Spinner } from '../components/primitives'
import DeskLayout from '../components/DeskLayout'
import Markdown from '../components/Markdown'

const LIFECYCLE = ['draft', 'open', 'in_progress', 'review', 'done']
const MOVE_TO = ['draft', 'open', 'in_progress', 'review', 'done', 'abandoned']
const REVIEW_GATE_LABELS: Record<string, string> = {
  auto: 'automatic, on completion',
  manual: 'you review it',
  none: 'no review',
}

function ts(e: number) { return new Date(e * 1000).toLocaleString() }

function TaskDetail() {
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const { workspace } = useWorkspaceScope()
  const [task, setTask] = useState<TDetail | null>(null)
  const [loading, setLoading] = useState(true)
  // The kebab menu in the header. useRef + useClickOutside mirrors the
  // pattern in WorkspaceSwitcher so it closes on an
  // outside mousedown without each call site re-rolling the listener.
  const [menuOpen, setMenuOpen] = useState(false)
  const [workflows, setWorkflows] = useState<WorkflowInfo[]>([])
  useEffect(() => { fetchWorkflows().then(d => setWorkflows(d.workflows)).catch(() => {}) }, [])
  const menuRef = useRef<HTMLDivElement>(null)
  useClickOutside(menuRef, menuOpen, () => setMenuOpen(false))
  const [agents, setAgents] = useState<AgentInfo[]>([])
  const [pastSessions, setPastSessions] = useState<PastSession[]>([])
  const [related, setRelated] = useState<TDetail[]>([])
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    if (!id) return
    try {
      // Fetched together, not task-then-agents sequentially — otherwise
      // the page renders with task loaded but agents still empty for a
      // beat, showing the Start buttons before flipping to "Watch" once
      // the agents call catches up. Whether an agent is already on this
      // task needs to be known from the very first render, not a moment
      // after it.
      const [t, agentsRes, historyRes] = await Promise.all([
        fetchTask(id),
        fetchTaskAgents(id).catch(() => ({ agents: [] })),
        fetchTaskHistory(id).catch(() => ({ sessions: [] })),
      ])
      setTask(t)
      setAgents(agentsRes.agents)
      setPastSessions(historyRes.sessions)
      setLoading(false)
      if (t.dependencies.length > 0) {
        const rs = await Promise.all(t.dependencies.map(d => fetchTask(d).catch(() => null)))
        setRelated(rs.filter((r): r is TDetail => r !== null))
      } else {
        setRelated([])
      }
    } catch {
      setLoading(false)
    }
  }, [id])

  // Poll so progress/status an agent writes while this page is open
  // shows up without a manual reload — same 5s cadence as the
  // Board/List task views (useTaskList.ts), which this page had no
  // equivalent of at all before.
  useEffect(() => {
    load()
    const interval = setInterval(load, 5000)
    return () => clearInterval(interval)
  }, [load])

  const handleToggleCriterion = async (criterion: string, met: boolean) => {
    if (!id) return
    const updated = await toggleCriterion(id, criterion, met)
    setTask(updated)
  }

  const handleStart = async (headless: boolean) => {
    if (!id) return
    setError('')
    try {
      const session = await createSession({ prompt: '', mode: 'agent', task_id: id, project_id: workspace || undefined })
      if (headless) load() // refresh so the "Agent active" link appears
      else navigate(`/agent/${session.id}`)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to start session')
    }
  }

  const handleRunReview = async () => {
    if (!id) return
    setError('')
    try {
      const updated = await updateTask(id, { status: 'done' })
      setTask(updated)
    } catch {
      setError('Not all acceptance criteria are met yet — done was refused.')
    }
  }

  const handleMove = async (status: string) => {
    if (!id) return
    setError('')
    try {
      setTask(await updateTask(id, { status }))
    } catch (e) {
      setError(e instanceof Error ? e.message : `Couldn't move it to ${status}`)
    }
  }

  const handleDelete = async () => {
    if (!id) return
    await deleteTask(id)
    navigate('/tasks')
  }

  if (loading) return <DeskLayout scale="narrow"><Card style={{ display: 'flex', justifyContent: 'center', padding: 40 }}><Spinner /></Card></DeskLayout>
  if (!task) return <DeskLayout scale="narrow"><Card>Task not found.</Card></DeskLayout>

  const stepsDone = task.steps.filter(s => s.status === 'done').length
  const metSet = new Set(task.criteria_met)
  // task.assigned_to is never cleared when a session stops, so it can
  // point at a dead session — agents (fetched live via
  // fetchTaskAgents) is the accurate signal for whether someone's
  // actually still on this task right now.
  const activeWriter = agents.find(a => !a.advisory)
  // Three-state indicator on the watch card (green/amber/red), shared
  // with the Board's task card via lib/agentState so both surfaces agree.
  const agentState = activeWriter
    ? computeAgentState(true, activeWriter.running, activeWriter.error)
    : null
  const st = agentState ? AGENT_STATE_TOKENS[agentState] : null

  const stageIndex = LIFECYCLE.indexOf(task.status === 'blocked' ? 'in_progress' : task.status === 'planned' ? 'open' : task.status)

  const blocked = task.unmet_dependencies.length > 0
  const workflow = workflows.find(w => task.project && w.used_by.includes(task.project)) ?? workflows.find(w => w.is_default)
  const menuItem: React.CSSProperties = { display: 'flex', alignItems: 'center', gap: 8, width: '100%', minHeight: 40, padding: '0 10px', border: 'none', background: 'transparent', cursor: 'pointer', fontFamily: 'inherit', fontSize: 13, fontWeight: 500, color: 'var(--ink2)', borderRadius: 'var(--r-sm)', textAlign: 'left' }
  const writerFirst = [...agents].sort((a, b) => Number(a.advisory) - Number(b.advisory))

  return (
    <DeskLayout scale="wide">
      {/* Breadcrumb with the actions, then the title and its badges. */}
      <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', marginBottom: 6 }}>
        <button onClick={() => navigate('/tasks')} className="btn-ghost" aria-label="Back to tasks">← Tasks</button>
        <span style={{ fontFamily: 'var(--font-mono)', fontSize: 12.5, color: 'var(--mut)', marginRight: 'auto' }}>#{shortTaskId(task.id)}</span>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          {activeWriter && st ? (
            <button
              onClick={() => navigate(`/agent/${activeWriter.id}`)}
              title={`Open ${activeWriter.name}'s thread · ${st.label}`}
              style={{ display: 'flex', alignItems: 'center', gap: 9, minHeight: 44, padding: '0 6px 0 12px', borderRadius: 'var(--r-sm)', cursor: 'pointer', background: st.soft, border: `var(--bw) solid color-mix(in srgb, ${st.color} 35%, transparent)` }}
            >
              <span className={agentState === 'running' ? 'ak-pulse' : undefined}
                style={{ width: 8, height: 8, borderRadius: '50%', background: st.color, color: st.color, flexShrink: 0, position: 'relative' }} />
              <span style={{ fontSize: 13, fontWeight: 700, color: 'var(--ink)', fontFamily: 'var(--font-mono)' }}>{activeWriter.name}</span>
              <span style={{ fontSize: 12.5, fontWeight: 700, color: 'var(--acc-ink)', background: 'var(--acc)', padding: '5px 10px', borderRadius: 'var(--r-sm)' }}>Watch →</span>
            </button>
          ) : (
            <button
              onClick={() => handleStart(false)}
              disabled={blocked}
              title={blocked ? 'Waiting on unfinished dependencies' : 'Start an agent on this task and open its thread'}
              style={{ minHeight: 44, padding: '0 16px', borderRadius: 'var(--r-sm)', fontSize: 13.5, fontWeight: 600, background: 'var(--acc)', color: 'var(--acc-ink)', opacity: blocked ? 0.5 : 1, cursor: blocked ? 'not-allowed' : 'pointer' }}
            >
              ▶ Start an agent
            </button>
          )}
          <button onClick={() => navigate(`/tasks/${task.id}/edit`)}
            style={{ minHeight: 44, padding: '0 14px', borderRadius: 'var(--r-sm)', fontSize: 13.5, fontWeight: 600, background: 'var(--card2)', color: 'var(--ink)', border: 'var(--bw) solid var(--line2)' }}>
            ✎ Edit
          </button>
          <div ref={menuRef} style={{ position: 'relative' }}>
            <button onClick={() => setMenuOpen(o => !o)} aria-label="More actions" aria-expanded={menuOpen}
              style={{ minWidth: 44, minHeight: 44, borderRadius: 'var(--r-sm)', background: 'var(--card2)', color: 'var(--ink2)', fontSize: 16, border: 'var(--bw) solid var(--line2)' }}>⋯</button>
            {menuOpen && (
              <div style={{ position: 'absolute', right: 0, top: 50, minWidth: 190, zIndex: 200, background: 'var(--card)', border: 'var(--bw) solid var(--line2)', borderRadius: 'var(--r)', boxShadow: 'var(--shadow-lg)', padding: 5 }}>
                {!activeWriter && (
                  <button onClick={() => { setMenuOpen(false); handleStart(true) }} disabled={blocked}
                    style={{ ...menuItem, opacity: blocked ? 0.5 : 1, cursor: blocked ? 'not-allowed' : 'pointer' }}>⏵ Start in the background</button>
                )}
                <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--mut)', textTransform: 'uppercase', letterSpacing: '.05em', padding: '8px 10px 4px' }}>Move to</div>
                {MOVE_TO.filter(m => m !== task.status).map(m => (
                  <button key={m} onClick={() => { setMenuOpen(false); handleMove(m) }} style={menuItem}>
                    <span aria-hidden="true" style={{ color: statusStyle(m).color }}>{statusStyle(m).glyph}</span> {statusStyle(m).label}
                  </button>
                ))}
                <div style={{ height: 1, background: 'var(--line)', margin: '4px 6px' }} />
                <button onClick={() => { setMenuOpen(false); handleDelete() }} style={{ ...menuItem, color: 'var(--err)' }}>✕ Delete task</button>
              </div>
            )}
          </div>
        </div>
      </div>
      <h1 className="page-title" style={{ overflowWrap: 'anywhere', marginBottom: 8 }}>{task.title}</h1>
      <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', marginBottom: 12 }}>
        <Badge tone={statusBadge(task.status)[1]}>{statusBadge(task.status)[0]}</Badge>
        <Badge tone={priorityBadge(task.priority)[1]}>{priorityBadge(task.priority)[0]}</Badge>
        {task.tags.map(tag => <Badge key={tag} tone="mut">#{tag}</Badge>)}
        {workflow && <span style={{ fontSize: 12.5, color: 'var(--ink)' }}>⇄ {workflow.name}</span>}
        {task.project && <span style={{ fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--mut)' }}>{task.project}</span>}
      </div>

      {/* Where the task is in its lifecycle: done stages ticked, the
          current one filled, the rest quiet. */}
      <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap', marginBottom: 18 }}>
        {LIFECYCLE.map((stage, i) => {
          const past = i < stageIndex, current = i === stageIndex
          const label = stage === 'in_progress' ? 'In progress' : stage[0].toUpperCase() + stage.slice(1)
          return (
            <span key={stage} style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <span style={{
                display: 'inline-flex', alignItems: 'center', gap: 4, minHeight: 30, padding: '0 10px', borderRadius: 'var(--r-sm)', fontSize: 13,
                fontWeight: current ? 600 : 500,
                background: current ? (task.status === 'blocked' ? 'var(--warn-soft)' : 'var(--acc)') : past ? 'var(--ok-soft)' : 'var(--card2)',
                color: current ? (task.status === 'blocked' ? 'var(--warn-ink)' : 'var(--acc-ink)') : past ? 'var(--ok)' : 'var(--mut)',
              }}>
                {past ? '✓ ' : current ? (task.status === 'blocked' ? '▲ ' : '● ') : ''}{label}
              </span>
              {i < LIFECYCLE.length - 1 && <span style={{ color: 'var(--mut)' }} aria-hidden="true">→</span>}
            </span>
          )
        })}
        {(task.status === 'blocked' || task.status === 'planned' || task.status === 'abandoned') && (
          <span style={{ color: 'var(--mut)', marginLeft: 6, fontSize: 12.5 }}>({task.status})</span>
        )}
      </div>

      <div className="task-page">
        <div className="task-main">
          {/* Anything waiting on you comes first. */}
          {agents.filter(a => a.pending_question).map(a => (
            <PendingQuestionCard key={a.id} agentId={a.id} agentName={a.name} pq={a.pending_question!} onAnswered={load} />
          ))}

          {blocked && (
            <Card style={{ background: 'var(--warn-soft)', border: 'var(--bw) solid var(--warn)' }}>
              <span style={{ fontSize: 13, color: 'var(--ink)' }}>
                Waiting on: {task.unmet_dependencies.map((d, i) => (
                  <span key={d.id}>
                    {i > 0 && ', '}
                    <a href={`/tasks/${d.id}`} onClick={e => { e.preventDefault(); navigate(`/tasks/${d.id}`) }} style={{ color: 'var(--warn-ink)', fontWeight: 600, textDecoration: 'underline' }}>{d.title}</a>
                  </span>
                ))}. This task can't start until {task.unmet_dependencies.length > 1 ? 'they are' : 'it is'} done.
              </span>
            </Card>
          )}

          {error && <div role="alert" style={{ fontSize: 13, color: 'var(--err)' }}>{error}</div>}

          {task.status === 'review' && task.review_gate === 'auto' && (
            <Card style={{ background: 'var(--acc-soft)', border: 'var(--bw) solid var(--acc)' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                <span style={{ fontSize: 13, color: 'var(--ink)' }}>Auto review: it moves to Done once every criterion is met.</span>
                <button onClick={handleRunReview} style={{ minHeight: 40, padding: '0 14px', borderRadius: 'var(--r-sm)', fontSize: 13, fontWeight: 600, background: 'var(--acc)', color: 'var(--acc-ink)' }}>Check now</button>
              </div>
            </Card>
          )}

          <FinishBanner task={task} onChanged={load} />

          <Panel title="Description" action={<LinkButton onClick={() => navigate(`/tasks/${task.id}/edit`)}>Edit</LinkButton>}>
            {task.description
              ? <div style={{ maxWidth: '68ch' }}><Markdown>{task.description}</Markdown></div>
              : <span style={{ fontSize: 13, color: 'var(--mut)' }}>No description.</span>}
          </Panel>

          <Panel title="Acceptance criteria" meta={task.acceptance_criteria.length ? `${metSet.size}/${task.acceptance_criteria.length} met` : undefined}>
            {task.acceptance_criteria.length === 0
              ? <span style={{ fontSize: 13, color: 'var(--mut)' }}>None yet. Add some so “done” means something.</span>
              : (
                <div role="list">
                  {task.acceptance_criteria.map((c, i) => {
                    const met = metSet.has(c)
                    return (
                      <button key={i} role="listitem" aria-pressed={met} onClick={() => handleToggleCriterion(c, !met)}
                        style={{ display: 'flex', gap: 12, alignItems: 'center', width: '100%', minHeight: 48, padding: '6px 0', textAlign: 'left', borderTop: i ? 'var(--bw) solid var(--line)' : 'none' }}>
                        <span aria-hidden="true" style={{
                          width: 20, height: 20, borderRadius: 'var(--r-xs)', flexShrink: 0,
                          border: `var(--bw) solid ${met ? 'var(--acc)' : 'var(--line2)'}`, background: met ? 'var(--acc)' : 'transparent',
                          color: 'var(--acc-ink)', fontSize: 13, display: 'flex', alignItems: 'center', justifyContent: 'center',
                        }}>{met ? '✓' : ''}</span>
                        <span style={{ fontSize: 13.5, color: 'var(--ink)' }}>{c}</span>
                      </button>
                    )
                  })}
                  <div style={{ fontSize: 12, color: 'var(--mut)', marginTop: 8 }}>Done needs all of them met. Agents can mark them; only you can move a task to Done.</div>
                </div>
              )}
          </Panel>

          {task.steps.length > 0 && (
            <Panel title="Steps" meta={`${stepsDone}/${task.steps.length} done`}>
              {task.steps.map((s, i) => (
                <div key={s.id}>
                  <StepRow title={s.title} status={s.status} first={i === 0} />
                  {s.sub_steps.map((ss: { id: string; title: string; status: string }) => <StepRow key={ss.id} title={ss.title} status={ss.status} nested />)}
                </div>
              ))}
            </Panel>
          )}

          <Panel title="Activity" meta="progress log, newest first">
            {task.progress.length === 0
              ? <span style={{ fontSize: 13, color: 'var(--mut)' }}>Nothing logged yet.</span>
              : (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                  {[...task.progress].reverse().map((p, i) => {
                    const isBlocker = !!p.blocker
                    return (
                      <div key={i} style={{ display: 'flex', gap: 10 }}>
                        <span aria-hidden="true" style={{ width: 8, height: 8, marginTop: 7, borderRadius: '50%', flexShrink: 0, background: isBlocker ? 'var(--warn)' : p.status === 'done' ? 'var(--ok)' : 'var(--acc)' }} />
                        <div style={{ flex: 1, minWidth: 0 }}>
                          <div style={{ display: 'flex', gap: 8, alignItems: 'baseline', flexWrap: 'wrap' }}>
                            <span style={{ fontWeight: 600, fontSize: 13, color: 'var(--ink)' }}>{p.caller && p.caller !== 'user' ? p.caller : 'you'}</span>
                            <span style={{ fontSize: 11.5, color: isBlocker ? 'var(--warn-ink)' : 'var(--mut)', textTransform: 'uppercase', fontWeight: 700, letterSpacing: '.04em' }}>{p.status.replace('_', ' ')}</span>
                            <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11.5, color: 'var(--mut)' }} title={ts(p.timestamp)}>{timeAgo(p.timestamp)}</span>
                          </div>
                          <div style={{ fontSize: 13.5, color: 'var(--ink2)', lineHeight: 1.5, marginTop: 2, overflowWrap: 'anywhere' }}><Markdown>{p.entry}</Markdown></div>
                          {p.actions_taken.length > 0 && (
                            <div style={{ display: 'flex', flexDirection: 'column', gap: 2, marginTop: 4 }}>
                              {p.actions_taken.map((a, k) => <span key={k} style={{ fontFamily: 'var(--font-mono)', fontSize: 11.5, color: 'var(--mut)', overflowWrap: 'anywhere' }}>› {a}</span>)}
                            </div>
                          )}
                          {p.blocker?.question && (
                            <div style={{ marginTop: 6, padding: '8px 10px', borderRadius: 'var(--r-sm)', background: 'var(--warn-soft)', fontSize: 13, color: 'var(--ink)' }}>Asked: {p.blocker.question}</div>
                          )}
                          {p.resolution && <div style={{ fontSize: 12.5, color: 'var(--ok)', marginTop: 4 }}>✓ {p.resolution}</div>}
                          {p.next_step && <div style={{ fontSize: 12.5, color: 'var(--mut)', marginTop: 4 }}>Next: {p.next_step}</div>}
                        </div>
                      </div>
                    )
                  })}
                </div>
              )}
          </Panel>
        </div>

        <div className="task-side">
          <Panel title="Details">
            <Row l="Status" v={<Badge tone={statusBadge(task.status)[1]}>{statusBadge(task.status)[0]}</Badge>} />
            <Row l="Priority" v={<Badge tone={priorityBadge(task.priority)[1]}>{priorityBadge(task.priority)[0]}</Badge>} />
            {workflow && <Row l="Workflow" v={<a href={`/workflows/${workflow.id}`} onClick={e => { e.preventDefault(); navigate(`/workflows/${workflow.id}`) }}>⇄ {workflow.name}</a>} />}
            <Row l="Review" v={REVIEW_GATE_LABELS[task.review_gate] || task.review_gate} />
            {task.branch && <Row l="Branch" v={task.branch} mono />}
            {related.length > 0 && (
              <div style={{ marginBottom: 8 }}>
                <div style={{ fontSize: 12, color: 'var(--mut)', marginBottom: 4 }}>Depends on</div>
                {related.map(r => (
                  <a key={r.id} href={`/tasks/${r.id}`} onClick={e => { e.preventDefault(); navigate(`/tasks/${r.id}`) }}
                    style={{ display: 'block', fontSize: 12.5, color: 'var(--ink2)', marginBottom: 3 }}>
                    <span style={{ color: statusStyle(r.status).color }}>{r.status === 'done' ? '✓' : '○'}</span> {r.title}
                  </a>
                ))}
              </div>
            )}
            <Row l="Credentials" v={task.required_credentials.length ? task.required_credentials.join(', ') : 'none needed'} mono={task.required_credentials.length > 0} />
            <Row l="Created" v={`${createdByLabel(task.created_by)} · ${timeAgo(task.created_at)}`} />
            <Row l="Updated" v={timeAgo(task.updated_at)} />
          </Panel>

          <Panel title="Agents on this task">
            {writerFirst.length === 0 && pastSessions.length === 0 && (
              <span style={{ fontSize: 13, color: 'var(--mut)' }}>None yet.</span>
            )}
            {writerFirst.map(a => (
              <a key={a.id} href={`/agent/${a.id}`} onClick={e => { e.preventDefault(); navigate(`/agent/${a.id}`) }}
                style={{ display: 'flex', gap: 10, alignItems: 'center', padding: 10, borderRadius: 'var(--r-sm)', background: 'var(--card2)', marginBottom: 8, minHeight: 48 }}>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ fontFamily: 'var(--font-mono)', fontSize: 13, color: 'var(--ink)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{a.name}</div>
                  <div style={{ fontSize: 12, color: 'var(--mut)' }}>
                    {a.advisory ? `${a.role || 'advisory'} · read-only` : 'writer · own branch'} · {a.running ? 'working' : a.pending_question ? 'waiting on you' : 'idle'}
                  </div>
                </div>
                <span aria-hidden="true" style={{ color: 'var(--acc)' }}>→</span>
              </a>
            ))}
            {pastSessions.length > 0 && (
              <>
                <div style={{ fontSize: 12, color: 'var(--mut)', margin: '6px 0 4px' }}>Earlier</div>
                {pastSessions.map(s => (
                  <a key={s.id} href={`/agent/${s.id}`} onClick={e => { e.preventDefault(); navigate(`/agent/${s.id}`) }}
                    style={{ display: 'flex', gap: 8, alignItems: 'center', minHeight: 36, fontSize: 12.5, color: 'var(--ink2)' }}>
                    <span style={{ fontFamily: 'var(--font-mono)', flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{s.name}</span>
                    <span style={{ color: 'var(--mut)' }}>{s.advisory ? s.role || 'advisory' : 'writer'} · {timeAgo(s.stopped_at)}</span>
                  </a>
                ))}
              </>
            )}
          </Panel>

          {task.out_of_scope.length > 0 && (
            <Panel title="Out of scope">
              <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13, color: 'var(--ink2)', lineHeight: 1.7 }}>
                {task.out_of_scope.map(x => <li key={x}>{x}</li>)}
              </ul>
            </Panel>
          )}

          {toolCounts(task.progress).length > 0 && (
            <Panel title="Tools used">
              {toolCounts(task.progress).map(([name, count]) => <Row key={name} l={name} v={`×${count}`} mono />)}
            </Panel>
          )}
        </div>
      </div>
    </DeskLayout>
  )
}

function Panel({ title, meta, action, children }: { title: string; meta?: string; action?: React.ReactNode; children: React.ReactNode }) {
  return (
    <Card style={{ padding: 16 }}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, marginBottom: 10 }}>
        <h2 style={{ fontSize: 15, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', color: 'var(--ink)' }}>{title}</h2>
        {meta && <span style={{ fontSize: 12, color: 'var(--mut)' }}>{meta}</span>}
        <span style={{ flex: 1 }} />
        {action}
      </div>
      {children}
    </Card>
  )
}

function LinkButton({ onClick, children }: { onClick: () => void; children: React.ReactNode }) {
  return <button onClick={onClick} style={{ minHeight: 32, padding: '0 8px', fontSize: 12.5, fontWeight: 600, color: 'var(--acc)', borderRadius: 'var(--r-sm)' }}>{children}</button>
}

function StepRow({ title, status, nested, first }: { title: string; status: string; nested?: boolean; first?: boolean }) {
  const label = { done: '✓ done', in_progress: '● working', blocked: '▲ blocked' }[status] ?? 'to do'
  const color = { done: 'var(--ok)', in_progress: 'var(--acc)', blocked: 'var(--warn-ink)' }[status] ?? 'var(--mut)'
  return (
    <div style={{ display: 'flex', gap: 10, alignItems: 'center', minHeight: 44, paddingLeft: nested ? 24 : 0, borderTop: first ? 'none' : 'var(--bw) solid var(--line)' }}>
      {nested && <span aria-hidden="true" style={{ color: 'var(--mut)' }}>↳</span>}
      <span style={{ flex: 1, minWidth: 0, fontSize: 13.5, color: status === 'done' ? 'var(--mut)' : 'var(--ink)' }}>{title}</span>
      <span style={{ fontSize: 12, fontWeight: 600, color, whiteSpace: 'nowrap' }}>{label}</span>
    </div>
  )
}

function Row({ l, v, mono }: { l: string; v: React.ReactNode; mono?: boolean }) {
  return (
    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, fontSize: 13, minHeight: 36, borderBottom: '1px solid var(--line)' }}>
      <span style={{ color: 'var(--mut)', flexShrink: 0 }}>{l}</span>
      <span style={{ color: 'var(--ink)', fontFamily: mono ? 'var(--font-mono)' : undefined, textAlign: 'right', minWidth: 0, overflowWrap: 'anywhere' }}>{v}</span>
    </div>
  )
}

function toolCounts(progress: TDetail['progress']): [string, number][] {
  const counts = new Map<string, number>()
  for (const p of progress) {
    const m = p.entry.match(/^\[([^\]]+)\]/)
    if (m) counts.set(m[1], (counts.get(m[1]) || 0) + 1)
  }
  return [...counts.entries()]
}

function PendingQuestionCard({ agentId, agentName, pq, onAnswered }: { agentId: string; agentName: string; pq: { question: string; options: string[] | null }; onAnswered: () => void }) {
  const [answer, setAnswer] = useState('')
  const [sending, setSending] = useState(false)

  const handleAnswer = async (text: string) => {
    if (!text.trim() || sending) return
    setSending(true)
    try {
      await answerAgent(agentId, text.trim())
      setAnswer('')
      onAnswered()
    } catch { setSending(false) }
  }

  return (
    <Card style={{ background: 'var(--warn-soft)', border: 'var(--bw) solid var(--warn)' }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginBottom: 6 }}>
        <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--warn-ink)' }}>▲ waiting on you</span>
        <span style={{ fontSize: 12, color: 'var(--ink2)', fontFamily: 'var(--font-mono)' }}>asked by {agentName}</span>
      </div>
      <div style={{ fontSize: 15, color: 'var(--ink)', marginBottom: 10, lineHeight: 1.45 }}>{pq.question}</div>
      {pq.options && pq.options.length > 0 && (
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 8 }}>
          {pq.options.map((o, i) => (
            <button key={i} disabled={sending} onClick={() => handleAnswer(o)}
              style={{ fontSize: 12.5, padding: '5px 12px', borderRadius: 'var(--r-sm)', background: 'var(--acc-soft)', color: 'var(--acc)', fontWeight: 600, opacity: sending ? 0.6 : 1 }}
            >{o}</button>
          ))}
        </div>
      )}
      <div style={{ display: 'flex', gap: 8 }}>
        <input
          value={answer}
          onChange={e => setAnswer(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter') handleAnswer(answer) }}
          placeholder="Answer…"
          disabled={sending}
          style={{ flex: 1, padding: '6px 10px', borderRadius: 'var(--r-sm)', border: 'var(--bw) solid var(--line2)', background: 'var(--card2)', color: 'var(--ink)', fontSize: 12.5, outline: 'none', fontFamily: 'inherit', opacity: sending ? 0.6 : 1 }}
        />
        {/* Same padding as every other primary-action button in this
            file (header Edit/Delete/Start/Watch, Run review now) — was
            6px 16px here, an unexplained one-off. */}
        <button onClick={() => handleAnswer(answer)} disabled={sending || !answer.trim()}
          style={{ padding: '5px 12px', borderRadius: 'var(--r-sm)', fontSize: 12.5, fontWeight: 600, background: 'var(--acc)', color: 'var(--acc-ink)', whiteSpace: 'nowrap', opacity: sending || !answer.trim() ? 0.6 : 1 }}
        >Answer</button>
      </div>
    </Card>
  )
}

/** Landing an approved task's work on the mainline.
 *
 * Only ever shown on a *done* task, and that's not cosmetic: reaching
 * review merely pauses the session, and a paused session still owns the
 * repo (SessionManager._repo_writers). A merge moves HEAD, so offering
 * this any earlier would be refused every time.
 *
 * Three quiet states before it shows anything — no repo at all, nothing
 * ahead of the base branch, or already merged. Following how Review
 * handles `has_repo`: absent, not disabled with an explanation. */
function FinishBanner({ task, onChanged }: { task: TDetail; onChanged: () => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [pushHint, setPushHint] = useState(0)

  const finish = task.finish
  const isPr = finish?.finish_action === 'pull_request'

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true)
    setError('')
    try {
      const res = (await fn()) as { base_ahead_of_remote?: number }
      // A local merge leaves the base branch ahead only locally. Saying
      // so is what stops "merged" being read as "in the remote mainline".
      if (typeof res?.base_ahead_of_remote === 'number') setPushHint(res.base_ahead_of_remote)
      onChanged()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not finish this task')
    } finally {
      setBusy(false)
    }
  }

  if (task.pull_request_url) {
    return (
      <Card style={{ marginBottom: 20 }}>
        <span style={{ fontSize: 13, color: 'var(--ink2)' }}>
          Pull request open —{' '}
          <a href={task.pull_request_url} target="_blank" rel="noreferrer" style={{ color: 'var(--acc)', fontWeight: 600 }}>
            {task.pull_request_url.replace('https://', '')}
          </a>
        </span>
      </Card>
    )
  }

  if (task.merged_into) {
    return (
      <Card style={{ marginBottom: 20 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <span style={{ fontSize: 13, color: 'var(--ok)' }}>
            ✓ Merged into <code style={{ fontFamily: 'var(--font-mono)' }}>{task.merged_into}</code>
          </span>
          {pushHint > 0 && (
            <>
              <span style={{ flex: 1 }} />
              <span style={{ fontSize: 12, color: 'var(--mut)' }}>
                {pushHint} commit{pushHint !== 1 ? 's' : ''} not pushed
              </span>
              <button
                onClick={() => run(() => pushWorkspaceBranch(task.project, task.merged_into))}
                disabled={busy}
                style={{ fontSize: 12, fontWeight: 600, color: 'var(--acc)' }}
              >
                Push {task.merged_into}
              </button>
            </>
          )}
        </div>
      </Card>
    )
  }

  // Nothing to offer: not done yet, no repo, nothing on the branch, or
  // the workspace is set up not to finish tasks this way.
  if (task.status !== 'done') return null
  if (!finish?.has_repo || finish.commits_ahead === 0) return null
  if (finish.finish_action === 'none') return null

  return (
    <Card style={{ marginBottom: 20 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
        <div style={{ flex: 1 }}>
          <div style={{ fontSize: 13, color: 'var(--ink)' }}>
            {finish.commits_ahead} commit{finish.commits_ahead !== 1 ? 's' : ''} on{' '}
            <code style={{ fontFamily: 'var(--font-mono)', fontSize: 12 }}>{finish.branch}</code>
            {!isPr && (
              <>
                {' '}{finish.commits_ahead === 1 ? "isn't" : "aren't"} in{' '}
                <code style={{ fontFamily: 'var(--font-mono)', fontSize: 12 }}>{finish.base}</code> yet
              </>
            )}
          </div>
          {error && <div style={{ fontSize: 12, color: 'var(--err)', marginTop: 4 }}>{error}</div>}
        </div>
        <button
          onClick={() => run(() => (isPr ? openTaskPullRequest(task.id) : mergeTask(task.id)))}
          disabled={busy}
          style={{
            padding: '6px 14px', borderRadius: 'var(--r-sm)', fontSize: 12.5, fontWeight: 600,
            background: 'var(--acc)', color: 'var(--acc-ink)', opacity: busy ? 0.6 : 1,
          }}
        >
          {busy
            ? (isPr ? 'Opening…' : 'Merging…')
            : (isPr ? 'Open pull request' : `Merge into ${finish.base}`)}
        </button>
      </div>
    </Card>
  )
}

export default TaskDetail
