import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  attachSession, fetchTasks, fetchWorkspaces, handoffSession,
  type AgentInfo, type TaskSummary, type Workspace,
} from '../lib/api'
import { Dialog, Field, Seg, inputStyle } from './primitives'

type Mode = 'attach' | 'handoff'

interface Props {
  open: boolean
  agent: AgentInfo
  initialTab?: Mode
  onClose: () => void
  onAttached: (updated: AgentInfo) => void
}

/** Attach task metadata to an existing scratch/session conversation, or
 * hand it off into a fresh workspace session (with a real repo worktree)
 * when repo edits are needed. */
export function AttachSessionDialog({ open, agent, initialTab = 'attach', onClose, onAttached }: Props) {
  const navigate = useNavigate()
  const canAttachTask = !agent.task_id
  const [tab, setTab] = useState<Mode>(canAttachTask ? initialTab : 'handoff')
  const [tasks, setTasks] = useState<TaskSummary[]>([])
  const [workspaces, setWorkspaces] = useState<Workspace[]>([])

  // Attach task fields
  const [taskMode, setTaskMode] = useState<'existing' | 'new'>('existing')
  const [selectedTaskId, setSelectedTaskId] = useState('')
  const [newTaskTitle, setNewTaskTitle] = useState('')
  const [newTaskProject, setNewTaskProject] = useState(agent.project_id || '')

  // Handoff fields
  const [handoffWorkspace, setHandoffWorkspace] = useState(agent.project_id || '')
  const [handoffTaskId, setHandoffTaskId] = useState('')
  const [handoffNewTitle, setHandoffNewTitle] = useState('')
  const [handoffMode, setHandoffMode] = useState<'assistant' | 'agent'>('assistant')
  const [handoffPrompt, setHandoffPrompt] = useState('')

  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open) return
    let active = true
    Promise.all([
      fetchTasks({ limit: 200 }),
      fetchWorkspaces(),
    ]).then(([t, w]) => {
      if (!active) return
      const openish = t.tasks.filter(x => x.status === 'draft' || x.status === 'open' || x.status === 'in_progress')
      setTasks(openish)
      setWorkspaces(w.workspaces)
      if (!handoffWorkspace && w.workspaces.length === 1) {
        setHandoffWorkspace(w.workspaces[0].id)
      }
    }).catch(() => {})
    return () => { active = false }
  }, [open]) // eslint-disable-line react-hooks/exhaustive-deps

  const attachableTasks = tasks.filter(t => !agent.project_id || !t.project || t.project === agent.project_id)
  const handoffTasks = tasks.filter(t => !handoffWorkspace || !t.project || t.project === handoffWorkspace)

  const handleAttach = async () => {
    setBusy(true); setError('')
    try {
      const res = await attachSession(agent.id, taskMode === 'existing'
        ? { task_id: selectedTaskId }
        : { create_title: newTaskTitle.trim(), project_id: newTaskProject })
      onAttached(res.agent)
      onClose()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not attach task')
    } finally {
      setBusy(false)
    }
  }

  const handleHandoff = async () => {
    if (!handoffWorkspace) return
    setBusy(true); setError('')
    try {
      const created = await handoffSession(agent.id, {
        project_id: handoffWorkspace,
        task_id: handoffTaskId || undefined,
        create_title: !handoffTaskId ? handoffNewTitle.trim() : '',
        mode: handoffMode,
        prompt: handoffPrompt.trim(),
      })
      onClose()
      navigate(`/agent/${created.id}`)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not start workspace session')
    } finally {
      setBusy(false)
    }
  }

  const isScratch = !agent.project_id || !agent.branch

  return (
    <Dialog open={open} onClose={onClose} width={520}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 14 }}>
        <div style={{ fontSize: 16, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)' }}>
          {tab === 'attach' ? 'Attach task metadata' : 'Continue in workspace session'}
        </div>
        <button type="button" onClick={onClose} aria-label="Close" style={{ fontSize: 14, color: 'var(--mut)', padding: '2px 6px' }}>✕</button>
      </div>

      {canAttachTask && (
        <div style={{ marginBottom: 14 }}>
          <Seg
            label="Attachment action"
            value={tab}
            onChange={v => { setTab(v); setError('') }}
            options={[
              { value: 'attach', label: 'Attach task' },
              { value: 'handoff', label: 'Start workspace session' },
            ]}
          />
        </div>
      )}

      {tab === 'attach' ? (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {isScratch && (
            <div style={{
              fontSize: 12, color: 'var(--ink2)', background: 'var(--card2)',
              border: 'var(--bw) solid var(--line)', borderRadius: 'var(--r-sm)', padding: '8px 10px',
            }}>
              Working directories and git worktrees are bound at session start. Attaching links task metadata to this scratch chat without changing its folder — use <strong>Start workspace session</strong> when you need repo edits.
            </div>
          )}

          <div style={{ display: 'flex', gap: 8 }}>
            <button
              type="button"
              className={taskMode === 'existing' ? 'btn-secondary btn-small' : 'btn-ghost btn-small'}
              onClick={() => { setTaskMode('existing'); setError('') }}
            >
              Existing task
            </button>
            <button
              type="button"
              className={taskMode === 'new' ? 'btn-secondary btn-small' : 'btn-ghost btn-small'}
              onClick={() => { setTaskMode('new'); setError('') }}
            >
              + New task
            </button>
          </div>

          {taskMode === 'existing' ? (
            <Field label="Task">
              <select
                aria-label="Task to attach"
                value={selectedTaskId}
                onChange={e => setSelectedTaskId(e.target.value)}
                style={inputStyle}
              >
                <option value="">Choose a task…</option>
                {attachableTasks.map(t => (
                  <option key={t.id} value={t.id}>
                    {t.title}{t.project ? ` (${t.project})` : ''}
                  </option>
                ))}
              </select>
            </Field>
          ) : (
            <>
              <Field label="Task title">
                <input
                  aria-label="New task title"
                  value={newTaskTitle}
                  onChange={e => setNewTaskTitle(e.target.value)}
                  placeholder="Describe the work to track…"
                  style={inputStyle}
                />
              </Field>
              {!agent.project_id && workspaces.length > 0 && (
                <Field label="Workspace (optional)">
                  <select
                    aria-label="Workspace for new task"
                    value={newTaskProject}
                    onChange={e => setNewTaskProject(e.target.value)}
                    style={inputStyle}
                  >
                    <option value="">No workspace</option>
                    {workspaces.map(w => <option key={w.id} value={w.id}>{w.name}</option>)}
                  </select>
                </Field>
              )}
            </>
          )}

          {error && <div role="alert" style={{ fontSize: 12.5, color: 'var(--err)' }}>{error}</div>}

          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 4 }}>
            <button type="button" onClick={onClose} className="btn-ghost btn-small">Cancel</button>
            <button
              type="button"
              className="btn-primary btn-small"
              onClick={handleAttach}
              disabled={busy || (taskMode === 'existing' ? !selectedTaskId : !newTaskTitle.trim())}
            >
              {busy ? 'Attaching…' : 'Attach task'}
            </button>
          </div>
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div style={{
            fontSize: 12, color: 'var(--ink2)', background: 'var(--card2)',
            border: 'var(--bw) solid var(--line)', borderRadius: 'var(--r-sm)', padding: '8px 10px',
          }}>
            Starts a new session bound to the workspace repository (with its own git worktree) and carries over recent messages from this conversation.
          </div>

          <Field label="Workspace">
            <select
              aria-label="Target workspace"
              value={handoffWorkspace}
              onChange={e => { setHandoffWorkspace(e.target.value); setHandoffTaskId('') }}
              style={inputStyle}
            >
              <option value="">Choose a workspace…</option>
              {workspaces.map(w => <option key={w.id} value={w.id}>{w.name}</option>)}
            </select>
          </Field>

          <Field label="Attach to existing task (optional)">
            <select
              aria-label="Handoff task"
              value={handoffTaskId}
              onChange={e => setHandoffTaskId(e.target.value)}
              style={inputStyle}
            >
              <option value="">No existing task</option>
              {handoffTasks.map(t => <option key={t.id} value={t.id}>{t.title}</option>)}
            </select>
          </Field>

          {!handoffTaskId && (
            <Field label="Or create a new task in that workspace (optional)">
              <input
                aria-label="Handoff new task title"
                value={handoffNewTitle}
                onChange={e => setHandoffNewTitle(e.target.value)}
                placeholder="Leave blank to start without a task"
                style={inputStyle}
              />
            </Field>
          )}

          <Field label="Additional instructions (optional)">
            <textarea
              aria-label="Additional instructions"
              rows={2}
              value={handoffPrompt}
              onChange={e => setHandoffPrompt(e.target.value)}
              placeholder="e.g. Implement the fix we discussed and run the tests."
              style={{ ...inputStyle, resize: 'vertical', fontFamily: 'inherit' }}
            />
          </Field>

          <Field label="Mode">
            <Seg
              label="Handoff mode"
              value={handoffMode}
              onChange={setHandoffMode}
              options={[
                { value: 'assistant', label: 'Guided' },
                { value: 'agent', label: 'Autonomous' },
              ]}
            />
          </Field>

          {error && <div role="alert" style={{ fontSize: 12.5, color: 'var(--err)' }}>{error}</div>}

          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 4 }}>
            <button type="button" onClick={onClose} className="btn-ghost btn-small">Cancel</button>
            <button
              type="button"
              className="btn-primary btn-small"
              onClick={handleHandoff}
              disabled={busy || !handoffWorkspace}
            >
              {busy ? 'Starting…' : 'Start workspace session →'}
            </button>
          </div>
        </div>
      )}
    </Dialog>
  )
}
