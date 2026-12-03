import { useCallback, useEffect, useState } from 'react'
import { Card, Seg, inputStyle } from '../../components/primitives'
import ConfirmDialog from '../../components/ConfirmDialog'
import WorkspaceDialog from '../../components/WorkspaceDialog'
import {
  cleanupMergedWorktrees, deleteWorkspace, fetchAgents, fetchSettings, fetchWorkflows, fetchWorkspaces, saveSettings, updateWorkspace,
  type AgentInfo, type WorkflowInfo, type Workspace,
} from '../../lib/api'
import { deleteBtnStyle } from './shared'
import { shortPath } from '../../lib/format'

const FINISH: { value: string; label: string }[] = [
  { value: 'pull_request', label: 'Open PR' },
  { value: 'merge', label: 'Merge' },
  { value: 'none', label: 'Leave the branch' },
]
const AFTER_MERGE: { value: string; label: string }[] = [
  { value: 'worktree_and_branch', label: 'Worktree + branch' },
  { value: 'worktree', label: 'Worktree' },
  { value: 'keep', label: 'Nothing' },
]
const FINISH_SHORT: Record<string, string> = { pull_request: 'Open PR', merge: 'Merge', none: 'Leave branch' }

export function WorkspacesCard() {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([])
  const [workflows, setWorkflows] = useState<WorkflowInfo[]>([])
  const [agents, setAgents] = useState<AgentInfo[]>([])
  const [finish, setFinish] = useState<{ action: string; when: string; gh_available: boolean; merged_cleanup: string }>({ action: 'merge', when: 'manual', gh_available: false, merged_cleanup: 'worktree_and_branch' })
  const [sweepNote, setSweepNote] = useState('')
  const [sweeping, setSweeping] = useState(false)
  const [editing, setEditing] = useState<Workspace | null>(null)
  const [showAdd, setShowAdd] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<Workspace | null>(null)
  const [deleteFiles, setDeleteFiles] = useState(false)
  const [root, setRoot] = useState('')
  const [resolvedRoot, setResolvedRoot] = useState('')

  const load = useCallback(() => {
    fetchWorkspaces(true).then(d => setWorkspaces(d.workspaces)).catch(() => {})
    fetchWorkflows().then(d => setWorkflows(d.workflows)).catch(() => {})
    fetchAgents().then(d => setAgents(d.agents)).catch(() => {})
    fetchSettings().then(s => {
      setRoot(s.workspaces.root)
      setResolvedRoot(s.workspaces.resolved_root)
      setFinish(s.finish)
    }).catch(() => {})
  }, [])
  useEffect(() => { load() }, [load])

  const sweepNow = async () => {
    setSweeping(true)
    try {
      const { cleaned } = await cleanupMergedWorktrees()
      const done = cleaned.filter(c => c.worktree_removed || c.branch_deleted).length
      const held = cleaned.filter(c => c.skipped_reason)
      setSweepNote(
        (done ? `Cleaned up after ${done} merged task${done === 1 ? '' : 's'}.` : 'Nothing merged to clean up.')
        + (held.length ? ` Left ${held.length} with uncommitted changes or in use.` : ''),
      )
    } catch (e) {
      setSweepNote(e instanceof Error ? e.message : 'Cleanup failed.')
    } finally {
      setSweeping(false)
    }
  }

  const saveDefaults = async (change: { workspaces_root?: string; finish_action?: string; finish_when?: string; merged_cleanup?: string }) => {
    await saveSettings({ default_model: '', api_key: '', base_url: '', default_mode: '', ...change })
    load()
  }

  const setArchived = async (id: string, archived: boolean) => { await updateWorkspace(id, { archived }); load() }
  const confirmDelete = async () => {
    if (!deleteTarget) return
    await deleteWorkspace(deleteTarget.id, deleteFiles && deleteTarget.managed)
    setDeleteTarget(null)
    setDeleteFiles(false)
    load()
  }

  const active = workspaces.filter(w => !w.archived)
  const archived = workspaces.filter(w => w.archived)
  const workflowOf = (w: Workspace) => workflows.find(f => f.used_by.includes(w.id)) ?? workflows.find(f => f.is_default)
  const running = (w: Workspace) => agents.filter(a => a.project_id === w.id && a.role !== 'lead' && (a.running || a.pending_question)).length

  return (
    <>
      <Card>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 6, flexWrap: 'wrap' }}>
          <div style={{ fontWeight: 600, fontSize: 16, color: 'var(--ink)', fontFamily: 'var(--font-head)', flex: 1 }}>Workspaces</div>
          <button className="btn-secondary btn-small" onClick={() => setShowAdd(true)}>+ Add workspace</button>
        </div>

        {active.length === 0 && (
          <div style={{ textAlign: 'center', padding: 12, color: 'var(--mut)', fontSize: 13 }}>No workspaces yet.</div>
        )}
        {active.map(w => {
          const wf = workflowOf(w)
          const n = running(w)
          return (
            <div key={w.id} style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', padding: '10px 0', borderTop: 'var(--bw) solid var(--line)' }}>
              <div style={{ flex: '1 1 220px', minWidth: 0 }}>
                <div style={{ fontSize: 14, fontWeight: 600, color: 'var(--ink)', overflowWrap: 'anywhere' }}>{w.name}</div>
                <div title={w.repository || undefined} style={{ fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--mut)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                  {w.repository ? shortPath(w.repository) : 'no folder'}{w.default_branch ? ` ⎇ ${w.default_branch}` : ''}
                </div>
              </div>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                {wf && <Tag>⇄ {wf.name}</Tag>}
                <Tag>{FINISH_SHORT[w.finish_action || finish.action] ?? 'Merge'}{w.finish_action ? '' : ' · default'}</Tag>
                {w.managed && <Tag>managed</Tag>}
                <Tag tone={n ? 'ok' : undefined}>{n} agent{n === 1 ? '' : 's'}</Tag>
              </div>
              <div style={{ display: 'flex', gap: 2, alignItems: 'center' }}>
                <button onClick={() => setEditing(w)} aria-label={`Settings for ${w.name}`} className="btn-ghost btn-small" style={{ color: 'var(--acc)' }}>Settings</button>
                <button onClick={() => setArchived(w.id, true)} className="btn-ghost btn-small" style={{ color: 'var(--mut)' }}>Archive</button>
                <button onClick={() => setDeleteTarget(w)} aria-label={`Delete ${w.name}`} className="btn-ghost btn-small" style={deleteBtnStyle}>✕</button>
              </div>
            </div>
          )
        })}

        {archived.length > 0 && (
          <>
            <div className="section-label" style={{ margin: '14px 0 4px' }}>Archived</div>
            {archived.map(w => (
              <div key={w.id} style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '7px 0', borderTop: 'var(--bw) solid var(--line)', opacity: 0.6 }}>
                <span style={{ fontSize: 13, color: 'var(--ink)', flex: 1 }}>{w.name}</span>
                <span title={w.repository || undefined} style={{ fontFamily: 'var(--font-mono)', fontSize: 11, color: 'var(--mut)', maxWidth: 220, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{w.repository ? shortPath(w.repository) : '—'}</span>
                <button onClick={() => setArchived(w.id, false)} className="btn-ghost btn-small" style={{ color: 'var(--acc)' }}>Unarchive</button>
                <button onClick={() => setDeleteTarget(w)} aria-label={`Delete ${w.name}`} className="btn-ghost btn-small" style={deleteBtnStyle}>✕</button>
              </div>
            ))}
          </>
        )}
      </Card>

      <Card style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
        <div style={{ fontWeight: 600, fontSize: 16, color: 'var(--ink)', fontFamily: 'var(--font-head)', marginBottom: 4 }}>Defaults for new workspaces</div>
        <div className="defaults-grid">
          <div>
            <div className="section-label" style={{ marginBottom: 6 }}>Each agent works on</div>
            <div style={{ fontSize: 13.5, color: 'var(--ink)' }}>Its own branch, in its own worktree</div>
            <div style={{ fontSize: 12, color: 'var(--mut)', marginTop: 2 }}>So agents on the same repo never step on each other or on your checkout.</div>
          </div>
          <div>
            <div className="section-label" style={{ marginBottom: 6 }}>Approved work</div>
            <Seg label="Approved work" value={finish.action} onChange={v => saveDefaults({ finish_action: v })}
              options={FINISH.filter(f => f.value !== 'pull_request' || finish.gh_available || finish.action === 'pull_request')} />
            <label style={{ display: 'flex', gap: 8, alignItems: 'center', minHeight: 40, fontSize: 13, color: 'var(--ink2)', marginTop: 4 }}>
              <input type="checkbox" checked={finish.when === 'on_approve'} disabled={finish.action === 'none'}
                onChange={e => saveDefaults({ finish_when: e.target.checked ? 'on_approve' : 'manual' })} style={{ width: 18, height: 18 }} />
              Do it as soon as you approve
            </label>
            {!finish.gh_available && <div style={{ fontSize: 12, color: 'var(--mut)' }}>Opening a PR needs the gh CLI.</div>}
          </div>
          <div style={{ gridColumn: '1 / -1' }}>
            <div className="section-label" style={{ marginBottom: 6 }}>Once a task's work is merged, remove</div>
            <Seg label="Once a task's work is merged, remove" value={finish.merged_cleanup} onChange={v => saveDefaults({ merged_cleanup: v })}
              options={AFTER_MERGE} />
            <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap', marginTop: 4 }}>
              <div style={{ fontSize: 12, color: 'var(--mut)', flex: '1 1 260px' }}>
                Applies to every workspace. Local merges tidy up straight away; merged pull requests are checked every 15 minutes. A worktree with uncommitted changes is always left alone.
              </div>
              <button className="btn-secondary btn-small" onClick={sweepNow} disabled={sweeping || finish.merged_cleanup === 'keep'}>
                {sweeping ? 'Checking…' : 'Clean up now'}
              </button>
            </div>
            {sweepNote && <div role="status" style={{ fontSize: 12, color: 'var(--ink2)', marginTop: 4 }}>{sweepNote}</div>}
          </div>
          <div style={{ gridColumn: '1 / -1' }}>
            <div className="section-label" style={{ marginBottom: 6 }}>Clone new repos into</div>
            <input
              aria-label="Workspaces root"
              value={root}
              onChange={e => setRoot(e.target.value)}
              onBlur={() => saveDefaults({ workspaces_root: root })}
              placeholder={resolvedRoot}
              style={{ ...inputStyle, fontFamily: 'var(--font-mono)', fontSize: 12.5, minHeight: 40 }}
            />
            <div style={{ fontSize: 12, color: 'var(--mut)', marginTop: 4 }}>
              Leave blank for the default ({resolvedRoot}). Existing folders stay where they are.
            </div>
          </div>
        </div>
        <div style={{ fontSize: 12, color: 'var(--mut)', marginTop: 4 }}>A workspace's own settings override these.</div>
      </Card>

      {(showAdd || editing) && (
        <WorkspaceDialog
          workspace={editing}
          onClose={() => { setShowAdd(false); setEditing(null) }}
          onSaved={() => { setShowAdd(false); setEditing(null); load() }}
        />
      )}

      <ConfirmDialog
        open={deleteTarget !== null}
        title="Delete this workspace?"
        message={deleteTarget ? deleteMessage(deleteTarget) : ''}
        confirmLabel="Delete"
        danger
        onConfirm={confirmDelete}
        onCancel={() => { setDeleteTarget(null); setDeleteFiles(false) }}
      >
        {/* Opt-in, and only offered for a managed folder — an
            unmanaged workspace's directory was never ours to remove. */}
        {deleteTarget?.managed && (
          <label style={{ display: 'flex', alignItems: 'flex-start', gap: 8, fontSize: 12.5, color: 'var(--err)', marginTop: 10 }}>
            <input type="checkbox" checked={deleteFiles} onChange={e => setDeleteFiles(e.target.checked)} style={{ marginTop: 2 }} />
            <span>
              Also delete the folder and everything in it. Any commits that were never
              pushed are gone for good.
            </span>
          </label>
        )}
      </ConfirmDialog>
    </>
  )
}

function Tag({ tone, children }: { tone?: 'ok'; children: React.ReactNode }) {
  return (
    <span style={{ fontSize: 12, fontWeight: 600, padding: '3px 8px', borderRadius: 'var(--r-sm)', whiteSpace: 'nowrap',
      background: tone === 'ok' ? 'var(--ok-soft)' : 'var(--card2)', color: tone === 'ok' ? 'var(--ok)' : 'var(--ink2)' }}>{children}</span>
  )
}

function deleteMessage(w: Workspace): string {
  const base = `Delete workspace "${w.name}"? Tasks already assigned to it are not deleted. Their agent worktrees are removed, including uncommitted changes; their branches are kept.`
  return w.managed
    ? `${base} The folder at ${w.repository} is kept unless you tick the box below.`
    : base
}
