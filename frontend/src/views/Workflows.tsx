import { useCallback, useEffect, useState, type CSSProperties, type ReactNode } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import ConfirmDialog from '../components/ConfirmDialog'
import DeskLayout from '../components/DeskLayout'
import { Card, Dialog, Spinner, Toggle, inputStyle } from '../components/primitives'
import { ProviderChip } from '../components/ProviderChip'
import { KbPicker } from './Knowledge/KbPicker'
import {
  assignWorkflow, createWorkflow, deleteWorkflow, fetchRoutines, fetchSettings, fetchTasks, fetchWorkflow, fetchWorkflows, fetchWorkspaces, saveWorkflow, updateWorkspace,
  type ProviderInfo, type RoleInfo, type RoutineInfo, type StageActionsInfo, type StageGatesInfo, type StageInfo, type WorkflowInfo, type Workspace,
} from '../lib/api'

const EMPTY_GATES: StageGatesInfo = {
  require_criteria_met: false,
  require_deps_done: false,
  require_branch_up_to_date: false,
  require_clean_worktree: false,
  test_command: '',
  test_timeout_s: 120,
}

const EMPTY_ACTIONS: StageActionsInfo = {
  notify_lead: false,
  notify_message: '',
  shell_command: '',
  shell_timeout_s: 120,
  routine_id: '',
}

function stageGates(s: StageInfo): StageGatesInfo {
  return { ...EMPTY_GATES, ...(s.gates ?? {}) }
}

function stageActions(s: StageInfo): StageActionsInfo {
  return { ...EMPTY_ACTIONS, ...(s.on_enter ?? {}) }
}

function countStageGates(s: StageInfo): number {
  const g = stageGates(s)
  return Number(g.require_criteria_met) + Number(g.require_deps_done) + Number(g.require_branch_up_to_date)
    + Number(g.require_clean_worktree) + Number(Boolean(g.test_command.trim()))
}

function countStageActions(s: StageInfo): number {
  const a = stageActions(s)
  return Number(a.notify_lead) + Number(Boolean(a.shell_command.trim())) + Number(Boolean(a.routine_id.trim()))
}

const TRIGGERS: [string, string][] = [
  ['leaves_draft', 'Task leaves Draft'],
  ['is_started', 'Task is started'],
  ['enters_review', 'Task enters Review'],
  ['manual', 'Only when you start it'],
]

/** Workflows: how a task moves from idea to done, and which agents
 * step in on the way. Each workspace uses one. */
function Workflows() {
  const { id } = useParams<{ id?: string }>()
  return id ? <WorkflowEditor id={id} /> : <WorkflowList />
}

function WorkflowList() {
  const navigate = useNavigate()
  const [workflows, setWorkflows] = useState<WorkflowInfo[] | null>(null)
  const [workspaces, setWorkspaces] = useState<Workspace[]>([])
  const [error, setError] = useState('')
  const [naming, setNaming] = useState<{ copyFrom: string; name: string } | null>(null)
  const [taskProjects, setTaskProjects] = useState<string[]>([])
  const [finishDefault, setFinishDefault] = useState('')

  useEffect(() => {
    fetchWorkflows().then(d => setWorkflows(d.workflows)).catch(e => setError(String(e)))
    fetchWorkspaces().then(d => setWorkspaces(d.workspaces)).catch(() => {})
    fetchTasks({ limit: 500 }).then(d => setTaskProjects(d.tasks.map(t => t.project || ''))).catch(() => {})
    fetchSettings().then(s => setFinishDefault(s.finish.action)).catch(() => {})
  }, [])

  // What happens to approved work, from the workspaces using the workflow.
  const whenDone = (w: WorkflowInfo) => {
    const actions = new Set(w.used_by.map(id => workspaces.find(x => x.id === id)?.finish_action || finishDefault))
    if (actions.size === 0) actions.add(finishDefault)
    if (actions.size > 1) return 'Varies by workspace'
    return FINISH_LABELS[[...actions][0]] ?? '—'
  }

  const create = (copyFrom = '') => {
    const base = workflows?.find(w => w.id === copyFrom)
    setNaming({ copyFrom, name: base ? `${base.name} (copy)` : '' })
  }
  const confirmCreate = async () => {
    if (!naming?.name.trim()) return
    try {
      const w = await createWorkflow(naming.name.trim(), naming.copyFrom)
      navigate(`/workflows/${w.id}`)
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not create it') }
  }

  const nameOf = (wsId: string) => workspaces.find(w => w.id === wsId)?.name ?? wsId
  // A task follows its workspace's workflow; tasks with no workspace, or
  // a workspace with none set, follow the default.
  const tasksIn = (w: WorkflowInfo) => taskProjects.filter(p =>
    w.used_by.includes(p) || (w.is_default && !workflows?.some(o => o.used_by.includes(p)))).length

  return (
    <DeskLayout scale="full">
      <div style={{ display: 'flex', gap: 12, alignItems: 'flex-start', marginBottom: 16, flexWrap: 'wrap' }}>
        <div style={{ flex: 1, minWidth: 240 }}>
          <h1 style={headStyle(22)}>Workflows</h1>
          <div style={{ fontSize: 13, color: 'var(--mut)', marginTop: 2 }}>How a task moves from idea to done, and which agents step in on the way.</div>
        </div>
        <Btn kind="primary" onClick={() => create()}>＋ New workflow</Btn>
      </div>
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, marginBottom: 12 }}>{error}</div>}
      {!workflows ? <div style={{ display: 'flex', justifyContent: 'center', padding: 40 }}><Spinner /></div> : (
        <div className="workflow-grid">
          {workflows.map(w => {
            const on = w.roles.filter(r => r.enabled)
            return (
              <Card key={w.id} style={{ padding: 16, display: 'flex', flexDirection: 'column', gap: 12 }}>
                <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <h2 style={{ ...headStyle(16), overflowWrap: 'anywhere' }}>{w.name}</h2>
                    <div style={{ fontSize: 12, color: 'var(--mut)', fontFamily: 'var(--font-mono)', marginTop: 2 }}
                      title={w.used_by.length ? `Used by ${w.used_by.map(nameOf).join(', ')}` : undefined}>
                      {w.used_by.length} workspace{w.used_by.length === 1 ? '' : 's'} · {tasksIn(w)} task{tasksIn(w) === 1 ? '' : 's'}
                    </div>
                  </div>
                  {w.is_default && <Pill tone="acc">★ default</Pill>}
                </div>
                {w.description && <div style={{ fontSize: 13, color: 'var(--ink2)' }}>{w.description}</div>}
                <MiniPipeline stages={w.stages} />
                <div>
                  <CardRow label="Agents">
                    {w.roles.length ? w.roles.map(r => <Pill key={r.key} tone={r.enabled ? 'ok' : undefined}>{r.enabled ? '●' : '○'} {r.name}</Pill>)
                      : <span style={{ color: 'var(--mut)' }}>None; tasks wait for you</span>}
                  </CardRow>
                  <CardRow label="Review">
                    {on.some(r => r.trigger === 'enters_review') ? 'Reviewer agent, then you approve' : 'Manual review'}
                  </CardRow>
                  <CardRow label="Gates">
                    {(() => {
                      const totalGates = w.stages.reduce((n, s) => n + countStageGates(s), 0)
                      const totalActions = w.stages.reduce((n, s) => n + countStageActions(s), 0)
                      if (!totalGates && !totalActions) return <span style={{ color: 'var(--mut)' }}>Defaults only (Done criteria)</span>
                      return (
                        <span style={{ display: 'inline-flex', gap: 6, flexWrap: 'wrap' }}>
                          {totalGates > 0 && <Pill tone="acc">⚑ {totalGates} gate{totalGates === 1 ? '' : 's'}</Pill>}
                          {totalActions > 0 && <Pill tone="ok">⚡ {totalActions} on-enter action{totalActions === 1 ? '' : 's'}</Pill>}
                        </span>
                      )
                    })()}
                  </CardRow>
                  <CardRow label="When done">{whenDone(w)}</CardRow>
                  <CardRow label="Auto-pickup">
                    {(() => {
                      const activeWs = w.used_by
                        .map(wsId => workspaces.find(x => x.id === wsId))
                        .filter((ws): ws is Workspace => Boolean(ws && ws.auto_assign))
                      if (activeWs.length === 0) return <span style={{ color: 'var(--mut)' }}>Off (manual start)</span>
                      return (
                        <span style={{ display: 'inline-flex', gap: 6, flexWrap: 'wrap' }}>
                          {activeWs.map(ws => (
                            <Pill key={ws.id} tone="ok">⚡ {ws.name} · max {ws.max_concurrent}</Pill>
                          ))}
                        </span>
                      )
                    })()}
                  </CardRow>
                  <CardRow label="Used by" last>
                    {w.used_by.length ? w.used_by.map(nameOf).join(', ') : <span style={{ color: 'var(--mut)' }}>No workspace yet</span>}
                  </CardRow>
                </div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  <Btn onClick={() => navigate(`/workflows/${w.id}`)}>Edit</Btn>
                  <Btn kind="ghost" onClick={() => create(w.id)} style={{ color: 'var(--acc)' }}>Duplicate</Btn>
                </div>
              </Card>
            )
          })}
        </div>
      )}
      <Dialog open={!!naming} onClose={() => setNaming(null)} width={420}>
        <div style={{ ...headStyle(16), marginBottom: 4 }}>{naming?.copyFrom ? 'Duplicate workflow' : 'New workflow'}</div>
        <div style={{ fontSize: 13, color: 'var(--mut)', marginBottom: 12 }}>It starts as a copy of {naming?.copyFrom ? 'that workflow' : 'the default'}; change it on the next page.</div>
        <input autoFocus aria-label="New workflow name" value={naming?.name ?? ''} placeholder="e.g. Bug fix"
          onChange={e => setNaming(n => n && { ...n, name: e.target.value })}
          onKeyDown={e => { if (e.key === 'Enter') confirmCreate() }} style={{ ...inputStyle, minHeight: 44 }} />
        <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end', marginTop: 14 }}>
          <Btn kind="ghost" onClick={() => setNaming(null)}>Cancel</Btn>
          <Btn kind="primary" disabled={!naming?.name.trim()} onClick={confirmCreate}>Create</Btn>
        </div>
      </Dialog>
      <div style={{ fontSize: 12, color: 'var(--mut)', marginTop: 14 }}>
        Each workspace uses one workflow. Switching it never changes a task's status; a task whose status has no stage in the new workflow shows under "Not in this workflow" on the board.
      </div>
    </DeskLayout>
  )
}

function WorkflowEditor({ id }: { id: string }) {
  const navigate = useNavigate()
  const [orig, setOrig] = useState<WorkflowInfo | null>(null)
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [stages, setStages] = useState<StageInfo[]>([])
  const [roles, setRoles] = useState<RoleInfo[]>([])
  const [usedBy, setUsedBy] = useState<string[]>([])
  const [workspaces, setWorkspaces] = useState<Workspace[]>([])
  const [providers, setProviders] = useState<ProviderInfo[]>([])
  const [routines, setRoutines] = useState<RoutineInfo[]>([])
  const [selected, setSelected] = useState('review')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)

  const load = useCallback(async () => {
    try {
      const w = await fetchWorkflow(id)
      setOrig(w); setName(w.name); setDescription(w.description)
      setStages(w.stages); setRoles(w.roles); setUsedBy(w.used_by)
      setSelected(k => (w.stages.some(st => st.key === k) ? k : w.stages[0]?.key ?? ''))
    } catch (e) { setError(e instanceof Error ? e.message : 'Workflow not found') }
  }, [id])

  useEffect(() => {
    load()
    fetchWorkspaces().then(d => setWorkspaces(d.workspaces)).catch(() => {})
    fetchSettings().then(s => setProviders(s.providers)).catch(() => {})
    fetchRoutines().then(d => setRoutines(d.routines)).catch(() => {})
  }, [load])

  if (!orig) return <DeskLayout><div style={{ padding: 40, color: 'var(--mut)' }}>{error || <Spinner />}</div></DeskLayout>

  const dirty = name !== orig.name || description !== orig.description
    || JSON.stringify(stages) !== JSON.stringify(orig.stages) || JSON.stringify(roles) !== JSON.stringify(orig.roles)
    || JSON.stringify([...usedBy].sort()) !== JSON.stringify([...orig.used_by].sort())

  const setStage = (key: string, change: Partial<StageInfo>) => { setSaved(false); setStages(ss => ss.map(st => st.key === key ? { ...st, ...change } : st)) }
  const setStageGate = (key: string, change: Partial<StageGatesInfo>) => {
    setSaved(false)
    setStages(ss => ss.map(st => st.key === key ? { ...st, gates: { ...stageGates(st), ...change } } : st))
  }
  const setStageAction = (key: string, change: Partial<StageActionsInfo>) => {
    setSaved(false)
    setStages(ss => ss.map(st => st.key === key ? { ...st, on_enter: { ...stageActions(st), ...change } } : st))
  }
  const setRole = (key: string, change: Partial<RoleInfo>) => { setSaved(false); setRoles(rs => rs.map(r => r.key === key ? { ...r, ...change } : r)) }

  const save = async () => {
    setSaving(true); setError('')
    try {
      await saveWorkflow(id, { name, description, stages, roles })
      if (JSON.stringify([...usedBy].sort()) !== JSON.stringify([...orig.used_by].sort())) await assignWorkflow(id, usedBy)
      await load()
      setSaved(true)
    } catch (e) { setError(e instanceof Error ? e.message : 'Save failed') } finally { setSaving(false) }
  }

  const remove = async () => {
    setConfirmDelete(false)
    try { await deleteWorkflow(id); navigate('/workflows') } catch (e) { setError(e instanceof Error ? e.message : 'Delete failed') }
  }

  const duplicate = async () => {
    const w = await createWorkflow(`${orig.name} (copy)`, id)
    navigate(`/workflows/${w.id}`)
  }

  const nameOf = (wsId: string) => workspaces.find(w => w.id === wsId)?.name ?? wsId
  const patchWorkspaceAuto = async (wsId: string, patch: { auto_assign?: boolean; max_concurrent?: number }) => {
    setWorkspaces(prev => prev.map(w => w.id === wsId ? { ...w, ...patch } : w))
    try {
      await updateWorkspace(wsId, patch)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not update workspace capacity')
      fetchWorkspaces().then(d => setWorkspaces(d.workspaces)).catch(() => {})
    }
  }
  const stage = stages.find(st => st.key === selected) ?? stages[0]
  const trigger = stage ? TRIGGER_OF_STAGE[stage.key] : undefined
  const here = roles.filter(r => trigger && r.trigger === trigger)
  const addable = roles.filter(r => trigger && r.trigger !== trigger)
  const byHand = roles.filter(r => r.trigger === 'manual')

  return (
    <DeskLayout scale="full">
      <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start', marginBottom: 16, flexWrap: 'wrap' }}>
        <button onClick={() => navigate('/workflows')} className="btn-ghost" aria-label="Back to workflows" style={{ minHeight: 44 }}>← <span className="hide-phone">Workflows</span></button>
        <div style={{ flex: '1 1 280px', minWidth: 0 }}>
          <input aria-label="Workflow name" value={name} onChange={e => { setSaved(false); setName(e.target.value) }}
            style={{ ...inputStyle, ...headStyle(24), background: 'transparent', border: 'var(--bw) solid transparent', padding: '2px 6px', marginLeft: -6 }} />
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginTop: 2 }}>
            {orig.is_default && <Pill tone="acc">★ default</Pill>}
            <span style={{ fontSize: 12, color: 'var(--mut)', fontFamily: 'var(--font-mono)' }}>
              {usedBy.length ? `used by ${usedBy.map(nameOf).join(', ')}` : 'no workspace uses it yet'}
            </span>
          </div>
        </div>
        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', alignItems: 'center' }}>
          {saved && !dirty && <span role="status" style={{ fontSize: 13, color: 'var(--ok)', marginRight: 6 }}>✓ Saved</span>}
          <Btn kind="ghost" onClick={duplicate} style={{ color: 'var(--acc)' }}>Duplicate</Btn>
          {!orig.is_default && <Btn kind="ghost" onClick={() => setConfirmDelete(true)} style={{ color: 'var(--err)' }}>Delete</Btn>}
          <Btn kind="primary" disabled={!dirty || saving} onClick={save}>{saving ? 'Saving…' : 'Save'}</Btn>
        </div>
      </div>
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, marginBottom: 12 }}>{error}</div>}
      <ConfirmDialog open={confirmDelete} danger title="Delete this workflow?" confirmLabel="Delete"
        message={`"${orig.name}" goes. Workspaces using it go back to the default workflow; their tasks keep their status.`}
        onConfirm={remove} onCancel={() => setConfirmDelete(false)} />

      <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
        <Section title="Stages" foot="Pick a stage to set its rules. Each stage covers one or more task statuses.">
          <div className="stage-pipe" role="tablist" aria-label="Stages">
            {stages.map((st, i) => {
              const on = st.key === stage?.key
              const t = TRIGGER_OF_STAGE[st.key]
              const starters = roles.filter(r => t && r.trigger === t)
              return (
                <div key={st.key} style={{ display: 'contents' }}>
                  {i > 0 && <span aria-hidden="true" className="stage-arrow">→</span>}
                  <button role="tab" aria-selected={on} onClick={() => setSelected(st.key)}
                    style={{
                      width: 150, flex: 'none', alignSelf: 'stretch', display: 'flex', flexDirection: 'column', gap: 4, padding: '10px 12px', textAlign: 'left',
                      borderRadius: 'var(--r-sm)', minHeight: 88,
                      background: on ? 'var(--acc-soft)' : st.enabled ? 'var(--card2)' : 'var(--card)',
                      border: on ? 'calc(var(--bw) + 1px) solid var(--acc)' : `var(--bw) ${st.enabled ? 'solid' : 'dashed'} var(--line2)`,
                      // The stage's board colour along the top, as on the list.
                      boxShadow: st.enabled ? `inset 0 3px 0 ${STAGE_TINT[st.key]?.[1] ?? 'var(--line2)'}` : undefined,
                    }}>
                    <span style={{ display: 'flex', gap: 6, alignItems: 'baseline' }}>
                      <span style={{ flex: 1, minWidth: 0, fontWeight: 700, fontSize: 14, color: st.enabled ? 'var(--ink)' : 'var(--mut)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{st.label}</span>
                      {st.required ? <span style={{ fontSize: 11.5, color: 'var(--mut)' }}>required</span> : !st.enabled && <span style={{ fontSize: 11.5, color: 'var(--mut)' }}>off</span>}
                    </span>
                    <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11.5, color: 'var(--mut)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{st.statuses.join(', ')}</span>
                    {starters.map(r => (
                      <span key={r.key} style={{ fontSize: 11.5, fontWeight: 600, color: r.enabled ? 'var(--acc)' : 'var(--mut)' }}>◎ {r.name}{r.enabled ? ' starts' : ' · off'}</span>
                    ))}
                    {countStageGates(st) > 0 && (
                      <span style={{ fontSize: 11.5, fontWeight: 600, color: 'var(--warn-ink)' }}>⚑ {countStageGates(st)} gate{countStageGates(st) === 1 ? '' : 's'}</span>
                    )}
                    {countStageActions(st) > 0 && (
                      <span style={{ fontSize: 11.5, fontWeight: 600, color: 'var(--ok)' }}>⚡ {countStageActions(st)} action{countStageActions(st) === 1 ? '' : 's'}</span>
                    )}
                    {st.key === 'done' && <span style={{ fontSize: 11.5, fontWeight: 600, color: 'var(--warn-ink)' }}>⚑ you approve</span>}
                  </button>
                </div>
              )
            })}
          </div>
        </Section>

        {stage && (() => {
          const gates = stageGates(stage)
          const actions = stageActions(stage)
          const gateCount = countStageGates(stage)
          const actionCount = countStageActions(stage)
          return (
          <Section title={`${stage.label} stage`} badge="selected">
            <div className="stage-rules">
              <Panel title={`To enter ${stage.label}`} badge={gateCount > 0 ? `${gateCount} active` : 'open'}>
                {stage.key === 'done' ? (
                  <Check on locked label="Every acceptance criterion is marked met" sub="Always enforced for Done." />
                ) : (
                  <Check
                    on={gates.require_criteria_met}
                    onChange={v => setStageGate(stage.key, { require_criteria_met: v })}
                    label="Every acceptance criterion is marked met"
                  />
                )}
                {stage.key === 'in_progress' ? (
                  <Check on locked label="Everything it depends on is done" sub="Always enforced when starting a task." />
                ) : (
                  <Check
                    on={gates.require_deps_done}
                    onChange={v => setStageGate(stage.key, { require_deps_done: v })}
                    label="Everything it depends on is done"
                  />
                )}
                <Check
                  on={gates.require_branch_up_to_date}
                  onChange={v => setStageGate(stage.key, { require_branch_up_to_date: v })}
                  label="Branch is up to date with base branch"
                  sub="Requires HEAD to include the latest base branch commit (skipped on non-git workspaces)."
                />
                <Check
                  on={gates.require_clean_worktree}
                  onChange={v => setStageGate(stage.key, { require_clean_worktree: v })}
                  label="Working tree is clean"
                  sub="Refuses entry if uncommitted files remain in the task's worktree."
                />
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 92px', gap: 8, marginTop: 4 }}>
                  <Labeled label="Test / check command (optional)">
                    <input
                      aria-label={`Test command to enter ${stage.label}`}
                      value={gates.test_command}
                      onChange={e => setStageGate(stage.key, { test_command: e.target.value })}
                      placeholder="e.g. pytest -q"
                      style={{ ...inputStyle, minHeight: 38, fontFamily: 'var(--font-mono)', fontSize: 12.5 }}
                    />
                  </Labeled>
                  <Labeled label="Timeout (s)">
                    <input
                      aria-label={`Test timeout for ${stage.label}`}
                      type="number"
                      min={5}
                      max={3600}
                      value={gates.test_timeout_s}
                      onChange={e => setStageGate(stage.key, { test_timeout_s: Math.max(5, Number(e.target.value) || 120) })}
                      style={{ ...inputStyle, minHeight: 38 }}
                    />
                  </Labeled>
                </div>
                <div style={{ fontSize: 12, color: 'var(--mut)', marginTop: 2 }}>
                  Enforced strictly for agents; humans can force-move with an audit note if a gate fails.
                </div>
              </Panel>

              <Panel title={`When a task enters ${stage.label}`} badge={actionCount > 0 ? `${actionCount} action${actionCount === 1 ? '' : 's'}` : undefined}>
                {trigger ? (
                  <>
                    {here.length === 0 && <div style={{ fontSize: 12.5, color: 'var(--mut)' }}>No agent role auto-starts here.</div>}
                    {here.map(r => <RoleCard key={r.key} r={r} providers={providers} setRole={setRole} />)}
                    {addable.length > 0 && (
                      <select aria-label="Add an agent here" value="" onChange={e => e.target.value && setRole(e.target.value, { trigger, enabled: true })}
                        style={{ ...inputStyle, minHeight: 36, width: 'auto', alignSelf: 'flex-start', color: 'var(--acc)', fontWeight: 600, background: 'transparent', border: 'none' }}>
                        <option value="">＋ Add an agent role</option>
                        {addable.map(r => <option key={r.key} value={r.key}>{r.name}</option>)}
                      </select>
                    )}
                  </>
                ) : (
                  <div style={{ fontSize: 12.5, color: 'var(--mut)' }}>Agent roles auto-start on Leaving Draft, In progress, or Review.</div>
                )}

                <div style={{ borderTop: '1px solid var(--line)', paddingTop: 10, marginTop: 4, display: 'flex', flexDirection: 'column', gap: 10 }}>
                  <div className="section-label" style={{ margin: 0 }}>On-enter actions</div>

                  <Check
                    on={actions.notify_lead}
                    onChange={v => setStageAction(stage.key, { notify_lead: v })}
                    label="Notify Lead chat"
                    sub="Posts a workflow update to the workspace's Lead conversation."
                  />
                  {actions.notify_lead && (
                    <Labeled label="Notification note (optional)">
                      <input
                        aria-label={`Lead notification note for ${stage.label}`}
                        value={actions.notify_message}
                        onChange={e => setStageAction(stage.key, { notify_message: e.target.value })}
                        placeholder="e.g. Ready for human sign-off."
                        style={{ ...inputStyle, minHeight: 38, fontSize: 12.5 }}
                      />
                    </Labeled>
                  )}

                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 92px', gap: 8 }}>
                    <Labeled label="Run shell command (optional)">
                      <input
                        aria-label={`On-enter shell command for ${stage.label}`}
                        value={actions.shell_command}
                        onChange={e => setStageAction(stage.key, { shell_command: e.target.value })}
                        placeholder="e.g. npm run build"
                        style={{ ...inputStyle, minHeight: 38, fontFamily: 'var(--font-mono)', fontSize: 12.5 }}
                      />
                    </Labeled>
                    <Labeled label="Timeout (s)">
                      <input
                        aria-label={`On-enter shell timeout for ${stage.label}`}
                        type="number"
                        min={5}
                        max={3600}
                        value={actions.shell_timeout_s}
                        onChange={e => setStageAction(stage.key, { shell_timeout_s: Math.max(5, Number(e.target.value) || 120) })}
                        style={{ ...inputStyle, minHeight: 38 }}
                      />
                    </Labeled>
                  </div>

                  <Labeled label="Trigger scheduled routine (optional)">
                    <select
                      aria-label={`On-enter routine for ${stage.label}`}
                      value={actions.routine_id}
                      onChange={e => setStageAction(stage.key, { routine_id: e.target.value })}
                      style={{ ...inputStyle, minHeight: 38, fontSize: 12.5 }}
                    >
                      <option value="">None</option>
                      {routines.map(rt => (
                        <option key={rt.id} value={rt.id}>{rt.name}{rt.enabled ? '' : ' (paused)'}</option>
                      ))}
                    </select>
                  </Labeled>
                </div>
              </Panel>

              <Panel title={`Moving on from ${stage.label}`}>
                {MOVES[stage.key]?.map(([to, who, why]) => (
                  <div key={to} style={{ display: 'flex', gap: 10, alignItems: 'flex-start', padding: '4px 0' }}>
                    <span aria-hidden="true" style={{ color: 'var(--mut)', fontSize: 13, lineHeight: '20px' }}>→</span>
                    <div>
                      <div style={{ fontSize: 13.5, color: 'var(--ink)' }}>{to}: {who}</div>
                      {why && <div style={{ fontSize: 12, color: 'var(--mut)' }}>{why}</div>}
                    </div>
                  </div>
                )) ?? <div style={{ fontSize: 13, color: 'var(--mut)' }}>Any stage, by an agent or you.</div>}
              </Panel>

              <Panel title="Stage">
                <Labeled label="Name">
                  <input aria-label={`Stage ${stage.key} name`} value={stage.label} onChange={e => setStage(stage.key, { label: e.target.value })} style={{ ...inputStyle, minHeight: 44 }} />
                </Labeled>
                <Labeled label="Statuses">
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    {stage.statuses.map(x => <span key={x} style={{ fontFamily: 'var(--font-mono)', fontSize: 12.5, padding: '6px 10px', borderRadius: 'var(--r-sm)', background: 'var(--card2)', border: 'var(--bw) solid var(--line2)', color: 'var(--ink)' }}>{x}</span>)}
                  </div>
                </Labeled>
                <label style={{ display: 'flex', gap: 10, alignItems: 'center', minHeight: 44, fontSize: 13.5, color: 'var(--ink)' }}>
                  <Toggle checked={stage.enabled} disabled={stage.required} onChange={on => setStage(stage.key, { enabled: on })} label={`${stage.label} on the board`} />
                  {stage.required ? 'Always on: every workflow has it' : stage.enabled ? 'On the board' : 'Hidden from the board (tasks keep their status)'}
                </label>
              </Panel>
            </div>
          </Section>
          )
        })()}

        {byHand.length > 0 && (
          <Section title="Agents you start by hand" sub="These never start on their own. Change “Starts when” to tie one to a stage.">
            <div className="role-grid">
              {byHand.map(r => <RoleCard key={r.key} r={r} providers={providers} setRole={setRole} />)}
            </div>
          </Section>
        )}

        <Section title="About and workspaces" sub={orig.is_default ? 'Workspaces not set to another workflow use this one. Configure auto-pickup and agent capacity per workspace below.' : 'Untick a workspace to send it back to the default workflow. Configure auto-pickup and capacity per workspace below.'}>
          <textarea aria-label="Workflow description" value={description} rows={2} placeholder="What this workflow is for"
            onChange={e => { setSaved(false); setDescription(e.target.value) }} style={{ ...inputStyle, resize: 'vertical', marginBottom: 10 }} />
          {workspaces.length === 0 ? <span style={{ fontSize: 13, color: 'var(--mut)' }}>No workspaces yet.</span> : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              {workspaces.map(ws => {
                const checked = usedBy.includes(ws.id)
                const locked = orig.is_default && checked
                return (
                  <div key={ws.id} style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap', minHeight: 46, padding: '6px 10px', borderRadius: 'var(--r-sm)', background: 'var(--card2)', border: 'var(--bw) solid var(--line)' }}>
                    <label style={{ display: 'flex', gap: 10, alignItems: 'center', flex: '1 1 200px', fontSize: 13.5, color: 'var(--ink)', cursor: locked ? 'default' : 'pointer' }}>
                      <input type="checkbox" checked={checked} disabled={locked}
                        onChange={e => { setSaved(false); setUsedBy(u => e.target.checked ? [...u, ws.id] : u.filter(x => x !== ws.id)) }}
                        style={{ width: 18, height: 18 }} />
                      <span style={{ fontWeight: 600 }}>{ws.name}</span>
                      {locked && <span style={{ fontSize: 11.5, color: 'var(--mut)' }}>(default)</span>}
                    </label>
                    <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
                      <label style={{ display: 'inline-flex', gap: 6, alignItems: 'center', fontSize: 12.5, color: ws.auto_assign ? 'var(--ok)' : 'var(--mut)', cursor: 'pointer' }}>
                        <Toggle
                          checked={ws.auto_assign}
                          onChange={on => patchWorkspaceAuto(ws.id, { auto_assign: on })}
                          label={`Auto-pickup for ${ws.name}`}
                        />
                        <span>{ws.auto_assign ? '⚡ Auto-pickup on' : 'Auto-pickup off'}</span>
                      </label>
                      <label style={{ display: 'inline-flex', gap: 6, alignItems: 'center', fontSize: 12, color: 'var(--mut)', opacity: ws.auto_assign ? 1 : 0.55 }}>
                        <span>Max agents</span>
                        <input
                          aria-label={`Max concurrent agents for ${ws.name}`}
                          type="number"
                          min={1}
                          max={20}
                          value={ws.max_concurrent}
                          onChange={e => patchWorkspaceAuto(ws.id, { max_concurrent: Math.max(1, Math.min(20, Number(e.target.value) || 1)) })}
                          style={{ ...inputStyle, width: 62, minHeight: 32, padding: '4px 6px', textAlign: 'center', fontFamily: 'var(--font-mono)', fontSize: 12.5 }}
                        />
                      </label>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </Section>
      </div>
    </DeskLayout>
  )
}

/** One agent tied to a stage: on/off, its provider, and (folded away)
 * when it starts, a model id and its prompt. */
function RoleCard({ r, providers, setRole }: { r: RoleInfo; providers: ProviderInfo[]; setRole: (key: string, change: Partial<RoleInfo>) => void }) {
  const [open, setOpen] = useState(false)
  const prov = providers.find(p => p.name === r.provider) ?? providers.find(p => p.is_default)
  return (
    <div style={{ padding: 12, borderRadius: 'var(--r-sm)', background: 'var(--card2)', display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
        <div style={{ flex: '1 1 160px', minWidth: 0 }}>
          <div style={{ fontSize: 14, color: 'var(--ink)', fontWeight: 600 }}><span aria-hidden="true" style={{ color: 'var(--acc)', marginRight: 6 }}>{r.icon}</span>Start the {r.name}</div>
          <div style={{ fontSize: 12, color: 'var(--mut)' }}>{r.advisory ? "Read-only, shares the builder's branch" : 'Works on its own branch'}</div>
        </div>
        {prov && <ProviderChip name={prov.name} isDefault={prov.is_default} />}
        <Toggle checked={r.enabled} onChange={on => setRole(r.key, { enabled: on })} label={`Start the ${r.name}`} />
      </div>
      <button onClick={() => setOpen(o => !o)} aria-expanded={open} aria-label={`${r.name} settings`} style={{ alignSelf: 'flex-start', minHeight: 32, fontSize: 12.5, fontWeight: 600, color: 'var(--acc)' }}>
        {open ? '▾ Settings' : '▸ Settings'}
      </button>
      {open && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div style={{ fontSize: 12.5, color: 'var(--ink2)' }}>{r.description}</div>
          <Labeled label="Starts when">
            <select aria-label={`${r.name} starts when`} value={r.trigger} onChange={e => setRole(r.key, { trigger: e.target.value })} style={{ ...inputStyle, minHeight: 40 }}>
              {TRIGGERS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
          </Labeled>
          <Labeled label="Model">
            <select aria-label={`${r.name} provider`} value={r.provider} onChange={e => setRole(r.key, { provider: e.target.value })} style={{ ...inputStyle, minHeight: 40 }}>
              <option value="">Workspace / global default</option>
              {providers.map(p => <option key={p.name} value={p.name}>{p.name}{p.model ? ` · ${p.model}` : ''}</option>)}
            </select>
          </Labeled>
          <Labeled label="Model id (optional)">
            <input aria-label={`${r.name} model`} value={r.model} placeholder="the profile's own model"
              onChange={e => setRole(r.key, { model: e.target.value })} style={{ ...inputStyle, minHeight: 40, fontFamily: 'var(--font-mono)' }} />
          </Labeled>
          {r.advisory && r.tools.length > 0 && (
            <div style={{ fontSize: 12, fontFamily: 'var(--font-mono)', color: 'var(--mut)', overflowWrap: 'anywhere' }}>tools: {r.tools.join(', ')}</div>
          )}
          <Labeled label="Prompt">
            <textarea aria-label={`${r.name} prompt`} value={r.prompt} rows={5} onChange={e => setRole(r.key, { prompt: e.target.value })} style={{ ...inputStyle, resize: 'vertical' }} />
          </Labeled>
          <Labeled label="Knowledge bases">
            <KbPicker target={{ kind: 'role', role: r.key }} />
          </Labeled>
        </div>
      )}
    </div>
  )
}

function Panel({ title, badge, children }: { title: string; badge?: string; children: ReactNode }) {
  return (
    <div style={{ padding: 14, borderRadius: 'var(--r-sm)', border: 'var(--bw) solid var(--line2)', display: 'flex', flexDirection: 'column', gap: 8, minWidth: 0 }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <span className="section-label" style={{ flex: 1 }}>{title}</span>
        {badge && <Pill>{badge}</Pill>}
      </div>
      {children}
    </div>
  )
}

function Check({ on, locked, onChange, label, sub }: { on: boolean; locked?: boolean; onChange?: (checked: boolean) => void; label: string; sub?: string }) {
  return (
    <label style={{ display: 'flex', gap: 10, alignItems: 'flex-start', minHeight: 34, opacity: locked && !on ? 0.6 : 1, cursor: locked ? 'default' : 'pointer' }}>
      <input
        type="checkbox"
        checked={on}
        disabled={locked}
        onChange={e => onChange?.(e.target.checked)}
        style={{ width: 17, height: 17, marginTop: 2, accentColor: 'var(--acc)', cursor: locked ? 'default' : 'pointer' }}
      />
      <span>
        <span style={{ display: 'block', fontSize: 13, color: 'var(--ink)' }}>{label}</span>
        {sub && <span style={{ display: 'block', fontSize: 11.5, color: 'var(--mut)', lineHeight: 1.4 }}>{sub}</span>}
      </span>
    </label>
  )
}

// Who may move a task on from each stage. Facts about the app, shown so
// the rules are visible; not settings.
const MOVES: Record<string, [string, string, string?][]> = {
  draft: [['Open', 'agent or you']],
  open: [['In progress', 'agent or you', 'Starting an agent moves it here, or auto-pickup pulls tasks marked “Good to go” up to workspace capacity.']],
  in_progress: [['Review', 'agent or you', 'An agent sends it here when it thinks the criteria are met.'], ['Blocked', 'automatic', 'While an agent waits on your answer.']],
  review: [
    ['Done', 'only you', "Agents can't approve their own work. This is enforced, not a setting."],
    ['In progress', 'agent or you', '“Request changes” sends your notes back to the agent.'],
    ['Abandoned', 'only you'],
  ],
  done: [['Nothing', 'Done is the end', 'Reopen a task by moving it back by hand.']],
}

const TRIGGER_OF_STAGE: Record<string, string> = { draft: 'leaves_draft', in_progress: 'is_started', review: 'enters_review' }

const headStyle = (size: number): CSSProperties => ({ fontSize: size, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', color: 'var(--ink)' })

// The list's stage pills take the board's status colours.
const STAGE_TINT: Record<string, [string, string]> = {
  open: ['var(--acc-soft)', 'var(--acc)'],
  in_progress: ['var(--acc-soft)', 'var(--acc)'],
  review: ['var(--warn-soft)', 'var(--warn-ink)'],
  done: ['var(--ok-soft)', 'var(--ok)'],
}
const FINISH_LABELS: Record<string, string> = { merge: 'Merge into the base branch', pull_request: 'Open a pull request', none: 'Leave the branch' }

function MiniPipeline({ stages }: { stages: StageInfo[] }) {
  const on = stages.filter(s => s.enabled)
  return (
    <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', alignItems: 'center', fontSize: 12 }}>
      {on.map((s, i) => (
        <span key={s.key} style={{ display: 'inline-flex', gap: 4, alignItems: 'center' }}>
          {i > 0 && <span aria-hidden="true" style={{ color: 'var(--mut)' }}>›</span>}
          <span style={{ padding: '2px 8px', borderRadius: 'var(--r-xs)', background: STAGE_TINT[s.key]?.[0] ?? 'var(--card2)', color: STAGE_TINT[s.key]?.[1] ?? 'var(--ink2)', fontWeight: 600 }}>{s.label}</span>
        </span>
      ))}
    </div>
  )
}

function Section({ title, sub, foot, badge, children }: { title: string; sub?: string; foot?: string; badge?: string; children: ReactNode }) {
  return (
    <Card style={{ padding: 16 }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <h2 style={{ ...headStyle(16), flex: 1 }}>{title}</h2>
        {badge && <Pill tone="acc">{badge}</Pill>}
      </div>
      {sub ? <div style={{ fontSize: 13, color: 'var(--mut)', margin: '2px 0 12px' }}>{sub}</div> : <div style={{ height: 10 }} />}
      {children}
      {foot && <div style={{ fontSize: 12, color: 'var(--mut)', marginTop: 10 }}>{foot}</div>}
    </Card>
  )
}

function Labeled({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
      <span style={{ fontSize: 11, fontWeight: 700, letterSpacing: '.06em', textTransform: 'uppercase', color: 'var(--mut)' }}>{label}</span>
      {children}
    </div>
  )
}

function Pill({ tone, children }: { tone?: 'acc' | 'ok'; children: ReactNode }) {
  return (
    <span style={{ fontSize: 11.5, fontWeight: 600, padding: '2px 8px', borderRadius: 99, whiteSpace: 'nowrap',
      color: tone === 'acc' ? 'var(--acc)' : tone === 'ok' ? 'var(--ok)' : 'var(--mut)',
      background: tone === 'acc' ? 'var(--acc-soft)' : tone === 'ok' ? 'var(--ok-soft)' : 'var(--card2)' }}>{children}</span>
  )
}

function Btn({ kind, children, onClick, disabled, style }: { kind?: 'primary' | 'ghost'; children: ReactNode; onClick: () => void; disabled?: boolean; style?: CSSProperties }) {
  const primary = kind === 'primary', ghost = kind === 'ghost'
  return (
    <button onClick={onClick} disabled={disabled}
      style={{
        minHeight: 44, padding: '0 16px', borderRadius: 'var(--r-sm)', fontSize: 13.5, fontWeight: 600,
        background: primary ? 'var(--acc)' : ghost ? 'transparent' : 'var(--card2)',
        color: primary ? 'var(--acc-ink)' : 'var(--ink)',
        border: primary || ghost ? 'none' : 'var(--bw) solid var(--line2)',
        opacity: disabled ? 0.55 : 1, cursor: disabled ? 'not-allowed' : 'pointer', ...style,
      }}>
      {children}
    </button>
  )
}

export default Workflows

function CardRow({ label, children, last }: { label: string; children: ReactNode; last?: boolean }) {
  return (
    <div style={{ display: 'flex', gap: 12, alignItems: 'center', minHeight: 40, padding: '4px 0', borderBottom: last ? undefined : '1px solid var(--line)', fontSize: 13 }}>
      <span style={{ width: 88, flex: 'none', color: 'var(--mut)' }}>{label}</span>
      <span style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', color: 'var(--ink)', minWidth: 0 }}>{children}</span>
    </div>
  )
}
