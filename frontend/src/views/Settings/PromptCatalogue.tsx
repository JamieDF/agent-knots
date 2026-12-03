import { useEffect, useState } from 'react'
import { Card, Dialog, Field, inputStyle } from '../../components/primitives'
import {
  deleteSavedPrompt, fetchPromptHistory, restorePromptVersion, savePromptAs, applySavedPrompt,
  type PromptSettings, type PromptVersion, type SavedPrompt,
} from '../../lib/api'
import { timeAgo } from '../../lib/format'
import { FormDialog, deleteBtnStyle } from './shared'

const hint: React.CSSProperties = { fontSize: 12, color: 'var(--mut)' }
const pre: React.CSSProperties = {
  margin: 0, padding: '8px 10px', fontFamily: 'var(--font-mono)', fontSize: 12, lineHeight: 1.5,
  color: 'var(--ink2)', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 240, overflowY: 'auto',
  background: 'var(--card2)', borderRadius: 'var(--r-sm)',
}

function firstLine(text: string): string {
  const line = text.split('\n').find(l => l.trim()) ?? ''
  return line.length > 90 ? `${line.slice(0, 90)}…` : line || '(empty)'
}

function howLabel(how: string): string {
  if (how.startsWith('saved:')) return `used “${how.slice(6)}”`
  return { edit: 'edited', reset: 'reset to default', restore: 'restored' }[how] ?? how
}

/** Every saved version of one prompt, newest first, with Restore. */
export function HistoryDialog({ promptKey, label, onClose, onChanged }: {
  promptKey: string | null; label: string; onClose: () => void; onChanged: (d: PromptSettings) => void
}) {
  const [versions, setVersions] = useState<PromptVersion[] | null>(null)
  const [openId, setOpenId] = useState<string | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!promptKey) return
    setVersions(null)
    setOpenId(null)
    setError('')
    fetchPromptHistory(promptKey).then(d => setVersions(d.versions)).catch(e => setError(e instanceof Error ? e.message : 'Could not load history'))
  }, [promptKey])

  const restore = async (v: PromptVersion) => {
    if (!promptKey) return
    try {
      onChanged(await restorePromptVersion(promptKey, v.id))
      onClose()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not restore')
    }
  }

  return (
    <Dialog open={promptKey !== null} onClose={onClose} width={620}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, marginBottom: 4 }}>
        <div style={{ fontSize: 16, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', flex: 1 }}>History: {label}</div>
        <button onClick={onClose} aria-label="Close" className="btn-ghost btn-small" style={{ color: 'var(--mut)' }}>✕</button>
      </div>
      <div style={{ ...hint, marginBottom: 10 }}>Every save is kept here (the latest 50). Restoring one saves it again as the newest version.</div>
      {error && <div role="alert" style={{ fontSize: 13, color: 'var(--err)', marginBottom: 8 }}>{error}</div>}
      {versions === null && !error && <div style={hint}>Loading…</div>}
      {versions?.length === 0 && <div style={hint}>No saves yet. Each time you save this prompt, the result shows up here.</div>}
      {versions?.map((v, i) => (
        <div key={v.id} style={{ padding: '8px 0', borderTop: 'var(--bw) solid var(--line)' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <button onClick={() => setOpenId(openId === v.id ? null : v.id)} aria-expanded={openId === v.id}
              style={{ flex: '1 1 260px', minWidth: 0, textAlign: 'left', minHeight: 40, display: 'flex', flexDirection: 'column', justifyContent: 'center' }}>
              <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink)' }}>
                {timeAgo(v.saved_at)} · {howLabel(v.how)}{i === 0 ? ' · in use' : ''}
              </span>
              <span style={{ fontSize: 12, color: 'var(--mut)', fontFamily: 'var(--font-mono)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{firstLine(v.text)}</span>
            </button>
            {i > 0 && <button className="btn-secondary btn-small" onClick={() => restore(v)}>Restore</button>}
          </div>
          {openId === v.id && <pre style={{ ...pre, marginTop: 6 }}>{v.text || '(empty)'}</pre>}
        </div>
      ))}
    </Dialog>
  )
}

/** Keep a prompt's text under a name. */
export function SaveAsDialog({ promptKey, label, text, existing, onClose, onSaved }: {
  promptKey: string | null; label: string; text: string; existing: string[]
  onClose: () => void; onSaved: () => void
}) {
  const [name, setName] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => { if (promptKey) { setName(''); setError('') } }, [promptKey])

  const replaces = existing.includes(name.trim())
  const save = async () => {
    if (!promptKey) return
    setSaving(true)
    setError('')
    try {
      await savePromptAs(promptKey, name.trim(), text)
      onSaved()
      onClose()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save')
    } finally {
      setSaving(false)
    }
  }

  return (
    <FormDialog open={promptKey !== null} onClose={onClose} title={`Save ${label} as…`} onSave={save}
      saveDisabled={!name.trim()} saving={saving} error={error}
      saveLabel={replaces ? 'Replace' : 'Save'} savingLabel="Saving…">
      <Field label="Name" hint={replaces ? 'A save with this name already exists for this prompt. It will be replaced.' : 'Saved prompts are listed under Saved prompts below, ready to use again.'}>
        <input aria-label="Save name" autoFocus value={name} onChange={e => setName(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter' && name.trim()) save() }}
          placeholder="e.g. Strict reviewer" style={inputStyle} />
      </Field>
      <pre style={pre}>{text || '(empty)'}</pre>
    </FormDialog>
  )
}

/** All named saves, grouped by prompt, with Use and Delete. */
export function SavedPromptsCard({ items, onChanged, onReload }: {
  items: SavedPrompt[]; onChanged: (d: PromptSettings) => void; onReload: () => void
}) {
  const [openId, setOpenId] = useState<string | null>(null)
  const [note, setNote] = useState('')

  const use = async (s: SavedPrompt) => {
    try {
      onChanged(await applySavedPrompt(s.id))
      setNote(`Now using “${s.name}” for ${s.label}.`)
    } catch (e) {
      setNote(e instanceof Error ? e.message : 'Could not use it')
    }
  }
  const remove = async (s: SavedPrompt) => {
    await deleteSavedPrompt(s.id).catch(() => {})
    onReload()
  }

  const groups = new Map<string, SavedPrompt[]>()
  for (const s of items) groups.set(s.label, [...(groups.get(s.label) ?? []), s])

  return (
    <Card>
      <div style={{ fontWeight: 600, fontSize: 16, color: 'var(--ink)', fontFamily: 'var(--font-head)' }}>Saved prompts</div>
      <div style={{ ...hint, margin: '2px 0 6px' }}>
        Named versions you can switch between. Use “Save as…” on any prompt above to add one.
      </div>
      {note && <div role="status" style={{ fontSize: 12, color: 'var(--ink2)', marginBottom: 6 }}>{note}</div>}
      {items.length === 0 && <div style={{ ...hint, textAlign: 'center', padding: 12 }}>Nothing saved yet.</div>}
      {[...groups.entries()].map(([label, list]) => (
        <div key={label}>
          <div className="section-label" style={{ margin: '10px 0 2px' }}>{label}</div>
          {list.map(s => (
            <div key={s.id} style={{ padding: '6px 0', borderTop: 'var(--bw) solid var(--line)' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                <button onClick={() => setOpenId(openId === s.id ? null : s.id)} aria-expanded={openId === s.id}
                  style={{ flex: '1 1 240px', minWidth: 0, textAlign: 'left', minHeight: 40, display: 'flex', flexDirection: 'column', justifyContent: 'center' }}>
                  <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink)' }}>{s.name}</span>
                  <span style={{ fontSize: 12, color: 'var(--mut)' }}>saved {timeAgo(s.saved_at)} · {firstLine(s.text)}</span>
                </button>
                <div style={{ display: 'flex', gap: 2, alignItems: 'center', marginLeft: 'auto' }}>
                  <button className="btn-secondary btn-small" aria-label={`Use ${s.name}`} onClick={() => use(s)}>Use</button>
                  <button className="btn-ghost btn-small" aria-label={`Delete ${s.name}`} onClick={() => remove(s)} style={deleteBtnStyle}>✕</button>
                </div>
              </div>
              {openId === s.id && <pre style={{ ...pre, marginTop: 6 }}>{s.text || '(empty)'}</pre>}
            </div>
          ))}
        </div>
      ))}
    </Card>
  )
}
