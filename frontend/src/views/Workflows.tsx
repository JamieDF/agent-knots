import { useCallback, useEffect, useState, type CSSProperties, type ReactNode } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import ConfirmDialog from '../components/ConfirmDialog'
import DeskLayout from '../components/DeskLayout'
import { Card, Dialog, Spinner, Toggle, inputStyle } from '../components/primitives'
import {
  assignWorkflow, createWorkflow, deleteWorkflow, fetchSettings, fetchTasks, fetchWorkflow, fetchWorkflows, fetchWorkspaces, saveWorkflow,
  type ProviderInfo, type RoleInfo, type StageInfo, type WorkflowInfo, type Workspace,
} from '../lib/api'

const TRIGGERS: [string, string][] = [
  ['leaves_draft', 'Task leaves Draft'],
  ['is_started', 'Task is started'],
  ['enters_review', 'Task enters Review'],
  ['manual', 'Only when you start it'],
]
const triggerLabel = (t: string) => TRIGGERS.find(x => x[0] === t)?.[1] ?? t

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

  useEffect(() => {
    fetchWorkflows().then(d => setWorkflows(d.workflows)).catch(e => setError(String(e)))
    fetchWorkspaces().then(d => setWorkspaces(d.workspaces)).catch(() => {})
    fetchTasks({ limit: 500 }).then(d => setTaskProjects(d.tasks.map(t => t.project || ''))).catch(() => {})
  }, [])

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
    <DeskLayout scale="wide">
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
                    {on.some(r => r.trigger === 'enters_review') ? 'Reviewer agent, then you approve' : 'You review'}
                  </CardRow>
                  <CardRow label="Used by" last>
                    {w.used_by.length ? w.used_by.map(nameOf).join(', ') : <span style={{ color: 'var(--mut)' }}>No workspace yet</span>}
                  </CardRow>
                </div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  <Btn onClick={() => navigate(`/workflows/${w.id}`)}>Edit</Btn>
                  <Btn kind="ghost" onClick={() => create(w.id)}>Duplicate</Btn>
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
  const [openPrompt, setOpenPrompt] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)

  const load = useCallback(async () => {
    try {
      const w = await fetchWorkflow(id)
      setOrig(w); setName(w.name); setDescription(w.description)
      setStages(w.stages); setRoles(w.roles); setUsedBy(w.used_by)
    } catch (e) { setError(e instanceof Error ? e.message : 'Workflow not found') }
  }, [id])

  useEffect(() => {
    load()
    fetchWorkspaces().then(d => setWorkspaces(d.workspaces)).catch(() => {})
    fetchSettings().then(s => setProviders(s.providers)).catch(() => {})
  }, [load])

  if (!orig) return <DeskLayout><div style={{ padding: 40, color: 'var(--mut)' }}>{error || <Spinner />}</div></DeskLayout>

  const dirty = name !== orig.name || description !== orig.description
    || JSON.stringify(stages) !== JSON.stringify(orig.stages) || JSON.stringify(roles) !== JSON.stringify(orig.roles)
    || JSON.stringify([...usedBy].sort()) !== JSON.stringify([...orig.used_by].sort())

  const setStage = (key: string, change: Partial<StageInfo>) => { setSaved(false); setStages(ss => ss.map(s => s.key === key ? { ...s, ...change } : s)) }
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

  return (
    <DeskLayout scale="wide">
      <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start', marginBottom: 16, flexWrap: 'wrap' }}>
        <button onClick={() => navigate('/workflows')} aria-label="Back to workflows" style={{ minWidth: 44, minHeight: 44, borderRadius: 'var(--r-sm)', color: 'var(--ink2)', fontSize: 18 }}>←</button>
        <div style={{ flex: '1 1 280px', minWidth: 0 }}>
          <input aria-label="Workflow name" value={name} onChange={e => { setSaved(false); setName(e.target.value) }}
            style={{ ...inputStyle, ...headStyle(20), background: 'transparent', border: 'var(--bw) solid transparent', padding: '4px 6px', marginLeft: -6 }} />
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginTop: 4 }}>
            {orig.is_default && <Pill tone="acc">★ default</Pill>}
            <span style={{ fontSize: 12, color: 'var(--mut)', fontFamily: 'var(--font-mono)' }}>{orig.id}</span>
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          {saved && !dirty && <span role="status" style={{ fontSize: 13, color: 'var(--ok)' }}>✓ Saved</span>}
          <Btn kind="ghost" onClick={duplicate}>Duplicate</Btn>
          {!orig.is_default && <Btn kind="ghost" onClick={() => setConfirmDelete(true)} style={{ color: 'var(--err)' }}>Delete</Btn>}
          <Btn kind="primary" disabled={!dirty || saving} onClick={save}>{saving ? 'Saving…' : 'Save'}</Btn>
        </div>
      </div>
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, marginBottom: 12 }}>{error}</div>}
      <ConfirmDialog open={confirmDelete} danger title="Delete this workflow?" confirmLabel="Delete"
        message={`"${orig.name}" goes. Workspaces using it go back to the default workflow; their tasks keep their status.`}
        onConfirm={remove} onCancel={() => setConfirmDelete(false)} />

      <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
        <Section title="About">
          <textarea aria-label="Workflow description" value={description} rows={2} placeholder="What this workflow is for"
            onChange={e => { setSaved(false); setDescription(e.target.value) }} style={{ ...inputStyle, resize: 'vertical' }} />
        </Section>

        <Section title="Stages" sub="The board's columns, in order. Each covers one or more task statuses. Turning one off hides it from the board; tasks keep their status.">
          <div className="stage-pipe">
            {stages.map((s, i) => (
              <div key={s.key} style={{ display: 'contents' }}>
                {i > 0 && <span aria-hidden="true" className="stage-arrow">→</span>}
                <div style={{
                  width: 170, flex: 'none', display: 'flex', flexDirection: 'column', gap: 6, padding: '10px 12px',
                  borderRadius: 'var(--r-sm)', background: s.enabled ? 'var(--card2)' : 'var(--card)',
                  border: `var(--bw) ${s.enabled ? 'solid' : 'dashed'} var(--line2)`,
                }}>
                  <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                    <input aria-label={`Stage ${s.key} name`} value={s.label} onChange={e => setStage(s.key, { label: e.target.value })}
                      style={{ ...inputStyle, padding: '4px 6px', fontWeight: 700, background: 'transparent', border: 'none', minWidth: 0 }} />
                    <Toggle checked={s.enabled} disabled={s.required} onChange={on => setStage(s.key, { enabled: on })} />
                  </div>
                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11.5, color: 'var(--mut)' }}>{s.statuses.join(', ')}</span>
                  {s.required
                    ? <span style={{ fontSize: 11.5, color: 'var(--mut)' }}>required</span>
                    : !s.enabled && <span style={{ fontSize: 11.5, color: 'var(--mut)' }}>off</span>}
                  {roles.filter(r => r.enabled && STAGE_OF_TRIGGER[r.trigger] === s.key).map(r => (
                    <span key={r.key} style={{ fontSize: 11.5, fontWeight: 600, color: 'var(--acc)' }}>◎ {r.name} starts</span>
                  ))}
                  {s.key === 'done' && <span style={{ fontSize: 11.5, fontWeight: 600, color: 'var(--warn-ink)' }}>⚑ all criteria met · you approve</span>}
                </div>
              </div>
            ))}
          </div>
          <div style={{ fontSize: 12, color: 'var(--mut)', marginTop: 8 }}>Moving a task to Done always needs every acceptance criterion met, and only you can do it. That isn't a setting.</div>
        </Section>

        <Section title="Agents in this workflow" sub="Agents that start on their own when a task reaches a point in the workflow. Off by default, so new tasks don't start agents you didn't ask for.">
          <div className="role-grid">
            {roles.map(r => (
              <div key={r.key} style={{ padding: 14, borderRadius: 'var(--r-sm)', border: 'var(--bw) solid var(--line2)', background: 'var(--card)', display: 'flex', flexDirection: 'column', gap: 10 }}>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                  <span aria-hidden="true" style={{ color: 'var(--acc)' }}>{r.icon}</span>
                  <span style={{ ...headStyle(15), flex: 1 }}>{r.name}</span>
                  <Toggle checked={r.enabled} onChange={on => setRole(r.key, { enabled: on })} />
                </div>
                <div style={{ fontSize: 12.5, color: 'var(--mut)' }}>{r.description}</div>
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
                <div style={{ fontSize: 12.5, color: 'var(--ink2)' }}>
                  <span style={{ color: 'var(--mut)' }}>Branch: </span>{r.advisory ? "shares the builder's, read-only" : 'its own'}
                </div>
                {r.advisory && r.tools.length > 0 && (
                  <div style={{ fontSize: 12, fontFamily: 'var(--font-mono)', color: 'var(--mut)', overflowWrap: 'anywhere' }}>tools: {r.tools.join(', ')}</div>
                )}
                <button onClick={() => setOpenPrompt(openPrompt === r.key ? null : r.key)} aria-expanded={openPrompt === r.key}
                  style={{ alignSelf: 'flex-start', minHeight: 36, fontSize: 12.5, fontWeight: 600, color: 'var(--acc)' }}>
                  {openPrompt === r.key ? '▾ Prompt' : '▸ Edit prompt'}
                </button>
                {openPrompt === r.key && (
                  <textarea aria-label={`${r.name} prompt`} value={r.prompt} rows={5} onChange={e => setRole(r.key, { prompt: e.target.value })} style={{ ...inputStyle, resize: 'vertical' }} />
                )}
                <div style={{ fontSize: 12, color: 'var(--mut)' }}>{r.enabled ? `Starts: ${triggerLabel(r.trigger).toLowerCase()}` : 'Off'}</div>
              </div>
            ))}
          </div>
        </Section>

        <Section title="Workspaces using this workflow" sub={orig.is_default ? 'Workspaces not set to another workflow use this one.' : 'Untick one to send it back to the default workflow.'}>
          {workspaces.length === 0 ? <span style={{ fontSize: 13, color: 'var(--mut)' }}>No workspaces yet.</span> : (
            <div style={{ display: 'flex', flexDirection: 'column' }}>
              {workspaces.map(ws => {
                const checked = usedBy.includes(ws.id)
                const locked = orig.is_default && checked
                return (
                  <label key={ws.id} style={{ display: 'flex', gap: 10, alignItems: 'center', minHeight: 44, fontSize: 13.5, color: 'var(--ink)', cursor: locked ? 'default' : 'pointer' }}>
                    <input type="checkbox" checked={checked} disabled={locked}
                      onChange={e => { setSaved(false); setUsedBy(u => e.target.checked ? [...u, ws.id] : u.filter(x => x !== ws.id)) }}
                      style={{ width: 18, height: 18 }} />
                    <span>{ws.name}</span>
                    {locked && <span style={{ fontSize: 12, color: 'var(--mut)' }}>(pick another workflow for it to move it)</span>}
                  </label>
                )
              })}
            </div>
          )}
        </Section>
      </div>
    </DeskLayout>
  )
}

const STAGE_OF_TRIGGER: Record<string, string> = { is_started: 'in_progress', enters_review: 'review', leaves_draft: 'draft' }

const headStyle = (size: number): CSSProperties => ({ fontSize: size, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', color: 'var(--ink)' })

function MiniPipeline({ stages }: { stages: StageInfo[] }) {
  const on = stages.filter(s => s.enabled)
  return (
    <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', alignItems: 'center', fontSize: 12 }}>
      {on.map((s, i) => (
        <span key={s.key} style={{ display: 'inline-flex', gap: 4, alignItems: 'center' }}>
          {i > 0 && <span aria-hidden="true" style={{ color: 'var(--mut)' }}>→</span>}
          <span style={{ padding: '2px 8px', borderRadius: 'var(--r-xs)', background: 'var(--card2)', color: 'var(--ink2)', fontWeight: 600 }}>{s.label}</span>
        </span>
      ))}
    </div>
  )
}

function Section({ title, sub, children }: { title: string; sub?: string; children: ReactNode }) {
  return (
    <Card style={{ padding: 16 }}>
      <h2 style={headStyle(15)}>{title}</h2>
      {sub ? <div style={{ fontSize: 13, color: 'var(--mut)', margin: '2px 0 12px' }}>{sub}</div> : <div style={{ height: 10 }} />}
      {children}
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
      <span style={{ width: 70, flex: 'none', color: 'var(--mut)' }}>{label}</span>
      <span style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', color: 'var(--ink)', minWidth: 0 }}>{children}</span>
    </div>
  )
}
