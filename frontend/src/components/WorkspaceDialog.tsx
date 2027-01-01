import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Dialog, Field, inputStyle } from './primitives'
import FolderPicker from './FolderPicker'
import { KbPicker } from '../views/Knowledge/KbPicker'
import { buildContainerImage, createWorkspace, updateWorkspace, fetchGitInfo, fetchSettings, type Workspace, type ProviderInfo } from '../lib/api'

interface Props {
  workspace: Workspace | null
  onClose: () => void
  onSaved: () => void
}

/** Create/edit workspace dialog. No id field — the backend slugifies
 * one from the name.
 *
 * New workspaces are "managed" by default: agent-knots clones the repo
 * into a folder it owns under the workspaces root, and agents work
 * there rather than in the checkout you have open in your editor. The
 * alternative — pointing straight at a folder you already have — is
 * still available, and is what every workspace created before managed
 * clones existed still does.
 *
 * Editing never offers the choice: a workspace can't be converted
 * between modes, since that would mean moving or abandoning real code
 * on disk.
 *
 * Shared by the Dashboard's empty-state CTA and the Settings
 * Workspaces card, so both stay in sync automatically. */
function WorkspaceDialog({ workspace, onClose, onSaved }: Props) {
  const navigate = useNavigate()
  const [name, setName] = useState(workspace?.name || '')
  const [repository, setRepository] = useState(workspace?.repository || '')
  const [managed, setManaged] = useState(workspace ? workspace.managed : true)
  const [initGit, setInitGit] = useState(false)
  const [runtime, setRuntime] = useState(workspace?.runtime || '')
  const [containerImage, setContainerImage] = useState(workspace?.container_image || '')
  const [containerDockerfile, setContainerDockerfile] = useState(workspace?.container_dockerfile || '')
  const [containerNetwork, setContainerNetwork] = useState(workspace?.container_network || '')
  const [containerMemory, setContainerMemory] = useState(workspace?.container_memory || '')
  const [containerCpus, setContainerCpus] = useState(workspace?.container_cpus ? String(workspace.container_cpus) : '')
  const [rebuildingImage, setRebuildingImage] = useState(false)
  const [rebuildNotice, setRebuildNotice] = useState('')
  const [provider, setProvider] = useState(workspace?.provider || '')
  const [finishAction, setFinishAction] = useState(workspace?.finish_action || '')
  const [finishWhen, setFinishWhen] = useState(workspace?.finish_when || '')
  const [instructions, setInstructions] = useState(workspace?.custom_instructions || '')
  const [readRepo, setReadRepo] = useState(workspace?.read_repo_instructions ?? false)
  const [autoAssign, setAutoAssign] = useState(workspace?.auto_assign ?? false)
  const [maxConcurrent, setMaxConcurrent] = useState(workspace?.max_concurrent ?? 2)
  const [ghAvailable, setGhAvailable] = useState(true)
  const [providers, setProviders] = useState<ProviderInfo[]>([])
  const [showPicker, setShowPicker] = useState(false)
  const [githubUrl, setGithubUrl] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  // The clone runs inside the create request, so "Saving…" would
  // undersell a wait that can run to minutes on a big repo.
  const cloning = saving && !workspace && managed && !!repository.trim()

  useEffect(() => {
    fetchSettings().then(s => {
      setProviders(s.providers)
      setGhAvailable(s.finish.gh_available)
    }).catch(() => {})
  }, [])

  // Only meaningful for a path on disk — there's nothing local to
  // inspect for a URL we haven't cloned yet.
  useEffect(() => {
    const value = repository.trim()
    if (!value || isRemoteUrl(value)) { setGithubUrl(null); return }
    let cancelled = false
    fetchGitInfo(value).then(info => {
      if (!cancelled) setGithubUrl(info.github_url)
    }).catch(() => { if (!cancelled) setGithubUrl(null) })
    return () => { cancelled = true }
  }, [repository])

  const handleSave = async () => {
    setSaving(true)
    setError('')
    try {
      if (workspace) {
        // repository is omitted for a managed workspace — the backend
        // rejects repointing one, and there's nothing to change.
        await updateWorkspace(workspace.id, {
          name, runtime,
          container_image: containerImage.trim(),
          container_dockerfile: containerDockerfile.trim(),
          container_network: containerNetwork,
          container_memory: containerMemory.trim(),
          container_cpus: Number(containerCpus) || 0,
          provider, finish_action: finishAction, finish_when: finishWhen,
          custom_instructions: instructions, read_repo_instructions: readRepo,
          auto_assign: autoAssign, max_concurrent: Math.max(1, Math.min(20, maxConcurrent)),
          ...(workspace.managed ? {} : { repository }),
        })
      } else {
        if (!name.trim()) return
        await createWorkspace({
          name: name.trim(), repository, runtime,
          container_image: containerImage.trim(),
          container_dockerfile: containerDockerfile.trim(),
          container_network: containerNetwork,
          container_memory: containerMemory.trim(),
          container_cpus: Number(containerCpus) || 0,
          provider,
          finish_action: finishAction, finish_when: finishWhen,
          custom_instructions: instructions, read_repo_instructions: readRepo,
          auto_assign: autoAssign, max_concurrent: Math.max(1, Math.min(20, maxConcurrent)),
          managed, init_git: managed && !repository.trim() && initGit,
        })
      }
      onSaved()
    } catch (e) {
      // A clone can fail for entirely ordinary reasons — bad URL, no
      // auth, not a repo — and the user needs git's own words, not a
      // dialog that silently stays open.
      setError(e instanceof Error ? e.message : 'Could not create workspace')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Dialog open onClose={onClose} width={500}>
      <div style={{ fontSize: 16, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', marginBottom: 14 }}>{workspace ? `Edit ${workspace.name}` : '+ New workspace'}</div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <Field label="Name">
          <input aria-label="Workspace name" value={name} onChange={e => setName(e.target.value)} placeholder="My project" style={inputStyle} autoFocus />
        </Field>
        {!workspace && (
          <Field label="Where the agents work">
            <div style={{ display: 'flex', gap: 6 }}>
              <ModeButton
                active={managed} onClick={() => setManaged(true)}
                title="Managed copy"
                subtitle="agent-knots clones it. Your own checkout is never touched."
              />
              <ModeButton
                active={!managed} onClick={() => setManaged(false)}
                title="This folder"
                subtitle="Agents edit the folder directly, as you have it now."
              />
            </div>
          </Field>
        )}

        <Field label={managed && !workspace ? 'Repository URL or folder' : 'Folder'}>
          <div style={{ display: 'flex', gap: 6 }}>
            <input
              aria-label="Repository"
              value={repository}
              onChange={e => setRepository(e.target.value)}
              disabled={!!workspace?.managed}
              placeholder={managed && !workspace ? 'https://github.com/you/repo (optional)' : '/path/to/project (optional)'}
              style={{
                ...inputStyle, flex: 1, fontFamily: 'var(--font-mono)', fontSize: 12,
                opacity: workspace?.managed ? 0.6 : 1,
              }}
            />
            {!workspace?.managed && (
              <button onClick={() => setShowPicker(true)} style={browseBtnStyle}>📁 Browse…</button>
            )}
          </div>
          {githubUrl && (
            <a href={githubUrl} target="_blank" rel="noreferrer" style={{ fontSize: 11.5, color: 'var(--acc)', marginTop: 2 }}>
              🔗 {githubUrl.replace('https://', '')}
            </a>
          )}
          {workspace?.managed && (
            <div style={hintStyle}>
              Managed by agent-knots — this folder can't be repointed.
            </div>
          )}
          {!workspace && managed && (
            <div style={hintStyle}>
              {repository.trim() ? 'Cloned to' : 'Created at'}{' '}
              <code style={{ fontFamily: 'var(--font-mono)' }}>
                …/workspaces/{destinationName(repository, name)}/
              </code>
            </div>
          )}
        </Field>

        {/* Only for a managed workspace with nothing to clone: an empty
            folder is useful for writing, research or planning, where
            git buys nothing. Review works either way. */}
        {!workspace && managed && !repository.trim() && (
          <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5, color: 'var(--ink2)' }}>
            <input type="checkbox" checked={initGit} onChange={e => setInitGit(e.target.checked)} />
            Initialise it as a git repository
          </label>
        )}
        <Field label="Runtime">
          <select aria-label="Runtime" value={runtime} onChange={e => setRuntime(e.target.value)} style={inputStyle}>
            <option value="">(use global)</option>
            <option value="inprocess">In-process (host shell)</option>
            <option value="container">Container (Docker / Podman)</option>
          </select>
        </Field>
        {runtime !== 'inprocess' && (
          <div style={{ padding: '10px 12px', borderRadius: 'var(--r-sm)', background: 'var(--card2)', border: 'var(--bw) solid var(--line2)', display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
              <span style={{ fontSize: 12.5, fontWeight: 700, color: 'var(--ink)' }}>
                Container environment {runtime === '' && <span style={{ fontWeight: 500, color: 'var(--mut)' }}>(if global = Container)</span>}
              </span>
              {workspace && (
                <button
                  type="button"
                  onClick={() => {
                    onClose()
                    navigate(`/?ws=${encodeURIComponent(workspace.id)}`, {
                      state: {
                        draft: `Inspect the "${workspace.name}" (${workspace.id}) workspace repository and configure its container runtime (image or .agent-knots/Dockerfile, network policy, and CPU/memory caps) to fit its stack. Confirm with me before enabling bridge network or adding a Dockerfile.`,
                      },
                    })
                  }}
                  style={{ fontSize: 11.5, fontWeight: 600, color: 'var(--acc)' }}
                >
                  ✦ Configure with Lead
                </button>
              )}
            </div>
            <Field label="Image override (optional)" hint={workspace?.has_repo_dockerfile ? 'Repo Dockerfile detected — leave blank to build from it automatically.' : 'Leave blank to auto-detect .agent-knots/Dockerfile or use the global sandbox image.'}>
              <input
                aria-label="Container image"
                value={containerImage}
                onChange={e => setContainerImage(e.target.value)}
                placeholder="e.g. node:22-bookworm, rust:1-bookworm"
                style={{ ...inputStyle, fontFamily: 'var(--font-mono)', fontSize: 12 }}
              />
            </Field>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
              <Field label="Network policy">
                <select aria-label="Container network" value={containerNetwork} onChange={e => setContainerNetwork(e.target.value)} style={inputStyle}>
                  <option value="">(use global)</option>
                  <option value="isolated">Isolated (no internet, preview ok)</option>
                  <option value="bridge">Online (bridge)</option>
                  <option value="none">Air-gapped (none)</option>
                </select>
              </Field>
              <Field label="Dockerfile path (optional)">
                <input
                  aria-label="Container Dockerfile"
                  value={containerDockerfile}
                  onChange={e => setContainerDockerfile(e.target.value)}
                  placeholder=".agent-knots/Dockerfile"
                  style={{ ...inputStyle, fontFamily: 'var(--font-mono)', fontSize: 12 }}
                />
              </Field>
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
              <Field label="Memory override">
                <input aria-label="Container memory" value={containerMemory} onChange={e => setContainerMemory(e.target.value)} placeholder="global (e.g. 4g)" style={{ ...inputStyle, fontFamily: 'var(--font-mono)', fontSize: 12 }} />
              </Field>
              <Field label="CPU override">
                <input aria-label="Container CPUs" type="number" step="0.5" min="0" max="64" value={containerCpus} onChange={e => setContainerCpus(e.target.value)} placeholder="global (e.g. 4)" style={{ ...inputStyle, fontFamily: 'var(--font-mono)', fontSize: 12 }} />
              </Field>
            </div>
            {workspace?.has_repo_dockerfile && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <button
                  type="button"
                  disabled={rebuildingImage}
                  onClick={async () => {
                    setRebuildingImage(true); setRebuildNotice(''); setError('')
                    try {
                      const res = await buildContainerImage({ workspace_id: workspace.id, force: true })
                      setRebuildNotice(`Built ${res.image} in ${res.duration_s}s`)
                    } catch (e) {
                      setError(e instanceof Error ? e.message : 'Rebuild failed')
                    } finally {
                      setRebuildingImage(false)
                    }
                  }}
                  style={{ padding: '5px 10px', borderRadius: 'var(--r-sm)', fontSize: 12, fontWeight: 600, background: 'var(--card)', border: 'var(--bw) solid var(--line2)', color: 'var(--ink)' }}
                >
                  {rebuildingImage ? 'Rebuilding…' : 'Rebuild workspace image'}
                </button>
                {rebuildNotice && <span style={{ fontSize: 12, color: 'var(--ok)' }}>{rebuildNotice}</span>}
              </div>
            )}
          </div>
        )}
        {/* Not a matter of taste — which of these is right depends on
            whether the repo has a protected mainline. Merging locally
            into a protected branch simply fails on push, so the labels
            name the situation rather than the mechanism. */}
        <Field label="When a task is approved">
          <select
            aria-label="Finish action"
            value={finishAction}
            onChange={e => setFinishAction(e.target.value)}
            style={inputStyle}
          >
            <option value="">(use global default)</option>
            <option value="merge">Merge into the base branch — solo or local repo</option>
            <option value="pull_request" disabled={!ghAvailable}>
              Open a pull request — team repo{ghAvailable ? '' : ' (needs the gh CLI)'}
            </option>
            <option value="none">Leave the branch alone</option>
          </select>
        </Field>

        {finishAction !== 'none' && (
          <Field label="Do it">
            <select
              aria-label="Finish when"
              value={finishWhen}
              onChange={e => setFinishWhen(e.target.value)}
              style={inputStyle}
            >
              <option value="">(use global default)</option>
              <option value="manual">When I press the button</option>
              <option value="on_approve">Automatically, as part of approving</option>
            </select>
          </Field>
        )}

        <Field label="Provider">
          <select aria-label="Provider" value={provider} onChange={e => setProvider(e.target.value)} style={inputStyle}>
            <option value="">(use global default)</option>
            {providers.map(p => <option key={p.name} value={p.name}>{p.name} ({p.model})</option>)}
          </select>
        </Field>
        <div style={{ padding: '10px 12px', borderRadius: 'var(--r-sm)', background: 'var(--card2)', border: 'var(--bw) solid var(--line2)', display: 'flex', flexDirection: 'column', gap: 8 }}>
          <label style={{ display: 'flex', alignItems: 'flex-start', gap: 8, fontSize: 13, color: 'var(--ink)', cursor: 'pointer' }}>
            <input
              type="checkbox"
              aria-label="Auto-pick ready tasks"
              checked={autoAssign}
              onChange={e => setAutoAssign(e.target.checked)}
              style={{ marginTop: 2, accentColor: 'var(--acc)' }}
            />
            <span>
              <strong style={{ display: 'block', fontWeight: 600 }}>⚡ Auto-pick ready tasks</strong>
              <span style={{ display: 'block', fontSize: 11.5, color: 'var(--mut)', marginTop: 1 }}>
                Automatically start worker agents on Open tasks marked “Good to go” when capacity is free.
              </span>
            </span>
          </label>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, paddingLeft: 22, opacity: autoAssign ? 1 : 0.55 }}>
            <span style={{ fontSize: 12.5, color: 'var(--ink2)' }}>Max concurrent agents</span>
            <input
              aria-label="Max concurrent agents"
              type="number"
              min={1}
              max={20}
              value={maxConcurrent}
              onChange={e => setMaxConcurrent(Math.max(1, Math.min(20, Number(e.target.value) || 1)))}
              style={{ ...inputStyle, width: 72, textAlign: 'center' }}
            />
          </div>
        </div>
        <Field label="Instructions for this workspace" hint="Added to the prompt of every agent here, the lead's too.">
          <textarea
            aria-label="Workspace instructions"
            value={instructions}
            onChange={e => setInstructions(e.target.value)}
            rows={3}
            placeholder="e.g. This is a Django app. Use the existing service layer."
            style={{ ...inputStyle, resize: 'vertical', fontSize: 12.5 }}
          />
        </Field>
        <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5, color: 'var(--ink2)' }}>
          <input type="checkbox" checked={readRepo} onChange={e => setReadRepo(e.target.checked)} />
          <span>Read the repo's <code style={{ fontFamily: 'var(--font-mono)' }}>AGENTS.md</code> (or <code style={{ fontFamily: 'var(--font-mono)' }}>CLAUDE.md</code>), up to 8 KB</span>
        </label>
        {workspace && (
          <Field label="Knowledge bases" hint="Agents here get hints from these and can search them. Saved as you switch.">
            <KbPicker target={{ kind: 'workspace', workspace: workspace.id }} />
          </Field>
        )}
        {error && (
          <div style={{ fontSize: 12, color: 'var(--err)', border: 'var(--bw) solid var(--err)', padding: '8px 10px', borderRadius: 'var(--r-sm)', wordBreak: 'break-word' }}>
            {error}
          </div>
        )}

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 4 }}>
          <button onClick={onClose} style={{ padding: '7px 14px', borderRadius: 'var(--r-sm)', fontSize: 13, fontWeight: 600, color: 'var(--ink2)', background: 'var(--card2)' }}>Cancel</button>
          <button onClick={handleSave} disabled={saving || !name.trim()} style={{ padding: '7px 14px', borderRadius: 'var(--r-sm)', fontSize: 13, fontWeight: 700, background: 'var(--acc)', color: 'var(--acc-ink)', opacity: saving || !name.trim() ? 0.6 : 1 }}>
            {saving ? (cloning ? 'Cloning…' : 'Saving…') : workspace ? 'Save' : 'Create'}
          </button>
        </div>
      </div>

      <FolderPicker
        open={showPicker}
        initialPath={repository || undefined}
        onClose={() => setShowPicker(false)}
        onSelect={p => { setRepository(p); setShowPicker(false) }}
      />
    </Dialog>
  )
}

/** Mirrors gitutil.is_remote_url — only used to decide whether the
 * local git-info lookup is worth attempting. */
function isRemoteUrl(source: string): boolean {
  return /^(https?:\/\/|ssh:\/\/|git:\/\/|git@)/.test(source.trim())
}

/** Preview of the folder name a managed workspace will land in.
 * Mirrors gitutil.repo_name_from_source; only a hint, since the
 * authoritative path (including any -2 dedupe suffix) comes back in the
 * create response. */
function destinationName(repository: string, name: string): string {
  const slug = name.trim().toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'workspace'
  const source = repository.trim().replace(/\/+$/, '')
  if (!source) return slug
  const segment = (source.split('/').pop() || '').split(':').pop() || ''
  const cleaned = segment.replace(/\.git$/, '').replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^[-.]+|[-.]+$/g, '')
  return cleaned || slug
}

function ModeButton({ active, onClick, title, subtitle }: {
  active: boolean; onClick: () => void; title: string; subtitle: string
}) {
  return (
    <button
      onClick={onClick}
      aria-pressed={active}
      style={{
        flex: 1, textAlign: 'left', padding: '8px 10px', borderRadius: 'var(--r-sm)',
        background: active ? 'var(--acc-soft)' : 'var(--card2)',
        border: `var(--bw) solid ${active ? 'var(--acc)' : 'transparent'}`,
      }}
    >
      <div style={{ fontSize: 12.5, fontWeight: 700, color: active ? 'var(--acc)' : 'var(--ink)' }}>{title}</div>
      <div style={{ fontSize: 11, color: 'var(--mut)', marginTop: 2, lineHeight: 1.35 }}>{subtitle}</div>
    </button>
  )
}

const hintStyle: React.CSSProperties = {
  fontSize: 11.5, color: 'var(--mut)', marginTop: 3, wordBreak: 'break-all',
}

const browseBtnStyle: React.CSSProperties = {
  padding: '0 12px', borderRadius: 'var(--r-sm)', fontSize: 12, fontWeight: 600, color: 'var(--ink2)',
  background: 'var(--card2)', whiteSpace: 'nowrap',
}

export default WorkspaceDialog
