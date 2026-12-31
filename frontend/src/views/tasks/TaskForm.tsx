import { useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import DeskLayout from '../../components/DeskLayout'
import Markdown from '../../components/Markdown'
import { Card, Spinner, inputStyle } from '../../components/primitives'
import {
  createSession, createTask, draftTask, fetchTask, fetchTaskAgents, fetchTasks, fetchWorkflows, fetchWorkspaces, updateTask,
  type AgentInfo, type TaskDetail, type TaskSummary, type WorkflowInfo, type Workspace,
} from '../../lib/api'
import { useWorkspaceScope } from '../../lib/workspaceContext'
import { shortTaskId } from '../../lib/format'
import TaskHeader from './TaskHeader'

/** One criterion row. `orig` is its text when the page opened (null for
 * a row you added), so edit mode can mark new / edited / removed. */
interface Row { key: number; text: string; orig: string | null; removed: boolean }

let nextKey = 1
const rowsFrom = (items: string[]): Row[] => items.map(text => ({ key: nextKey++, text, orig: text, removed: false }))

const PRIORITIES = ['low', 'medium', 'high', 'urgent']
const REVIEW: [string, string, string][] = [
  ['manual', 'Manual', 'You approve before Done.'],
  ['auto', 'Auto', 'Done once every criterion is met.'],
  ['none', 'None', 'No review step.'],
]

/** New task (/tasks/new) and edit mode (/tasks/:id/edit). Usually the
 * lead makes tasks from chat; this is the manual way. In edit mode the
 * page marks what you've changed, and an agent working the task is told
 * about it on its next turn. */
function TaskForm() {
  const { id } = useParams<{ id?: string }>()
  const isEdit = !!id
  const navigate = useNavigate()
  const { workspace: scope } = useWorkspaceScope()

  const [task, setTask] = useState<TaskDetail | null>(null)
  const [agents, setAgents] = useState<AgentInfo[]>([])
  const [loading, setLoading] = useState(isEdit)
  const [workspaces, setWorkspaces] = useState<Workspace[]>([])
  const [workflows, setWorkflows] = useState<WorkflowInfo[]>([])
  useEffect(() => { fetchWorkflows().then(d => setWorkflows(d.workflows)).catch(() => {}) }, [])
  const [candidates, setCandidates] = useState<TaskSummary[]>([])

  const [title, setTitle] = useState('')
  const [project, setProject] = useState(scope || '')
  const [description, setDescription] = useState('')
  const [preview, setPreview] = useState(false)
  const [criteria, setCriteria] = useState<Row[]>([])
  const [outOfScope, setOutOfScope] = useState<string[]>([])
  const [credentials, setCredentials] = useState<string[]>([])
  const [priority, setPriority] = useState('medium')
  const [review, setReview] = useState('manual')
  const [autoDispatch, setAutoDispatch] = useState(false)
  const [tags, setTags] = useState<string[]>([])
  const [deps, setDeps] = useState<string[]>([])
  const [steps, setSteps] = useState<string[]>([])
  const [parent, setParent] = useState('')
  const [dragKey, setDragKey] = useState<number | null>(null)
  const [ask, setAsk] = useState('')
  const [drafting, setDrafting] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const seeded = useRef(false)
  const projectTouched = useRef(false)

  useEffect(() => {
    fetchWorkspaces().then(d => {
      setWorkspaces(d.workspaces)
      if (!isEdit && !scope && !projectTouched.current && d.workspaces.length === 1) {
        setProject(d.workspaces[0].id)
      }
    }).catch(() => {})
    fetchTasks({ limit: 200 }).then(d => setCandidates(d.tasks)).catch(() => {})
    if (!id) return
    Promise.all([fetchTask(id), fetchTaskAgents(id).catch(() => ({ agents: [] }))])
      .then(([t, a]) => {
        setTask(t); setAgents(a.agents)
        if (seeded.current) return
        seeded.current = true
        setTitle(t.title); setProject(t.project); setDescription(t.description)
        setCriteria(rowsFrom(t.acceptance_criteria)); setOutOfScope(t.out_of_scope)
        setCredentials(t.required_credentials)
        setPriority(t.priority); setReview(t.review_gate); setAutoDispatch(!!t.auto_dispatch); setTags(t.tags)
        setDeps(t.dependencies); setSteps(t.steps.map(s => s.title)); setParent(t.parent?.id ?? '')
      })
      .catch(e => setError(e instanceof Error ? e.message : 'Could not load the task'))
      .finally(() => setLoading(false))
  }, [id])

  const liveCriteria = criteria.filter(r => !r.removed).map(r => r.text.trim()).filter(Boolean)
  const met = new Set(task?.criteria_met ?? [])
  const writer = agents.find(a => !a.advisory)

  // What changed since the page opened (edit mode only).
  const changes = useMemo(() => {
    if (!task) return [] as string[]
    const out: string[] = []
    if (title.trim() !== task.title) out.push('title')
    if (description !== task.description) out.push('description')
    const added = criteria.filter(r => r.orig === null && !r.removed && r.text.trim()).length
    const edited = criteria.filter(r => r.orig !== null && !r.removed && r.text.trim() !== r.orig).length
    const removed = criteria.filter(r => r.orig !== null && r.removed).length
    if (added) out.push(`${added} new criteri${added === 1 ? 'on' : 'a'}`)
    if (edited) out.push(`${edited} edited criteri${edited === 1 ? 'on' : 'a'}`)
    if (removed) out.push(`${removed} removed criteri${removed === 1 ? 'on' : 'a'}`)
    const kept = criteria.filter(r => r.orig !== null && !r.removed).map(r => r.orig)
    const origOrder = task.acceptance_criteria.filter(c => kept.includes(c))
    if (JSON.stringify(kept) !== JSON.stringify(origOrder)) out.push('criteria order')
    if (JSON.stringify(outOfScope) !== JSON.stringify(task.out_of_scope)) out.push('out of scope')
    if (JSON.stringify(credentials) !== JSON.stringify(task.required_credentials)) out.push('credentials')
    if (priority !== task.priority) out.push('priority')
    if (review !== task.review_gate) out.push('review')
    if (autoDispatch !== !!task.auto_dispatch) out.push('auto-pickup')
    if (JSON.stringify(tags) !== JSON.stringify(task.tags)) out.push('tags')
    if (JSON.stringify(deps) !== JSON.stringify(task.dependencies)) out.push('dependencies')
    if (JSON.stringify(steps) !== JSON.stringify(task.steps.map(s => s.title))) out.push('steps')
    if (parent !== (task.parent?.id ?? '')) out.push('part of')
    return out
  }, [task, title, description, criteria, outOfScope, credentials, priority, review, autoDispatch, tags, deps, steps, parent])

  const moveCriterion = (from: number, to: number) => {
    if (from === to) return
    setCriteria(cs => {
      const a = [...cs]
      const fi = a.findIndex(c => c.key === from), ti = a.findIndex(c => c.key === to)
      const [row] = a.splice(fi, 1)
      a.splice(ti, 0, row)
      return a
    })
  }

  const unmarks = criteria.filter(r => r.orig !== null && met.has(r.orig) && (r.removed || r.text.trim() !== r.orig)).length

  const draftWithLead = async () => {
    const brief = (ask || title).trim()
    if (!brief) return
    setDrafting(true); setError('')
    try {
      const d = await draftTask(brief)
      if (!title.trim()) setTitle(brief.length <= 80 ? brief[0].toUpperCase() + brief.slice(1) : brief.slice(0, 80))
      if (!description) setDescription(d.description)
      if (liveCriteria.length === 0) setCriteria(d.acceptance_criteria.map(text => ({ key: nextKey++, text, orig: null, removed: false })))
      if (tags.length === 0) setTags(d.tags)
      if (steps.length === 0) setSteps(d.steps)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Drafting failed')
    } finally {
      setDrafting(false)
    }
  }

  const save = async (mode: 'start' | 'draft' | 'edit') => {
    if (!title.trim()) { setError('Give the task a title.'); return }
    setSaving(true); setError('')
    try {
      const fields = {
        title: title.trim(), description, priority, review_gate: review, auto_dispatch: autoDispatch, tags,
        acceptance_criteria: liveCriteria, out_of_scope: outOfScope, dependencies: deps, steps,
        required_credentials: credentials,
      }
      if (mode === 'edit' && task) {
        await updateTask(task.id, { ...fields, parent })
        navigate(`/tasks/${task.id}`)
        return
      }
      const created = await createTask({ ...fields, project: project || undefined, status: mode === 'start' || autoDispatch ? 'open' : 'draft' })
      if (mode === 'start') {
        const session = await createSession({ prompt: '', mode: 'agent', task_id: created.id, project_id: project || undefined })
        navigate(`/agent/${session.id}`)
      } else {
        navigate(`/tasks/${created.id}`)
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed')
    } finally {
      setSaving(false)
    }
  }

  if (loading) return <DeskLayout><div style={{ display: 'flex', justifyContent: 'center', padding: 60 }}><Spinner /></div></DeskLayout>
  if (isEdit && !task) return <DeskLayout><div style={{ padding: 40, color: 'var(--mut)' }}>{error || 'Task not found.'}</div></DeskLayout>

  // The workflow comes from the workspace; it isn't chosen per task.
  const wsForWorkflow = isEdit ? task?.project ?? '' : project
  const workflow = workflows.find(w => wsForWorkflow && w.used_by.includes(wsForWorkflow)) ?? workflows.find(w => w.is_default)
  const depOptions = candidates.filter(c => c.id !== task?.id && !deps.includes(c.id))
  const titleFor = (tid: string) => candidates.find(c => c.id === tid)?.title || tid
  const parentOptions = candidates.filter(c => c.id !== task?.id && (!task?.project || c.project === task.project))

  const titleField = (
    <>
      <Labeled label="Title">
        <input aria-label="Title" value={title} onChange={e => setTitle(e.target.value)} placeholder="What needs to be done?"
          style={{ ...inputStyle, fontSize: 16, fontWeight: 600, minHeight: 44, ...(isEdit && task && title.trim() !== task.title ? changedInput : {}) }} />
      </Labeled>

    </>
  )
  const workspaceField = (
    <>
      {!isEdit && (
        <div className="form-2col">
          <Labeled label="Workspace">
            <select aria-label="Workspace" value={project} onChange={e => { projectTouched.current = true; setProject(e.target.value) }} style={{ ...inputStyle, minHeight: 44 }}>
              <option value="">No repo attached</option>
              {workspaces.map(w => <option key={w.id} value={w.id}>{w.name}</option>)}
            </select>
          </Labeled>
          <Labeled label="Workflow" hint={workflow ? workflow.stages.filter(st => st.enabled).map(st => st.label).join(' → ') : undefined}>
            <div aria-label="Workflow" style={{ ...inputStyle, minHeight: 44, display: 'flex', alignItems: 'center', color: 'var(--ink)' }}>
              ⇄ {workflow?.name ?? '…'}<span style={{ color: 'var(--mut)', marginLeft: 6 }}>· set by the workspace</span>
            </div>
          </Labeled>
        </div>
      )}

    </>
  )
  const descriptionField = (
    <>
      <Labeled label="Description" hint="Markdown works.">
        <Segmented value={preview ? 'preview' : 'write'} onChange={v => setPreview(v === 'preview')} label="Description view"
          options={[['write', 'Write'], ['preview', 'Preview']]} />
        {preview
          ? <div style={{ minHeight: 110, padding: 12, borderRadius: 'var(--r-sm)', background: 'var(--card2)' }}>{description ? <Markdown>{description}</Markdown> : <span style={{ color: 'var(--mut)', fontSize: 13 }}>Nothing to preview.</span>}</div>
          : <textarea aria-label="Description" value={description} onChange={e => setDescription(e.target.value)} rows={6}
              style={{ ...inputStyle, resize: 'vertical', lineHeight: 1.5, ...(isEdit && task && description !== task.description ? changedInput : {}) }} />}
      </Labeled>

    </>
  )
  const criteriaField = (
    <>
      <Labeled label="Acceptance criteria" hint={isEdit ? "Drag ⠿ to reorder. Agents mark these; you approve." : "What “done” means. Agents mark these; you approve."}>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {criteria.map((r, i) => {
            const isNew = isEdit && r.orig === null
            const edited = r.orig !== null && r.text.trim() !== r.orig
            const wasMet = r.orig !== null && met.has(r.orig)
            if (r.removed) {
              return (
                <div key={r.key} style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                  <div style={{ flex: 1, minHeight: 40, display: 'flex', alignItems: 'center', padding: '0 10px', borderRadius: 'var(--r-sm)', background: 'var(--card2)', color: 'var(--mut)', textDecoration: 'line-through', fontSize: 13 }}>{r.orig}</div>
                  <Marker tone="err">removed</Marker>
                  <SmallButton onClick={() => setCriteria(cs => cs.map(c => c.key === r.key ? { ...c, removed: false, text: c.orig ?? c.text } : c))}>Undo</SmallButton>
                </div>
              )
            }
            return (
              <div key={r.key} style={{ display: 'flex', flexDirection: 'column', gap: 4, opacity: dragKey === r.key ? 0.5 : 1 }}
                onDragOver={e => { if (dragKey !== null) e.preventDefault() }}
                onDrop={e => { e.preventDefault(); if (dragKey !== null) moveCriterion(dragKey, r.key); setDragKey(null) }}>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                  {isEdit && (
                    <span draggable aria-label={`Drag criterion ${i + 1}`} title="Drag to reorder"
                      onDragStart={e => { setDragKey(r.key); e.dataTransfer.effectAllowed = 'move' }} onDragEnd={() => setDragKey(null)}
                      style={{ cursor: 'grab', color: 'var(--mut)', fontSize: 16, padding: '0 2px', userSelect: 'none' }}>⠿</span>
                  )}
                  {isEdit && r.orig !== null && met.has(r.orig) && !edited && <span title="Met" style={{ color: 'var(--ok)', fontWeight: 700 }}>✓</span>}
                  <input aria-label={`Criterion ${i + 1}`} value={r.text}
                    onChange={e => setCriteria(cs => cs.map(c => c.key === r.key ? { ...c, text: e.target.value } : c))}
                    style={{ ...inputStyle, minHeight: 40, ...(isNew || edited ? changedInput : {}) }} />
                  <SmallButton label={`Remove criterion ${i + 1}`}
                    onClick={() => setCriteria(cs => r.orig === null ? cs.filter(c => c.key !== r.key) : cs.map(c => c.key === r.key ? { ...c, removed: true } : c))}>✕</SmallButton>
                </div>
                {(isNew || edited) && (
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    {isNew ? <Marker tone="ok">new</Marker> : <Marker tone="acc">edited</Marker>}
                    {edited && wasMet && <Marker tone="warn">was met · editing it un-marks it</Marker>}
                  </div>
                )}
              </div>
            )
          })}
          <div><SmallButton onClick={() => setCriteria(cs => [...cs, { key: nextKey++, text: '', orig: null, removed: false }])}>＋ Add criterion</SmallButton></div>
        </div>
      </Labeled>

    </>
  )
  const scopeField = (
    <>
      <Labeled label="Out of scope" hint="Things the agent should leave alone.">
        <ChipList items={outOfScope} onChange={setOutOfScope} placeholder="Add, then Enter" label="out of scope" />
      </Labeled>

    </>
  )
  const credentialsField = (
    <>
      <Labeled label="Required credentials" hint="Vault IDs available to the agent through env-mode shell injection.">
        <ChipList items={credentials} onChange={setCredentials} placeholder="Add a credential ID" label="credential" />
      </Labeled>

    </>
  )
  const stepsField = (
    <>
      <Labeled label="Steps" hint="Optional. The agent keeps them up to date as it works.">
        <ChipList items={steps} onChange={setSteps} placeholder="Add a step" label="step" ordered />
      </Labeled>

    </>
  )
  const priorityReviewFields = (
    <>
        <Labeled label="Priority">
          <Segmented value={priority} onChange={setPriority} label="Priority"
            options={PRIORITIES.map(p => [p, p[0].toUpperCase() + p.slice(1)] as [string, string])} />
        </Labeled>
        <Labeled label="Review" hint={REVIEW.find(r => r[0] === review)?.[2]}>
          <Segmented value={review} onChange={setReview} label="Review" options={REVIEW.map(([v, l]) => [v, l] as [string, string])} />
        </Labeled>
    </>
  )
  const autoDispatchField = (
    <label style={{ display: 'flex', alignItems: 'flex-start', gap: 10, padding: '10px 12px', borderRadius: 'var(--r-sm)', background: 'var(--card2)', border: `var(--bw) solid ${autoDispatch ? 'var(--ok)' : 'var(--line2)'}`, fontSize: 13, color: 'var(--ink)', cursor: 'pointer' }}>
      <input
        type="checkbox"
        aria-label="Good to go (auto-pickup)"
        checked={autoDispatch}
        onChange={e => setAutoDispatch(e.target.checked)}
        style={{ width: 17, height: 17, marginTop: 2, accentColor: 'var(--acc)' }}
      />
      <span>
        <strong style={{ display: 'block', fontWeight: 600 }}>⚡ Good to go (auto-pickup)</strong>
        <span style={{ display: 'block', fontSize: 12, color: 'var(--mut)', marginTop: 2 }}>
          When this task is Open in an auto-pickup workspace, the next available worker agent picks it up automatically.
        </span>
      </span>
    </label>
  )
  const tagsDepsFields = (
    <>
        <Labeled label="Tags">
          <ChipList items={tags} onChange={setTags} placeholder="Add a tag" label="tag" />
        </Labeled>
        <Labeled label="Depends on" hint="It can't start until these are done.">
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
            {deps.map(d => <RemovableChip key={d} text={titleFor(d)} onRemove={() => setDeps(deps.filter(x => x !== d))} />)}
            <select aria-label="Add a dependency" value="" onChange={e => e.target.value && setDeps([...deps, e.target.value])} style={{ ...inputStyle, width: 'auto', maxWidth: '100%', minHeight: 36 }}>
              <option value="">+ Add…</option>
              {depOptions.map(c => <option key={c.id} value={c.id}>{c.title}</option>)}
            </select>
          </div>
        </Labeled>
    </>
  )
  const errorLine = (
    <>
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13 }}>{error}</div>}
    </>
  )
  // New task: one card, in the lab's order.
  const form = (
    <Card style={{ padding: 20, display: 'flex', flexDirection: 'column', gap: 18 }}>
      {titleField}
      {workspaceField}
      {descriptionField}
      {criteriaField}
      {scopeField}
      {credentialsField}
      <div className="form-2col">{priorityReviewFields}</div>
      {autoDispatchField}
      <div className="form-2col">{tagsDepsFields}</div>
      {stepsField}
      {errorLine}
    </Card>
  )

  if (isEdit && task) {
    return (
      <DeskLayout scale="full">
        {writer && (
          <div style={{ marginBottom: 12, padding: '10px 14px', borderRadius: 'var(--r-sm)', background: 'var(--acc-soft)', color: 'var(--ink)', fontSize: 13, display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
            <Marker tone="acc">✎ editing</Marker>
            <span style={{ flex: 1, minWidth: 200 }}><b style={{ fontFamily: 'var(--font-mono)' }}>{writer.name}</b> is working on this task. It gets your changes on its next turn, with a note saying what changed.</span>
          </div>
        )}
        <TaskHeader task={task} workflow={workflow}
          actions={<span style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--acc)', background: 'var(--acc-soft)', padding: '4px 10px', borderRadius: 99 }}>✎ Editing</span>}
          title={<input aria-label="Title" value={title} onChange={e => setTitle(e.target.value)}
            style={{ ...inputStyle, fontSize: 22, fontWeight: 'var(--head-weight)' as CSSProperties['fontWeight'], fontFamily: 'var(--font-head)', minHeight: 48, ...(title.trim() !== task.title ? changedInput : {}) }} />} />
        {/* Edit in place, as in the lab: the task's content on the left,
            its details on the right. */}
        <div className="task-page" style={{ paddingBottom: 90 }}>
          <div className="task-main">
            <Card style={{ padding: 20, display: 'flex', flexDirection: 'column', gap: 18 }}>
              {criteriaField}
            </Card>
            <Card style={{ padding: 20, display: 'flex', flexDirection: 'column', gap: 18 }}>
              {descriptionField}
              {scopeField}
              {credentialsField}
              {stepsField}
              {errorLine}
            </Card>
          </div>
          <div className="task-side">
            <Card style={{ padding: 16, display: 'flex', flexDirection: 'column', gap: 16 }}>
              <div style={{ fontSize: 15, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', color: 'var(--ink)' }}>Details</div>
              {priorityReviewFields}
              {autoDispatchField}
              {workflow && (
                <Labeled label="Workflow" hint="Set per workspace. If the workspace switches workflow, this task keeps its stage.">
                  <div style={{ ...inputStyle, minHeight: 44, display: 'flex', alignItems: 'center', color: 'var(--ink)' }}>⇄ {workflow.name}</div>
                </Labeled>
              )}
              <Labeled label="Part of" hint="The bigger task this one was split from.">
                <select aria-label="Part of" value={parent} onChange={e => setParent(e.target.value)}
                  style={{ ...inputStyle, minHeight: 44, ...(parent !== (task.parent?.id ?? '') ? changedInput : {}) }}>
                  <option value="">Nothing (a top-level task)</option>
                  {parentOptions.map(c => <option key={c.id} value={c.id}>#{shortTaskId(c.id)} {c.title}</option>)}
                </select>
              </Labeled>
              {tagsDepsFields}
            </Card>
          </div>
        </div>
        <div className="save-bar">
          <div style={{ flex: 1, minWidth: 180 }}>
            <div style={{ fontSize: 13.5, color: 'var(--ink)' }}>{changes.length ? `Unsaved: ${changes.join(', ')}` : 'No changes yet'}</div>
            {unmarks > 0 && <div style={{ fontSize: 12, color: 'var(--warn-ink)' }}>{unmarks} met criteri{unmarks === 1 ? 'on goes' : 'a go'} back to unmet.</div>}
          </div>
          <Button kind="ghost" onClick={() => navigate(`/tasks/${task.id}`)}>{changes.length ? 'Discard' : 'Back'}</Button>
          <Button kind="primary" disabled={!changes.length || saving} onClick={() => save('edit')}>{saving ? 'Saving…' : 'Save changes'}</Button>
        </div>
      </DeskLayout>
    )
  }

  return (
    <DeskLayout scale="full">
      <PageHead title="New task" sub="Usually the lead makes these from chat. This is the manual way." onBack={() => navigate('/tasks')} />
      <div className="form-with-side">
        <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 14 }}>
          {form}
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <Button kind="primary" disabled={saving} onClick={() => save('start')}>Create and start an agent</Button>
            <Button disabled={saving} onClick={() => save('draft')}>{autoDispatch ? 'Save to queue (Open)' : 'Save as draft'}</Button>
            <Button kind="ghost" onClick={() => navigate('/tasks')}>Cancel</Button>
          </div>
        </div>
        <div className="form-side">
          <Card style={{ padding: 16 }}>
            <div style={{ fontSize: 15, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', color: 'var(--ink)' }}>Or have it written for you</div>
            <div style={{ fontSize: 13, color: 'var(--mut)', margin: '4px 0 10px' }}>
              Describe it in a sentence. The model drafts the description, criteria, tags and steps; you edit before saving.
            </div>
            <textarea aria-label="Describe the task" value={ask} onChange={e => setAsk(e.target.value)} rows={3}
              placeholder="e.g. retry failed routines with backoff, tell me when one gives up" style={{ ...inputStyle, resize: 'vertical' }} />
            <div style={{ marginTop: 8 }}>
              <Button disabled={drafting || !(ask || title).trim()} onClick={draftWithLead} style={{ width: '100%' }}>
                {drafting ? 'Drafting…' : 'Draft it'}
              </Button>
            </div>
          </Card>
          {workflow && (
            <Card style={{ padding: 16 }}>
              <div style={{ fontSize: 15, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', color: 'var(--ink)' }}>What happens next</div>
              <div style={{ fontSize: 13, color: 'var(--mut)', margin: '4px 0 8px' }}>From the {workflow.name} workflow:</div>
              {workflow.roles.map(r => (
                <div key={r.key} style={{ display: 'flex', gap: 10, alignItems: 'center', minHeight: 40, borderTop: '1px solid var(--line)', fontSize: 13 }}>
                  <span style={{ flex: 1, color: 'var(--ink)' }}>{r.name} <span style={{ color: 'var(--mut)' }}>· {TRIGGER_WORDS[r.trigger] ?? r.trigger}</span></span>
                  <span style={{ fontSize: 11.5, fontWeight: 600, padding: '2px 8px', borderRadius: 'var(--r-sm)', background: r.enabled ? 'var(--ok-soft)' : 'var(--card2)', color: r.enabled ? 'var(--ok)' : 'var(--mut)' }}>{r.enabled ? 'on' : 'off'}</span>
                </div>
              ))}
              <div style={{ display: 'flex', gap: 10, alignItems: 'center', minHeight: 40, borderTop: '1px solid var(--line)', fontSize: 13 }}>
                <span style={{ flex: 1, color: 'var(--ink)' }}>Done <span style={{ color: 'var(--mut)' }}>· only you, once every criterion is met</span></span>
              </div>
              <a href={`/workflows/${workflow.id}`} onClick={e => { e.preventDefault(); navigate(`/workflows/${workflow.id}`) }}
                style={{ display: 'inline-flex', alignItems: 'center', minHeight: 44, fontSize: 13, fontWeight: 600 }}>↗ Edit workflow</a>
            </Card>
          )}
        </div>
      </div>
    </DeskLayout>
  )
}

const TRIGGER_WORDS: Record<string, string> = {
  leaves_draft: 'when it leaves Draft', is_started: 'when it starts', enters_review: 'when it enters Review', manual: 'when you ask',
}

const changedInput: CSSProperties = { borderColor: 'var(--acc)', boxShadow: '0 0 0 1px var(--acc)' }

function PageHead({ title, sub, onBack }: { title: string; sub: string; onBack: () => void }) {
  return (
    <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start', marginBottom: 16 }}>
      <button onClick={onBack} aria-label="Back" style={{ minWidth: 44, minHeight: 44, borderRadius: 'var(--r-sm)', color: 'var(--ink2)', fontSize: 18 }}>←</button>
      <div style={{ minWidth: 0 }}>
        <h1 style={{ fontSize: 22, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', color: 'var(--ink)', overflowWrap: 'anywhere' }}>{title}</h1>
        <div style={{ fontSize: 13, color: 'var(--mut)', marginTop: 2 }}>{sub}</div>
      </div>
    </div>
  )
}

function Labeled({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div style={{ fontSize: 11, fontWeight: 700, letterSpacing: '0.06em', textTransform: 'uppercase', color: 'var(--mut)' }}>{label}</div>
      {children}
      {hint && <div style={{ fontSize: 12, color: 'var(--mut)' }}>{hint}</div>}
    </div>
  )
}

function Marker({ tone, children }: { tone: 'acc' | 'ok' | 'warn' | 'err'; children: ReactNode }) {
  const color = { acc: 'var(--acc)', ok: 'var(--ok)', warn: 'var(--warn-ink)', err: 'var(--err)' }[tone]
  const bg = { acc: 'var(--acc-soft)', ok: 'var(--ok-soft)', warn: 'var(--warn-soft)', err: 'var(--card2)' }[tone]
  return <span style={{ fontSize: 11.5, fontWeight: 600, color, background: bg, padding: '2px 8px', borderRadius: 99, whiteSpace: 'nowrap' }}>{children}</span>
}

function Button({ kind, children, onClick, disabled, style }: {
  kind?: 'primary' | 'ghost'; children: ReactNode; onClick: () => void; disabled?: boolean; style?: CSSProperties
}) {
  const primary = kind === 'primary', ghost = kind === 'ghost'
  return (
    <button onClick={onClick} disabled={disabled}
      style={{
        minHeight: 44, padding: '0 16px', borderRadius: 'var(--r-sm)', fontSize: 13.5, fontWeight: 600,
        background: primary ? 'var(--acc)' : ghost ? 'transparent' : 'var(--card2)',
        color: primary ? 'var(--acc-ink)' : 'var(--ink)',
        border: ghost || primary ? 'none' : 'var(--bw) solid var(--line2)',
        opacity: disabled ? 0.55 : 1, cursor: disabled ? 'not-allowed' : 'pointer', ...style,
      }}>
      {children}
    </button>
  )
}

function SmallButton({ children, onClick, label }: { children: ReactNode; onClick: () => void; label?: string }) {
  return (
    <button onClick={onClick} aria-label={label}
      style={{ minHeight: 36, minWidth: 36, padding: '0 10px', borderRadius: 'var(--r-sm)', fontSize: 12.5, fontWeight: 600, color: 'var(--ink2)', background: 'transparent' }}>
      {children}
    </button>
  )
}

function Segmented({ value, onChange, options, label }: { value: string; onChange: (v: string) => void; options: [string, string][]; label: string }) {
  return (
    <div role="radiogroup" aria-label={label} style={{ display: 'inline-flex', gap: 4, flexWrap: 'wrap' }}>
      {options.map(([v, text]) => {
        const on = v === value
        return (
          <button key={v} type="button" role="radio" aria-checked={on} onClick={() => onChange(v)}
            style={{
              minHeight: 38, padding: '0 12px', borderRadius: 'var(--r-sm)', fontSize: 12.5, fontWeight: 600,
              background: on ? 'var(--acc)' : 'var(--card2)', color: on ? 'var(--acc-ink)' : 'var(--ink)',
              border: `var(--bw) solid ${on ? 'var(--acc)' : 'var(--line2)'}`,
            }}>
            {text}
          </button>
        )
      })}
    </div>
  )
}

function RemovableChip({ text, onRemove }: { text: string; onRemove: () => void }) {
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, padding: '2px 4px 2px 10px', borderRadius: 99, background: 'var(--card2)', border: 'var(--bw) solid var(--line2)', fontSize: 12.5, color: 'var(--ink)', maxWidth: '100%' }}>
      <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{text}</span>
      <button onClick={onRemove} aria-label={`Remove ${text}`} style={{ minWidth: 28, minHeight: 28, color: 'var(--mut)' }}>✕</button>
    </span>
  )
}

/** Chips you add by typing and pressing Enter. `ordered` shows numbers
 * (steps). */
function ChipList({ items, onChange, placeholder, label, ordered }: {
  items: string[]; onChange: (items: string[]) => void; placeholder: string; label: string; ordered?: boolean
}) {
  const [draft, setDraft] = useState('')
  const add = () => {
    const v = draft.trim().replace(/,$/, '')
    if (v && !items.includes(v)) onChange([...items, v])
    setDraft('')
  }
  return (
    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
      {items.map((it, i) => <RemovableChip key={it} text={ordered ? `${i + 1}. ${it}` : it} onRemove={() => onChange(items.filter(x => x !== it))} />)}
      <input aria-label={`Add ${label}`} value={draft} placeholder={placeholder}
        onChange={e => setDraft(e.target.value)}
        onKeyDown={e => { if (e.key === 'Enter' || (e.key === ',' && !ordered)) { e.preventDefault(); add() } }}
        onBlur={add}
        style={{ ...inputStyle, width: 'auto', flex: '1 1 160px', minHeight: 36 }} />
    </div>
  )
}

export default TaskForm
