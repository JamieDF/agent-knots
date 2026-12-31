import { useEffect, useState } from 'react'
import { createTask, updateTask, draftTask, fetchTasks, type TaskDetail, type TaskSummary } from '../lib/api'
import { useWorkspaceScope } from '../lib/workspaceContext'
import { Dialog, Chip, Field, inputStyle } from './primitives'

interface Props {
  open: boolean
  onClose: () => void
  onSaved: () => void
  task?: TaskDetail | null
  initialStatus?: string
}

const STATUSES = ['draft', 'open', 'planned', 'in_progress', 'blocked', 'review', 'done', 'abandoned']
const PRIORITIES = ['low', 'medium', 'high', 'urgent']
const REVIEW_GATES = [
  { value: 'auto', label: 'Auto-review on completion' },
  { value: 'manual', label: 'Ask me' },
  { value: 'none', label: 'No review gate' },
]

/** Unified task create/edit dialog, replacing the old CreateTaskDialog.tsx
 * (3 fields only) and TaskDetail.tsx's separate edit modal. Chip tags,
 * criteria/steps row-list editors, review-gate select, "✨ Draft with
 * agent". Editing preserves criteria_met/step status for unchanged items
 * — enforced server-side (PATCH matches by text), this dialog just sends
 * the lists. */
function TaskDialog({ open, onClose, onSaved, task, initialStatus }: Props) {
  const isEdit = !!task
  const { workspace } = useWorkspaceScope()

  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [priority, setPriority] = useState('medium')
  const [status, setStatus] = useState(initialStatus || 'open')
  const [reviewGate, setReviewGate] = useState('manual')
  const [autoDispatch, setAutoDispatch] = useState(false)
  const [tags, setTags] = useState<string[]>([])
  const [tagDraft, setTagDraft] = useState('')
  const [criteria, setCriteria] = useState<string[]>([])
  const [criterionDraft, setCriterionDraft] = useState('')
  const [steps, setSteps] = useState<string[]>([])
  const [stepDraft, setStepDraft] = useState('')
  const [dependencies, setDependencies] = useState<string[]>([])
  const [depPicker, setDepPicker] = useState('')
  const [candidates, setCandidates] = useState<TaskSummary[]>([])
  const [drafting, setDrafting] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open) return
    if (task) {
      setTitle(task.title)
      setDescription(task.description)
      setPriority(task.priority)
      setStatus(task.status)
      setReviewGate(task.review_gate)
      setAutoDispatch(!!task.auto_dispatch)
      setTags(task.tags)
      setCriteria(task.acceptance_criteria)
      setSteps(task.steps.map(s => s.title))
      setDependencies(task.dependencies)
    } else {
      setTitle(''); setDescription(''); setPriority('medium')
      setStatus(initialStatus || 'open'); setReviewGate('manual')
      setAutoDispatch(false)
      setTags([]); setCriteria([]); setSteps([]); setDependencies([])
    }
    setError('')
    fetchTasks({ limit: 200 }).then(d => setCandidates(d.tasks)).catch(() => {})
    // task?.id, not task itself: the parent (TaskDetail) polls and hands
    // down a freshly-fetched task object every few seconds even while
    // this dialog sits open — keying on the whole object would re-seed
    // every field from the server on each poll tick and silently wipe
    // out whatever the user was mid-typing. Re-seed only when a
    // genuinely different task is loaded in, or the dialog reopens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, task?.id, initialStatus])

  const titleFor = (id: string) => candidates.find(c => c.id === id)?.title || id
  const dependencyOptions = candidates.filter(c => c.id !== task?.id && !dependencies.includes(c.id))
  const addDependency = (depId: string) => {
    if (depId && !dependencies.includes(depId)) setDependencies([...dependencies, depId])
    setDepPicker('')
  }

  const addTag = () => {
    const t = tagDraft.trim().replace(/,$/, '')
    if (t && !tags.includes(t)) setTags([...tags, t])
    setTagDraft('')
  }
  const onTagKey = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' || e.key === ',') { e.preventDefault(); addTag() }
    else if (e.key === 'Backspace' && !tagDraft && tags.length > 0) setTags(tags.slice(0, -1))
  }

  const addCriterion = () => {
    const c = criterionDraft.trim()
    if (c) setCriteria([...criteria, c])
    setCriterionDraft('')
  }
  const addStep = () => {
    const s = stepDraft.trim()
    if (s) setSteps([...steps, s])
    setStepDraft('')
  }

  const handleDraft = async () => {
    if (!title.trim()) return
    setDrafting(true); setError('')
    try {
      const d = await draftTask(title.trim())
      if (!description) setDescription(d.description)
      if (criteria.length === 0) setCriteria(d.acceptance_criteria)
      if (tags.length === 0) setTags(d.tags)
      if (steps.length === 0) setSteps(d.steps)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Draft failed')
    } finally {
      setDrafting(false)
    }
  }

  const handleSave = async () => {
    if (!title.trim()) return
    setSaving(true); setError('')
    try {
      if (isEdit && task) {
        await updateTask(task.id, {
          title: title.trim(), description, priority, status,
          review_gate: reviewGate, auto_dispatch: autoDispatch,
          tags, acceptance_criteria: criteria, steps, dependencies,
        })
      } else {
        await createTask({
          title: title.trim(), description, priority, status: initialStatus || 'open',
          review_gate: reviewGate, auto_dispatch: autoDispatch,
          tags, acceptance_criteria: criteria, project: workspace || undefined,
          dependencies,
        })
      }
      onSaved()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Save failed')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Dialog open={open} onClose={onClose} width={560}>
      <div style={{ fontSize: 17, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', marginBottom: 4 }}>{isEdit ? 'Edit task' : 'New task'}</div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 14, marginTop: 14 }}>
        <Field label="Title">
          <div style={{ display: 'flex', gap: 8 }}>
            <input autoFocus value={title} onChange={e => setTitle(e.target.value)} placeholder="What needs to be done?" style={inputStyle} />
            <button
              onClick={handleDraft}
              disabled={!title.trim() || drafting}
              style={{
                whiteSpace: 'nowrap', padding: '0 12px', borderRadius: 'var(--r-sm)', fontSize: 12, fontWeight: 600,
                background: 'var(--acc-soft)', color: 'var(--acc)',
                opacity: !title.trim() || drafting ? 0.5 : 1,
                cursor: !title.trim() || drafting ? 'not-allowed' : 'pointer',
              }}
            >
              {drafting ? 'Drafting…' : '✨ Draft with agent'}
            </button>
          </div>
        </Field>

        <Field label="Description">
          <textarea value={description} onChange={e => setDescription(e.target.value)} rows={3} style={{ ...inputStyle, resize: 'vertical', fontFamily: 'inherit' }} />
        </Field>

        <div style={{ display: 'grid', gridTemplateColumns: isEdit ? '1fr 1fr' : '1fr', gap: 10 }}>
          <Field label="Priority">
            <select aria-label="Priority" value={priority} onChange={e => setPriority(e.target.value)} style={inputStyle}>
              {PRIORITIES.map(p => <option key={p} value={p}>{p}</option>)}
            </select>
          </Field>
          {isEdit && (
            <Field label="Status">
              <select aria-label="Status" value={status} onChange={e => setStatus(e.target.value)} style={inputStyle}>
                {STATUSES.map(s => <option key={s} value={s}>{s.replace('_', ' ')}</option>)}
              </select>
            </Field>
          )}
        </div>

        <Field label="Review gate">
          <select aria-label="Review gate" value={reviewGate} onChange={e => setReviewGate(e.target.value)} style={inputStyle}>
            {REVIEW_GATES.map(g => <option key={g.value} value={g.value}>{g.label}</option>)}
          </select>
        </Field>

        <label style={{ display: 'flex', alignItems: 'flex-start', gap: 8, padding: '8px 10px', borderRadius: 'var(--r-sm)', background: 'var(--card2)', border: 'var(--bw) solid var(--line2)', fontSize: 13, color: 'var(--ink)', cursor: 'pointer' }}>
          <input
            type="checkbox"
            aria-label="Good to go (auto-pickup)"
            checked={autoDispatch}
            onChange={e => setAutoDispatch(e.target.checked)}
            style={{ marginTop: 2, accentColor: 'var(--acc)' }}
          />
          <span>
            <strong style={{ display: 'block', fontWeight: 600 }}>⚡ Good to go (auto-pickup)</strong>
            <span style={{ display: 'block', fontSize: 11.5, color: 'var(--mut)', marginTop: 1 }}>
              Allow this workspace's auto-dispatcher to pick up this task automatically when Open and dependencies are done.
            </span>
          </span>
        </label>

        <Field label="Tags">
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, padding: '6px 8px', border: 'var(--bw) solid var(--line2)', borderRadius: 'var(--r-sm)', background: 'var(--card2)' }}>
            {tags.map(t => (
              <Chip key={t} onClick={() => setTags(tags.filter(x => x !== t))}>{t} ×</Chip>
            ))}
            <input
              value={tagDraft}
              onChange={e => setTagDraft(e.target.value)}
              onKeyDown={onTagKey}
              placeholder={tags.length === 0 ? 'Enter or comma to add' : ''}
              style={{ border: 0, background: 'transparent', outline: 'none', flex: 1, minWidth: 80, fontSize: 13, color: 'var(--ink)' }}
            />
          </div>
        </Field>

        <Field label="Acceptance criteria" hint="Gates done — every criterion must be marked met before a task can complete.">
          <RowList
            items={criteria}
            prefix="○"
            draft={criterionDraft}
            onDraftChange={setCriterionDraft}
            onAdd={addCriterion}
            onRemove={i => setCriteria(criteria.filter((_, idx) => idx !== i))}
            placeholder="Add criterion…"
          />
        </Field>

        <Field label="Steps">
          <RowList
            items={steps}
            prefix={(i) => NUMERALS[i] ?? String(i + 1)}
            draft={stepDraft}
            onDraftChange={setStepDraft}
            onAdd={addStep}
            onRemove={i => setSteps(steps.filter((_, idx) => idx !== i))}
            placeholder="Add step…"
          />
        </Field>

        <Field label="Depends on" hint="This task can't be started until every task listed here is done.">
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: dependencies.length ? 8 : 0 }}>
            {dependencies.map(id => (
              <Chip key={id} onClick={() => setDependencies(dependencies.filter(x => x !== id))}>{titleFor(id)} ×</Chip>
            ))}
          </div>
          <select
            aria-label="Add dependency"
            value={depPicker}
            onChange={e => addDependency(e.target.value)}
            style={inputStyle}
          >
            <option value="">+ Add a dependency…</option>
            {dependencyOptions.map(c => <option key={c.id} value={c.id}>{c.title}</option>)}
          </select>
        </Field>

        {error && <div style={{ color: 'var(--err)', fontSize: 13 }}>{error}</div>}

        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 4 }}>
          <span style={{ fontSize: 11, color: 'var(--mut)', fontFamily: 'var(--font-mono)' }}>Esc to cancel</span>
          <div style={{ display: 'flex', gap: 8 }}>
            <button onClick={onClose} style={{ padding: '7px 14px', borderRadius: 'var(--r-sm)', fontSize: 13, fontWeight: 600, color: 'var(--ink2)', background: 'var(--card2)' }}>Cancel</button>
            <button
              onClick={handleSave}
              disabled={saving || !title.trim()}
              style={{
                padding: '7px 14px', borderRadius: 'var(--r-sm)', fontSize: 13, fontWeight: 600,
                background: title.trim() ? 'var(--acc)' : 'var(--card2)',
                color: title.trim() ? 'var(--acc-ink)' : 'var(--mut)',
                cursor: saving || !title.trim() ? 'not-allowed' : 'pointer',
              }}
            >
              {saving ? 'Saving…' : isEdit ? 'Save changes' : 'Create task'}
            </button>
          </div>
        </div>
      </div>
    </Dialog>
  )
}

const NUMERALS = ['①', '②', '③', '④', '⑤', '⑥', '⑦', '⑧', '⑨', '⑩']

function RowList({ items, prefix, draft, onDraftChange, onAdd, onRemove, placeholder }: {
  items: string[]
  prefix: string | ((i: number) => string)
  draft: string
  onDraftChange: (v: string) => void
  onAdd: () => void
  onRemove: (i: number) => void
  placeholder: string
}) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      {items.map((item, i) => (
        <div key={i} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13 }}>
          <span style={{ color: 'var(--mut)', width: 16, flexShrink: 0 }}>{typeof prefix === 'function' ? prefix(i) : prefix}</span>
          <span style={{ flex: 1, color: 'var(--ink2)' }}>{item}</span>
          <button onClick={() => onRemove(i)} style={{ color: 'var(--mut)', fontSize: 13, padding: '0 4px' }}>×</button>
        </div>
      ))}
      <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <span style={{ color: 'var(--mut)', width: 16, flexShrink: 0 }}>{typeof prefix === 'function' ? prefix(items.length) : prefix}</span>
        <input
          value={draft}
          onChange={e => onDraftChange(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); onAdd() } }}
          placeholder={placeholder}
          style={{ flex: 1, border: 'var(--bw) solid var(--line2)', borderRadius: 'var(--r-sm)', padding: '5px 8px', fontSize: 13, background: 'var(--card2)', color: 'var(--ink)', outline: 'none' }}
        />
        <button onClick={onAdd} style={{ fontSize: 12, color: 'var(--acc)', fontWeight: 600, padding: '0 6px' }}>+ Add</button>
      </div>
    </div>
  )
}

export default TaskDialog
