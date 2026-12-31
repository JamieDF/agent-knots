import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import DeskLayout from '../components/DeskLayout'
import NewSessionDialog from '../components/NewSessionDialog'
import SetupWizard from '../components/SetupWizard'
import { isSetupWizardSkipped } from '../lib/setup'
import WorkspaceDialog from '../components/WorkspaceDialog'
import { Badge, Card, Progress, Seg, type Tone } from '../components/primitives'
import {
  createPlayground, createSession, fetchAgentHistory, fetchAgents, fetchModelHealth, fetchSettings, fetchTasks, fetchWorkspaces,
  type AgentHistoryEntry, type AgentInfo, type ModelHealth, type TaskSummary, type Workspace,
} from '../lib/api'
import { shortTaskId } from '../lib/format'
import { useWorkspaceScope } from '../lib/workspaceContext'

type State = 'needs' | 'running' | 'idle' | 'done' | 'failed'
type Filter = 'all' | State

const STATE_BADGE: Record<State, [string, Tone]> = {
  needs: ['▲ needs you', 'warn'],
  running: ['● running', 'acc'],
  idle: ['‖ idle', 'mut'],
  done: ['✓ done', 'ok'],
  failed: ['✕ failed', 'err'],
}

interface Row {
  id: string; name: string; state: State; live: boolean
  taskId: string | null; project: string | null
  model: string; tokens: number; started: number; ended: number | null
}

function liveState(a: AgentInfo): State {
  if (a.pending_question) return 'needs'
  if (a.running) return 'running'
  return a.error ? 'failed' : 'idle'
}

function toRows(live: AgentInfo[], ended: AgentHistoryEntry[]): Row[] {
  const liveIds = new Set(live.map(a => a.id))
  return [
    ...live.map(a => ({
      id: a.id, name: a.name, state: liveState(a), live: true, taskId: a.task_id, project: a.project_id,
      model: a.model, tokens: a.tokens_used, started: a.started_at, ended: null,
    })),
    ...ended.filter(a => !liveIds.has(a.id)).map(a => ({
      id: a.id, name: a.name, state: (a.error ? 'failed' : 'done') as State, live: false, taskId: a.task_id,
      project: a.project_id, model: a.model, tokens: a.tokens_used, started: a.started_at, ended: a.stopped_at,
    })),
  ]
}

function startOfToday(): number {
  const d = new Date()
  d.setHours(0, 0, 0, 0)
  return d.getTime() / 1000
}

function duration(seconds: number): string {
  const m = Math.max(0, Math.round(seconds / 60))
  if (m < 60) return `${m}m`
  const h = Math.round(m / 60)
  return h < 48 ? `${h}h` : `${Math.round(h / 24)}d`
}

function modelShort(model: string): string {
  return model.split('/').pop()!.split('-00001-of-')[0].replace(/\.gguf$/, '')
}

/** Agents: who's working, who needs you, and what finished. Live
 * sessions and ended ones (kept across restarts) in one list, grouped. */
function Agents() {
  const { workspace: scope } = useWorkspaceScope()
  const navigate = useNavigate()
  const [live, setLive] = useState<AgentInfo[]>([])
  const [ended, setEnded] = useState<AgentHistoryEntry[]>([])
  const [tasks, setTasks] = useState<TaskSummary[]>([])
  const [workspaces, setWorkspaces] = useState<Workspace[] | null>(null)
  const [models, setModels] = useState<ModelHealth[]>([])
  const [error, setError] = useState<string | null>(null)
  const [filter, setFilter] = useState<Filter>('all')
  const [showWizard, setShowWizard] = useState(false)
  const [showNewSession, setShowNewSession] = useState(false)
  const [startingQuick, setStartingQuick] = useState(false)
  const [showNewWorkspace, setShowNewWorkspace] = useState(false)
  const [playground, setPlayground] = useState<{ busy: boolean; error: string }>({ busy: false, error: '' })

  useEffect(() => {
    fetchSettings().then(s => { if (!s.configured && !isSetupWizardSkipped()) setShowWizard(true) }).catch(() => {})
    fetchModelHealth().then(d => setModels(d.models)).catch(() => {})
  }, [])

  const load = useCallback(async () => {
    try {
      const [a, h, t, w] = await Promise.all([
        fetchAgents(), fetchAgentHistory(scope, 200), fetchTasks({ limit: 300 }), fetchWorkspaces(),
      ])
      setLive(a.agents); setEnded(h.agents); setTasks(t.tasks); setWorkspaces(w.workspaces); setError(null)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Connection failed')
    }
  }, [scope])

  useEffect(() => {
    load()
    const t = setInterval(load, 3000)
    return () => clearInterval(t)
  }, [load])

  const taskById = useMemo(() => new Map(tasks.map(t => [t.id, t])), [tasks])
  const wsName = useCallback((id: string | null) => workspaces?.find(w => w.id === id)?.name ?? id ?? 'no workspace', [workspaces])

  // Leads have their own home (Chat); this page is the agents doing the work.
  const rows = useMemo(() => toRows(live, ended)
    .filter(r => !scope || r.project === scope)
    .filter(r => !live.find(a => a.id === r.id && a.role === 'lead') && !ended.find(a => a.id === r.id && a.role === 'lead')),
  [live, ended, scope])

  const today = startOfToday()
  const count = (s: State) => rows.filter(r => r.state === s).length
  const tokensToday = rows.filter(r => r.started >= today).reduce((n, r) => n + r.tokens, 0)
  const shown = filter === 'all' ? rows : rows.filter(r => r.state === filter)
  const byStart = (a: Row, b: Row) => b.started - a.started
  const groups: [string, Row[], string?][] = [
    ['Needs you', shown.filter(r => r.state === 'needs').sort(byStart)],
    ['Running', shown.filter(r => r.state === 'running').sort(byStart)],
    ['Failed', shown.filter(r => r.live && r.state === 'failed').sort(byStart)],
    ['Idle', shown.filter(r => r.state === 'idle').sort(byStart), 'Finished a turn; open for another message.'],
    ['Finished today', shown.filter(r => !r.live && (r.ended ?? 0) >= today).sort((a, b) => (b.ended ?? 0) - (a.ended ?? 0))],
  ]
  const earlier = shown.filter(r => !r.live && (r.ended ?? 0) < today).sort((a, b) => (b.ended ?? 0) - (a.ended ?? 0))

  const modelBadge = (model: string) => {
    const short = modelShort(model)
    const m = models.find(x => x.model === short)
    return <Badge tone={m && !m.is_default ? 'acc' : 'ok'} title={model}>◆ {m ? m.name : short}</Badge>
  }

  const tryPlayground = async () => {
    setPlayground({ busy: true, error: '' })
    try { await createPlayground(); await load(); setPlayground({ busy: false, error: '' }) }
    catch (e) { setPlayground({ busy: false, error: e instanceof Error ? e.message : 'Could not set up the playground' }) }
  }

  if (showWizard) {
    return (
      <DeskLayout>
        <SetupWizard onComplete={() => setShowWizard(false)} onSkip={() => setShowWizard(false)} />
      </DeskLayout>
    )
  }

  const startQuickChat = async () => {
    setStartingQuick(true)
    try {
      const s = await createSession({ prompt: '', mode: 'assistant' })
      navigate(`/agent/${s.id}`)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not start scratch chat')
    } finally {
      setStartingQuick(false)
    }
  }

  const plural = (n: number, w: string) => `${n} ${w}`
  return (
    <DeskLayout scale="full">
      <div className="page-head">
        <div style={{ flex: 1, minWidth: 0 }}>
          <h1 className="page-title">Agents</h1>
          <div className="page-sub">
            {scope ? `${wsName(scope)} · ` : ''}{plural(count('running'), 'running')} · {count('needs')} waiting on you · {tokensToday.toLocaleString()} tokens today
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          <button
            className="btn-secondary"
            onClick={startQuickChat}
            disabled={startingQuick}
            title="Start a lightweight scratch conversation — attach a task or workspace later"
          >
            {startingQuick ? 'Starting…' : 'Quick chat'}
          </button>
          <button className="btn-primary" onClick={() => setShowNewSession(true)}>＋ New agent</button>
        </div>
      </div>

      {error && <Card style={{ marginBottom: 16, borderColor: 'var(--err)' }}><span style={{ color: 'var(--err)', fontSize: 13 }}>{error}; retrying…</span></Card>}

      {workspaces?.length === 0 && (
        <Card style={{ marginBottom: 18 }}>
          <div style={{ textAlign: 'center', padding: 12, color: 'var(--mut)', fontSize: 13.5 }}>
            No workspaces yet.{' '}
            <button onClick={() => setShowNewWorkspace(true)} style={{ color: 'var(--acc)', fontWeight: 600 }}>+ Create workspace</button>
            {' '}to point agents at a real project, or start one{' '}
            <button onClick={() => setShowNewSession(true)} style={{ color: 'var(--acc)', fontWeight: 600 }}>without one</button>.
            <div style={{ marginTop: 8, fontSize: 12.5 }}>
              Not sure yet?{' '}
              <button onClick={tryPlayground} disabled={playground.busy} style={{ color: 'var(--acc)', fontWeight: 600 }}>
                {playground.busy ? 'Setting up the playground…' : 'Try the playground'}
              </button>
              : a real half-built project, with the tasks that built it.
            </div>
            {playground.error && <div style={{ marginTop: 8, fontSize: 12, color: 'var(--err)' }}>{playground.error}</div>}
          </div>
        </Card>
      )}

      <div style={{ marginBottom: 18 }}>
        <Seg label="Show" value={filter} onChange={setFilter} options={[
          { value: 'all', label: `All ${rows.length}` },
          { value: 'needs', label: `Needs you ${count('needs')}` },
          { value: 'running', label: `Running ${count('running')}` },
          ...(count('idle') ? [{ value: 'idle' as const, label: `Idle ${count('idle')}` }] : []),
          { value: 'done', label: `Done ${count('done')}` },
          { value: 'failed', label: `Failed ${count('failed')}` },
        ]} />
      </div>

      {groups.filter(([, list]) => list.length > 0).map(([title, list, note]) => (
        <section key={title} style={{ marginBottom: 18 }}>
          <div className="section-label">{title} · {list.length}{note && <span style={{ textTransform: 'none', letterSpacing: 0, fontWeight: 500 }}> · {note}</span>}</div>
          <AgentTable rows={list} taskById={taskById} wsName={scope ? null : wsName} modelBadge={modelBadge} />
        </section>
      ))}

      <section>
        <div className="section-label">Earlier{earlier.length ? ` · ${earlier.length}` : ''}</div>
        {earlier.length
          ? <AgentTable rows={earlier} taskById={taskById} wsName={scope ? null : wsName} modelBadge={modelBadge} />
          : <Card style={{ textAlign: 'center', color: 'var(--mut)', fontSize: 13 }}>
              {rows.length ? 'Nothing older yet. Finished agents stay here after a restart.' : 'No agents yet. Ask the lead in Chat, or start one with New agent.'}
            </Card>}
      </section>

      <NewSessionDialog open={showNewSession} onClose={() => setShowNewSession(false)} defaultWorkspace={scope} />
      {showNewWorkspace && (
        <WorkspaceDialog workspace={null} onClose={() => setShowNewWorkspace(false)} onSaved={() => { setShowNewWorkspace(false); load() }} />
      )}
    </DeskLayout>
  )
}

function AgentTable({ rows, taskById, wsName, modelBadge }: {
  rows: Row[]
  taskById: Map<string, TaskSummary>
  wsName: ((id: string | null) => string) | null
  modelBadge: (model: string) => ReactNode
}) {
  const now = Date.now() / 1000
  return (
    <Card style={{ padding: 0, marginTop: 8, overflow: 'hidden' }}>
      <div className="agent-row agent-row-head" aria-hidden="true">
        <span>Agent · task</span><span>Model</span><span>State</span><span>Progress</span><span>Tokens</span><span>Time</span><span />
      </div>
      {rows.map(r => {
        const task = r.taskId ? taskById.get(r.taskId) : undefined
        // Steps when the task has them (the lab's "3/6"), else criteria.
        const [done, total] = !task ? [0, 0]
          : task.steps_count ? [task.steps_done, task.steps_count] : [task.criteria_met_count, task.criteria_count]
        const [label, tone] = STATE_BADGE[r.state]
        return (
          <Link key={r.id} to={`/agent/${r.id}`} className="agent-row" aria-label={`${r.name}, ${label.slice(2)}`}>
            <span style={{ minWidth: 0 }}>
              <span className="agent-name" title={r.name}>{r.name}</span>
              <span className="agent-sub">
                {wsName ? `${wsName(r.project)} · ` : ''}
                {task ? `#${shortTaskId(task.id)} · ${task.title}` : r.taskId ? `#${shortTaskId(r.taskId)}` : 'no task'}
              </span>
            </span>
            <span className="agent-model">{modelBadge(r.model)}</span>
            <span className="agent-state"><Badge tone={tone}>{label}</Badge></span>
            <span className="agent-progress">{total ? <Progress done={done} total={total} width={50} /> : <span style={{ color: 'var(--mut)' }}>—</span>}</span>
            <span className="agent-tokens">{r.tokens.toLocaleString()}</span>
            <span className="agent-time">{duration((r.ended ?? now) - r.started)}</span>
            <span className="agent-go" aria-hidden="true">›</span>
          </Link>
        )
      })}
    </Card>
  )
}

export default Agents
