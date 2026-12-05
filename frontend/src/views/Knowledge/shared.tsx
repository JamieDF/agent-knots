import { useEffect, useState } from 'react'
import { Badge, inputStyle } from '../../components/primitives'
import FolderPicker from '../../components/FolderPicker'
import {
  fetchKbTargets, type KbAttachment, type KbSource, type KbSourceKind, type KbStatus, type KbTarget, type KnowledgeBase,
} from '../../lib/api'

export const hint: React.CSSProperties = { fontSize: 12.5, color: 'var(--mut)' }
export const mono: React.CSSProperties = { fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--mut)' }
export const select: React.CSSProperties = { ...inputStyle, width: 'auto', minHeight: 40 }
export const rowStyle: React.CSSProperties = { padding: '12px 14px', borderTop: 'var(--bw) solid var(--line)' }

export type Targets = { workspaces: { id: string; name: string }[]; roles: { key: string; name: string }[] }

/** Workspaces and workflow roles, for naming and picking attachments. */
export function useTargets(): Targets {
  const [t, setT] = useState<Targets>({ workspaces: [], roles: [] })
  useEffect(() => { fetchKbTargets().then(setT).catch(() => {}) }, [])
  return t
}

const TARGET_LABEL: Record<KbTarget, string> = {
  everywhere: 'Everywhere', workspace: 'A workspace', role: 'A role, any workspace',
  workspace_role: 'A role in one workspace', lead: 'The lead only',
}

export function attachmentText(a: KbAttachment, t: Targets): string {
  const ws = t.workspaces.find(w => w.id === a.workspace)?.name ?? a.workspace
  const role = t.roles.find(r => r.key === a.role)?.name ?? a.role
  const where = {
    everywhere: 'Everywhere', workspace: ws, role: `${role} (any workspace)`,
    workspace_role: `${role} in ${ws}`, lead: a.workspace ? `Lead of ${ws}` : 'The lead',
  }[a.target]
  return `${where}${a.mode === 'search' ? ' · search only' : ''}`
}

export function sourceText(s: Pick<KbSource, 'kind' | 'location' | 'options'>, t?: Targets): string {
  if (s.kind === 'repo_path') {
    const ws = String(s.options.workspace ?? '')
    const name = t?.workspaces.find(w => w.id === ws)?.name ?? ws
    return `${name} repo: ${s.location || '(whole repo)'}`
  }
  if (s.kind === 'url') return `${s.location} (depth ${String(s.options.depth ?? 1)}${s.options.allow_private ? ', private addresses allowed' : ''})`
  if (s.kind === 'upload') return 'Uploaded files'
  return s.location
}

export const KIND_LABEL: Record<KbSourceKind | 'agent', string> = {
  folder: 'Folder', repo_path: 'Repo path', url: 'Web pages', upload: 'Uploads', agent: 'Agent notes',
}

export function StatusBadge({ kb }: { kb: Pick<KnowledgeBase, 'status' | 'sources' | 'enabled' | 'counts'> }) {
  const s: KbStatus = kb.status
  if (!kb.enabled) return <Badge>off</Badge>
  if (s.state === 'indexing') {
    const pct = s.total ? ` ${s.done ?? 0}/${s.total}` : ''
    return <Badge tone="acc">{s.phase === 'summaries' ? 'summarising' : 'indexing'}{pct}</Badge>
  }
  if (s.state === 'queued') return <Badge tone="acc">queued</Badge>
  if (kb.sources.some(x => x.error)) return <Badge tone="err">source unreachable</Badge>
  if (kb.counts.unembedded) return <Badge tone="warn">{kb.counts.unembedded} chunks not embedded</Badge>
  return <Badge tone="ok">up to date</Badge>
}

/** Where a knowledge base applies: a list of attachments you can add to
 * and remove from. Nothing attached means no agent sees it. */
export function AttachmentsEditor({ value, onChange, targets }: {
  value: KbAttachment[]; onChange: (v: KbAttachment[]) => void; targets: Targets
}) {
  const [draft, setDraft] = useState<KbAttachment>({ target: 'workspace', workspace: '', role: '', mode: 'hints' })
  const needWs = draft.target === 'workspace' || draft.target === 'workspace_role'
  const needRole = draft.target === 'role' || draft.target === 'workspace_role'
  const ready = (!needWs || draft.workspace) && (!needRole || draft.role)
  return (
    <div>
      {value.length === 0 && <div style={{ ...hint, marginBottom: 8 }}>Not attached anywhere yet, so no agent will see it.</div>}
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginBottom: 10 }}>
        {value.map((a, i) => (
          <div key={i} style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span style={{ flex: '1 1 200px', fontSize: 13.5, color: 'var(--ink)' }}>{attachmentText(a, targets)}</span>
            <button className="btn-ghost btn-small" onClick={() => onChange(value.filter((_, j) => j !== i))} aria-label={`Remove ${attachmentText(a, targets)}`}>Remove</button>
          </div>
        ))}
      </div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        <select aria-label="Attach to" style={select} value={draft.target} onChange={e => setDraft({ ...draft, target: e.target.value as KbTarget })}>
          {(Object.keys(TARGET_LABEL) as KbTarget[]).map(k => <option key={k} value={k}>{TARGET_LABEL[k]}</option>)}
        </select>
        {(needWs || draft.target === 'lead') && (
          <select aria-label="Workspace" style={select} value={draft.workspace} onChange={e => setDraft({ ...draft, workspace: e.target.value })}>
            <option value="">{draft.target === 'lead' ? 'Any workspace' : 'Pick a workspace'}</option>
            {targets.workspaces.map(w => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select>
        )}
        {needRole && (
          <select aria-label="Role" style={select} value={draft.role} onChange={e => setDraft({ ...draft, role: e.target.value })}>
            <option value="">Pick a role</option>
            {targets.roles.map(r => <option key={r.key} value={r.key}>{r.name}</option>)}
          </select>
        )}
        <select aria-label="Mode" style={select} value={draft.mode} onChange={e => setDraft({ ...draft, mode: e.target.value as 'hints' | 'search' })}>
          <option value="hints">Hints and search</option>
          <option value="search">Search only</option>
        </select>
        <button className="btn-secondary btn-small" disabled={!ready} onClick={() => {
          onChange([...value, { ...draft, workspace: needWs || draft.target === 'lead' ? draft.workspace : '', role: needRole ? draft.role : '' }])
        }}>Attach</button>
      </div>
      <div style={{ ...hint, marginTop: 6 }}>Search only suits big reference sets: agents can search them, but they don't get hints from them.</div>
    </div>
  )
}

export type SourceDraft = { kind: KbSourceKind; location: string; options: Record<string, unknown> }

/** Add one source: a folder, a path in a workspace's repo, or web pages.
 * Uploads are added by dropping files. */
export function SourceForm({ onAdd, targets, busy }: { onAdd: (s: SourceDraft) => void; targets: Targets; busy?: boolean }) {
  const [kind, setKind] = useState<'folder' | 'repo_path' | 'url'>('folder')
  const [location, setLocation] = useState('')
  const [workspace, setWorkspace] = useState('')
  const [depth, setDepth] = useState(1)
  const [allowPrivate, setAllowPrivate] = useState(false)
  const [ignore, setIgnore] = useState('')
  const [picking, setPicking] = useState(false)
  const ok = kind === 'repo_path' ? !!workspace : !!location.trim()
  const add = () => {
    const options: Record<string, unknown> = {}
    if (kind === 'repo_path') options.workspace = workspace
    if (kind === 'url') options.depth = depth
    if (kind === 'url' && allowPrivate) options.allow_private = true
    if (ignore.trim()) options.ignore = ignore.split(/[\n,]/).map(s => s.trim()).filter(Boolean)
    onAdd({ kind, location: location.trim(), options })
    setLocation(''); setIgnore('')
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        <select aria-label="Source type" style={select} value={kind} onChange={e => { setKind(e.target.value as typeof kind); setLocation('') }}>
          <option value="folder">Folder on this machine</option>
          <option value="repo_path">Path in a workspace repo</option>
          <option value="url">Web pages</option>
        </select>
        {kind === 'repo_path' && (
          <select aria-label="Workspace" style={select} value={workspace} onChange={e => setWorkspace(e.target.value)}>
            <option value="">Pick a workspace</option>
            {targets.workspaces.map(w => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select>
        )}
        <input aria-label={kind === 'url' ? 'Start address' : kind === 'folder' ? 'Folder path' : 'Path in the repo'}
          placeholder={kind === 'url' ? 'https://docs.example.com/guide/' : kind === 'folder' ? '~/notes/runbooks' : 'docs/'}
          value={location} onChange={e => setLocation(e.target.value)} style={{ ...inputStyle, flex: '1 1 220px', width: 'auto', minHeight: 40 }} />
        {kind === 'folder' && <button className="btn-secondary btn-small" onClick={() => setPicking(true)}>Browse…</button>}
        {kind === 'url' && (
          <label style={{ ...hint, display: 'flex', alignItems: 'center', gap: 6 }}>Follow links
            <select aria-label="Link depth" style={select} value={depth} onChange={e => setDepth(Number(e.target.value))}>
              {[0, 1, 2, 3].map(d => <option key={d} value={d}>{d === 0 ? 'no' : `${d} deep`}</option>)}
            </select>
          </label>
        )}
      </div>
      {kind === 'url' && (
        <label style={{ ...hint, display: 'flex', alignItems: 'center', gap: 6 }}>
          <input type="checkbox" checked={allowPrivate} onChange={e => setAllowPrivate(e.target.checked)} />
          Allow private addresses (an internal wiki on your network or this machine)
        </label>
      )}
      {kind !== 'url' && (
        <input aria-label="Ignore" placeholder="Also ignore (optional): drafts/, *.log" value={ignore} onChange={e => setIgnore(e.target.value)}
          style={{ ...inputStyle, minHeight: 40 }} />
      )}
      <div style={hint}>
        {kind === 'folder' && 'Markdown, text, HTML, PDF and code files. node_modules and lockfiles are skipped, as is anything in the folder\'s .gitignore or .kbignore.'}
        {kind === 'repo_path' && 'Read from the default branch as committed, and refreshed when it gets new commits. Leave the path empty for the whole repo.'}
        {kind === 'url' && 'Follows links under the start address only, up to the page limit in Settings. Respects robots.txt. Local and private network addresses are refused unless you allow them.'}
      </div>
      <div><button className="btn-secondary btn-small" disabled={!ok || busy} onClick={add}>Add source</button></div>
      <FolderPicker open={picking} initialPath={location || undefined} onClose={() => setPicking(false)} onSelect={p => { setLocation(p); setPicking(false) }} />
    </div>
  )
}

/** Drop or pick files to upload. */
export function UploadBox({ onFiles, busy }: { onFiles: (files: File[]) => void; busy?: string }) {
  const [over, setOver] = useState(false)
  return (
    <label
      onDragOver={e => { e.preventDefault(); setOver(true) }}
      onDragLeave={() => setOver(false)}
      onDrop={e => { e.preventDefault(); setOver(false); onFiles(Array.from(e.dataTransfer.files)) }}
      style={{
        display: 'block', padding: '16px 14px', textAlign: 'center', cursor: 'pointer', borderRadius: 'var(--r-sm)',
        border: `var(--bw) dashed ${over ? 'var(--acc)' : 'var(--line2)'}`, background: over ? 'var(--acc-soft)' : 'transparent', ...hint,
      }}>
      {busy || 'Drop files here, or click to pick: Markdown, text, HTML, PDF or code.'}
      <input type="file" multiple hidden aria-label="Upload files" onChange={e => { onFiles(Array.from(e.target.files ?? [])); e.target.value = '' }} />
    </label>
  )
}

export function authorText(author: string): string {
  if (author === 'you') return 'you'
  if (author.startsWith('agent:')) return author.slice(6)
  return author || 'a source'
}
