import { useCallback, useEffect, useState } from 'react'
import { MemorySuggestions } from './MemorySuggestions'
import { Card, Seg, inputStyle } from '../../components/primitives'
import { PromptLayers } from '../../components/PromptLayers'
import {
  fetchPrompts, fetchSavedPrompts, fetchWorkflows, fetchWorkspaces, previewPrompt, savePrompts,
  type BuiltinPrompt, type PromptKind, type PromptLayer, type SavedPrompt, type WorkflowInfo, type Workspace,
} from '../../lib/api'
import { HistoryDialog, SaveAsDialog, SavedPromptsCard } from './PromptCatalogue'

const CUSTOM = 'custom_instructions'
type Target = { key: string; label: string; text: string }

const KINDS: { value: PromptKind; label: string }[] = [
  { value: 'lead', label: 'Lead' },
  { value: 'agent', label: 'Agent' },
  { value: 'assistant', label: 'Assistant' },
  { value: 'reviewer', label: 'Reviewer' },
  { value: 'security', label: 'Security' },
]

const title: React.CSSProperties = { fontWeight: 600, fontSize: 16, color: 'var(--ink)', fontFamily: 'var(--font-head)' }
const hint: React.CSSProperties = { fontSize: 12, color: 'var(--mut)' }

/** Settings → Prompts: your own instructions for every agent, the
 * built-in prompts (editable, with reset), the catalogue (each prompt's
 * history, and named saves to switch between), and a preview of the
 * full prompt an agent starts with. */
export function PromptsCard() {
  const [builtins, setBuiltins] = useState<BuiltinPrompt[]>([])
  const [saved, setSaved] = useState('')
  const [draft, setDraft] = useState('')
  const [status, setStatus] = useState('')
  // Nothing is editable until the saved text is in, or it would
  // overwrite whatever was typed first.
  const [loaded, setLoaded] = useState(false)
  // Bumped after every save so the preview reloads.
  const [version, setVersion] = useState(0)
  const [savedList, setSavedList] = useState<SavedPrompt[]>([])
  const [history, setHistory] = useState<Target | null>(null)
  const [saveAs, setSaveAs] = useState<Target | null>(null)

  const loadSaved = useCallback(() => {
    fetchSavedPrompts().then(d => setSavedList(d.saved)).catch(() => {})
  }, [])
  useEffect(() => { loadSaved() }, [loadSaved])

  const apply = useCallback((d: { custom_instructions: string; builtins: BuiltinPrompt[] }) => {
    setBuiltins(d.builtins)
    setSaved(d.custom_instructions)
    setVersion(v => v + 1)
  }, [])

  useEffect(() => {
    fetchPrompts().then(d => { apply(d); setDraft(d.custom_instructions); setLoaded(true) }).catch(() => {})
  }, [apply])

  const saveInstructions = async () => {
    setStatus('Saving…')
    try {
      apply(await savePrompts({ custom_instructions: draft }))
      setStatus('Saved. Running agents pick this up on their next turn.')
    } catch (e) {
      setStatus(e instanceof Error ? e.message : 'Could not save')
    }
  }

  const saveBuiltin = async (key: string, text: string | null) => {
    apply(await savePrompts({ overrides: { [key]: text } }))
  }

  // A restore or a named save put to use replaces what's in the box.
  const changed = (d: { custom_instructions: string; builtins: BuiltinPrompt[] }) => {
    apply(d)
    setDraft(d.custom_instructions)
    setStatus('')
  }

  if (!loaded) return <Card><div style={hint}>Loading…</div></Card>

  return (
    <>
      <MemorySuggestions onAccepted={() => fetchPrompts().then(changed).catch(() => {})} />
      <Card style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        <div style={title}>Your instructions</div>
        <div style={hint}>
          Added to every agent's prompt, the lead's too, after its built-in text. A workspace can add its own
          in its settings, and agents also read the repo's AGENTS.md unless the workspace turns that off.
        </div>
        <textarea
          aria-label="Your instructions"
          value={draft}
          onChange={e => { setDraft(e.target.value); setStatus('') }}
          rows={6}
          placeholder={'e.g. Use British spelling.\nRun the tests before saying something works.'}
          style={{ ...inputStyle, resize: 'vertical', fontFamily: 'var(--font-mono)', fontSize: 12.5, lineHeight: 1.5 }}
        />
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <button className="btn-ghost btn-small" style={{ color: 'var(--acc)' }} aria-label="History of your instructions"
            onClick={() => setHistory({ key: CUSTOM, label: 'Your instructions', text: saved })}>History</button>
          <button className="btn-ghost btn-small" style={{ color: 'var(--acc)' }} aria-label="Save your instructions as"
            onClick={() => setSaveAs({ key: CUSTOM, label: 'Your instructions', text: draft })}>Save as…</button>
          <span role="status" style={{ ...hint, flex: 1 }}>{status}</span>
          {draft !== saved && <button className="btn-ghost btn-small" onClick={() => { setDraft(saved); setStatus('') }}>Discard</button>}
          <button className="btn-primary btn-small" onClick={saveInstructions} disabled={draft === saved} style={{ opacity: draft === saved ? 0.5 : 1 }}>Save</button>
        </div>
      </Card>

      <Card>
        <div style={title}>Built-in prompts</div>
        <div style={{ ...hint, margin: '2px 0 6px' }}>
          The text each kind of agent starts from. Edit one to change it everywhere; Reset brings back the default.
        </div>
        {builtins.map(b => (
          <BuiltinRow key={b.key} builtin={b} onSave={saveBuiltin}
            onHistory={() => setHistory({ key: b.key, label: b.label, text: b.text })}
            onSaveAs={text => setSaveAs({ key: b.key, label: b.label, text })} />
        ))}
      </Card>

      <SavedPromptsCard items={savedList} onChanged={changed} onReload={loadSaved} />

      <PreviewCard version={version} />

      <HistoryDialog promptKey={history?.key ?? null} label={history?.label ?? ''} onClose={() => setHistory(null)} onChanged={changed} />
      <SaveAsDialog promptKey={saveAs?.key ?? null} label={saveAs?.label ?? ''} text={saveAs?.text ?? ''}
        existing={savedList.filter(x => x.key === saveAs?.key).map(x => x.name)}
        onClose={() => setSaveAs(null)} onSaved={loadSaved} />
    </>
  )
}

function BuiltinRow({ builtin: b, onSave, onHistory, onSaveAs }: {
  builtin: BuiltinPrompt; onSave: (key: string, text: string | null) => Promise<void>
  onHistory: () => void; onSaveAs: (text: string) => void
}) {
  const [open, setOpen] = useState(false)
  const [text, setText] = useState(b.text)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => { if (!open) setText(b.text) }, [b.text, open])

  const run = async (value: string | null) => {
    setBusy(true)
    setError('')
    try {
      await onSave(b.key, value)
      setOpen(false)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div style={{ padding: '10px 0', borderTop: 'var(--bw) solid var(--line)' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <div style={{ flex: '1 1 240px', minWidth: 0 }}>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            <span style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink)' }}>{b.label}</span>
            {b.edited && (
              <span style={{ fontSize: 11.5, fontWeight: 600, padding: '2px 7px', borderRadius: 'var(--r-sm)', background: 'var(--acc-soft)', color: 'var(--acc)' }}>edited</span>
            )}
          </div>
          <div style={{ ...hint, marginTop: 2 }}>{b.description}</div>
        </div>
        <div style={{ display: 'flex', gap: 2 }}>
          <button className="btn-ghost btn-small" style={{ color: 'var(--acc)' }} aria-label={`History of ${b.label}`} onClick={onHistory}>History</button>
          {!open && (
            <button className="btn-ghost btn-small" style={{ color: 'var(--acc)' }} aria-label={`Edit ${b.label}`} onClick={() => setOpen(true)}>Edit</button>
          )}
        </div>
      </div>
      {open && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginTop: 8 }}>
          <textarea
            aria-label={`${b.label} prompt`}
            value={text}
            onChange={e => setText(e.target.value)}
            rows={Math.min(16, Math.max(5, text.split('\n').length + 1))}
            style={{ ...inputStyle, resize: 'vertical', fontFamily: 'var(--font-mono)', fontSize: 12.5, lineHeight: 1.5 }}
          />
          {error && <div style={{ fontSize: 12, color: 'var(--err)' }}>{error}</div>}
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            {(b.edited || text !== b.default) && (
              <button className="btn-ghost btn-small" disabled={busy} onClick={() => run(null)} style={{ color: 'var(--mut)' }}>Reset to default</button>
            )}
            <button className="btn-ghost btn-small" disabled={busy} onClick={() => onSaveAs(text)} style={{ color: 'var(--acc)' }}>Save as…</button>
            <span style={{ flex: 1 }} />
            <button className="btn-ghost btn-small" disabled={busy} onClick={() => { setOpen(false); setText(b.text); setError('') }}>Cancel</button>
            <button className="btn-primary btn-small" disabled={busy || text === b.text} onClick={() => run(text)} style={{ opacity: busy || text === b.text ? 0.5 : 1 }}>Save</button>
          </div>
        </div>
      )}
    </div>
  )
}

function PreviewCard({ version }: { version: number }) {
  const [kind, setKind] = useState<PromptKind>('agent')
  const [workspace, setWorkspace] = useState('')
  const [role, setRole] = useState('')
  const [workspaces, setWorkspaces] = useState<Workspace[]>([])
  const [workflows, setWorkflows] = useState<WorkflowInfo[]>([])
  const [layers, setLayers] = useState<PromptLayer[] | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    fetchWorkspaces().then(d => setWorkspaces(d.workspaces)).catch(() => {})
    fetchWorkflows().then(d => setWorkflows(d.workflows)).catch(() => {})
  }, [])

  const workflow = workflows.find(w => workspace && w.used_by.includes(workspace)) ?? workflows.find(w => w.is_default)
  const roles = kind === 'agent' ? workflow?.roles ?? [] : []

  useEffect(() => {
    let cancelled = false
    setError('')
    previewPrompt(kind, workspace, kind === 'agent' ? role : '')
      .then(d => { if (!cancelled) setLayers(d.layers) })
      .catch(e => { if (!cancelled) { setLayers(null); setError(e instanceof Error ? e.message : 'Could not build the preview') } })
    return () => { cancelled = true }
  }, [kind, workspace, role, version])

  return (
    <Card style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div>
        <div style={title}>Preview</div>
        <div style={{ ...hint, marginTop: 2 }}>The full prompt an agent starts with, part by part. To see a running agent's, open it and pick Prompt from ⋯. AGENTS.md comes from the workspace's folder here; an agent reads the copy on its own branch, which can differ if the branch changes it.</div>
      </div>
      <Seg label="Kind of agent" value={kind} onChange={v => { setKind(v); setRole('') }} options={KINDS} />
      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
        <label style={{ flex: '1 1 220px', display: 'flex', flexDirection: 'column', gap: 4 }}>
          <span className="section-label">Workspace</span>
          <select aria-label="Preview workspace" value={workspace} onChange={e => { setWorkspace(e.target.value); setRole('') }} style={{ ...inputStyle, minHeight: 40 }}>
            <option value="">{kind === 'lead' ? 'All workspaces (global lead)' : 'No workspace'}</option>
            {workspaces.map(w => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select>
        </label>
        {kind === 'agent' && roles.length > 0 && (
          <label style={{ flex: '1 1 220px', display: 'flex', flexDirection: 'column', gap: 4 }}>
            <span className="section-label">Workflow role</span>
            <select aria-label="Preview workflow role" value={role} onChange={e => setRole(e.target.value)} style={{ ...inputStyle, minHeight: 40 }}>
              <option value="">None (started by the lead or you)</option>
              {roles.map(r => <option key={r.key} value={r.key}>{r.name}</option>)}
            </select>
          </label>
        )}
      </div>
      {error && <div role="alert" style={{ fontSize: 13, color: 'var(--err)' }}>{error}</div>}
      {layers && <PromptLayers layers={layers} />}
    </Card>
  )
}
