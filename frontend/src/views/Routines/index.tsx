import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import ConfirmDialog from '../../components/ConfirmDialog'
import DeskLayout from '../../components/DeskLayout'
import { Badge, Card, Seg, Spinner, Toggle, type Tone } from '../../components/primitives'
import {
  deleteRoutine, fetchRoutineRuns, fetchRoutines, fetchWorkspaces, runRoutineNow, updateRoutine,
  type ConfigurableTool, type RoutineInfo, type RoutinePayload, type RoutineRunInfo, type Workspace,
} from '../../lib/api'
import { timeAgo } from '../../lib/format'
import { useWorkspaceScope } from '../../lib/workspaceContext'
import { RoutineDialog } from './RoutineDialog'

type Filter = 'all' | 'enabled' | 'paused' | 'failed'

const TEMPLATES: { label: string; blurb: string; payload: Partial<RoutinePayload> }[] = [
  {
    label: 'Daily workspace digest',
    blurb: 'Every weekday at 09:00 · read-only agent → Lead chat',
    payload: {
      name: 'Daily workspace digest',
      description: 'Summarize recent commits, open tasks, and anything awaiting review.',
      trigger_kind: 'cron',
      cron_expr: '0 9 * * 1-5',
      agent_mode: 'read_only',
      prompt: 'Review recent git commits, open tasks, and anything in review. Produce a concise morning brief highlighting blockers and suggested priorities.',
      delivery: 'lead',
    },
  },
  {
    label: 'Watch new commits',
    blurb: 'Git poll every 15m · read-only agent → Lead + Memory',
    payload: {
      name: 'Watch new commits',
      description: 'Inspect incoming commits and flag regressions or notable changes.',
      trigger_kind: 'git_poll',
      poll_interval_minutes: 15,
      agent_mode: 'read_only',
      prompt: 'Inspect the new commits and diff summary. Call out risky changes, missing tests, or notable architectural shifts in a short summary.',
      delivery: 'both',
    },
  },
  {
    label: 'Scheduled test check',
    blurb: 'Hourly · shell command + read-only analysis → Lead chat',
    payload: {
      name: 'Scheduled test check',
      description: 'Run the test suite and report failures with likely root causes.',
      trigger_kind: 'cron',
      cron_expr: '0 * * * *',
      command: 'pytest -q',
      agent_mode: 'read_only',
      prompt: 'If the command failed, summarize the failing tests and likely causes concisely. If all tests passed, reply with a one-line confirmation.',
      delivery: 'lead',
    },
  },
]

function formatNextRun(ts: number | null): string {
  if (!ts) return 'Not scheduled'
  const diff = ts - Date.now() / 1000
  if (diff <= 0) return 'due now'
  if (diff < 60) return `in ${Math.round(diff)}s`
  if (diff < 3600) return `in ${Math.round(diff / 60)}m`
  if (diff < 86400) return `in ${Math.round(diff / 3600)}h`
  return new Date(ts * 1000).toLocaleString(undefined, { weekday: 'short', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

function statusBadge(status: string, running: boolean): [string, Tone] {
  if (running || status === 'running') return ['● running', 'acc']
  if (status === 'ok') return ['✓ ok', 'ok']
  if (status === 'error') return ['✕ error', 'err']
  if (status === 'skipped') return ['↷ skipped', 'mut']
  return ['never run', 'mut']
}

function agentModeLabel(r: RoutineInfo): string {
  if (r.agent_mode === 'none') return 'Command only'
  if (r.agent_mode === 'read_only') return 'Read-only agent'
  if (r.agent_mode === 'worktree') return 'Worktree agent'
  return `Custom (${r.allowed_tools.length} tool${r.allowed_tools.length === 1 ? '' : 's'})`
}

function deliveryLabel(d: RoutineInfo['delivery']): string {
  if (d === 'lead') return '→ Lead'
  if (d === 'memory') return '→ Memory'
  if (d === 'both') return '→ Lead + Memory'
  return 'Log only'
}

export default function RoutinesPage() {
  const { workspace: scope } = useWorkspaceScope()
  const navigate = useNavigate()
  const [routines, setRoutines] = useState<RoutineInfo[]>([])
  const [tools, setTools] = useState<ConfigurableTool[]>([])
  const [workspaces, setWorkspaces] = useState<Workspace[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [filter, setFilter] = useState<Filter>('all')

  const [dialogOpen, setDialogOpen] = useState(false)
  const [editing, setEditing] = useState<RoutineInfo | null>(null)
  const [template, setTemplate] = useState<Partial<RoutinePayload> | null>(null)
  const [confirmDelete, setConfirmDelete] = useState<RoutineInfo | null>(null)
  const [runningIds, setRunningIds] = useState<Set<string>>(new Set())
  const [expandedId, setExpandedId] = useState<string | null>(null)
  const [runsByRoutine, setRunsByRoutine] = useState<Record<string, RoutineRunInfo[]>>({})

  const load = useCallback(async () => {
    try {
      const [r, w] = await Promise.all([fetchRoutines(scope), fetchWorkspaces()])
      setRoutines(r.routines)
      setTools(r.tools)
      setWorkspaces(w.workspaces)
      setError('')
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load routines')
    } finally {
      setLoading(false)
    }
  }, [scope])

  useEffect(() => {
    load()
    const t = setInterval(load, 10000)
    return () => clearInterval(t)
  }, [load])

  const wsName = useCallback(
    (id: string) => (id ? (workspaces.find(w => w.id === id)?.name ?? id) : 'All workspaces'),
    [workspaces],
  )

  const openCreate = (tpl?: Partial<RoutinePayload>) => {
    setEditing(null)
    setTemplate(tpl ?? null)
    setDialogOpen(true)
  }

  const openEdit = (r: RoutineInfo) => {
    setTemplate(null)
    setEditing(r)
    setDialogOpen(true)
  }

  const handleToggle = async (r: RoutineInfo, next: boolean) => {
    try {
      const updated = await updateRoutine(r.id, { enabled: next })
      setRoutines(prev => prev.map(x => (x.id === r.id ? updated : x)))
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not update routine')
    }
  }

  const handleRunNow = async (r: RoutineInfo) => {
    setRunningIds(prev => new Set(prev).add(r.id))
    setError('')
    try {
      const res = await runRoutineNow(r.id)
      if (res.routine) {
        setRoutines(prev => prev.map(x => (x.id === r.id ? res.routine! : x)))
      } else {
        await load()
      }
      setExpandedId(r.id)
      const hist = await fetchRoutineRuns(r.id, 30)
      setRunsByRoutine(prev => ({ ...prev, [r.id]: hist.runs }))
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Routine run failed')
    } finally {
      setRunningIds(prev => {
        const next = new Set(prev)
        next.delete(r.id)
        return next
      })
    }
  }

  const toggleHistory = async (r: RoutineInfo) => {
    if (expandedId === r.id) {
      setExpandedId(null)
      return
    }
    setExpandedId(r.id)
    try {
      const hist = await fetchRoutineRuns(r.id, 30)
      setRunsByRoutine(prev => ({ ...prev, [r.id]: hist.runs }))
    } catch { /* fallback to recent_runs */ }
  }

  const handleDelete = async (r: RoutineInfo) => {
    setConfirmDelete(null)
    try {
      await deleteRoutine(r.id)
      setRoutines(prev => prev.filter(x => x.id !== r.id))
      if (expandedId === r.id) setExpandedId(null)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Delete failed')
    }
  }

  const filtered = useMemo(() => routines.filter(r => {
    if (filter === 'enabled') return r.enabled
    if (filter === 'paused') return !r.enabled
    if (filter === 'failed') return r.last_status === 'error'
    return true
  }), [routines, filter])

  const enabledCount = routines.filter(r => r.enabled).length
  const failedCount = routines.filter(r => r.last_status === 'error').length

  const buildWithLead = () => {
    const draft = scope
      ? `Help me design and create a scheduled routine for ${wsName(scope)}. I want it to `
      : 'Help me design and create a scheduled routine. I want it to '
    navigate('/', { state: { draft } })
  }

  return (
    <DeskLayout scale="full">
      <div className="page-head">
        <div style={{ flex: 1, minWidth: 0 }}>
          <h1 className="page-title">Routines</h1>
          <div className="page-sub">
            {scope ? `${wsName(scope)} · ` : ''}{enabledCount} enabled · {routines.length - enabledCount} paused{failedCount ? ` · ${failedCount} failed` : ''}
          </div>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <button
            type="button"
            className="btn-secondary"
            onClick={buildWithLead}
            style={{
              borderColor: 'color-mix(in srgb, var(--acc) 45%, var(--line))',
              background: 'var(--acc-soft)',
              color: 'var(--acc)',
            }}
          >
            ✦ Build with Lead
          </button>
          <button type="button" className="btn-primary" onClick={() => openCreate()}>＋ New routine</button>
        </div>
      </div>

      {error && (
        <Card style={{ marginBottom: 14, borderColor: 'var(--err)' }}>
          <span role="alert" style={{ color: 'var(--err)', fontSize: 13 }}>{error}</span>
        </Card>
      )}

      {routines.length > 0 && (
        <div style={{ marginBottom: 14 }}>
          <Seg
            label="Filter routines"
            value={filter}
            onChange={setFilter}
            options={[
              { value: 'all', label: `All (${routines.length})` },
              { value: 'enabled', label: `Enabled (${enabledCount})` },
              { value: 'paused', label: `Paused (${routines.length - enabledCount})` },
              { value: 'failed', label: `Failed (${failedCount})` },
            ]}
          />
        </div>
      )}

      {loading ? (
        <div style={{ display: 'flex', justifyContent: 'center', padding: 48 }}><Spinner size={24} /></div>
      ) : routines.length === 0 ? (
        <Card style={{ padding: 24, display: 'flex', flexDirection: 'column', gap: 16 }}>
          <div>
            <div style={{ fontSize: 16, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', color: 'var(--ink)' }}>
              No scheduled routines yet
            </div>
            <div style={{ fontSize: 13, color: 'var(--mut)', marginTop: 4 }}>
              Schedule recurring repo checks, digests, or git-poll watchers on cron, one-shot, or commit triggers — and send results straight to Lead chat or Memory.
            </div>
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 10 }}>
            {TEMPLATES.map(t => (
              <button
                key={t.label}
                type="button"
                onClick={() => openCreate({ ...t.payload, project_id: scope })}
                style={{
                  textAlign: 'left', padding: 14, borderRadius: 'var(--r-sm)',
                  background: 'var(--card2)', border: 'var(--bw) solid var(--line2)',
                  display: 'flex', flexDirection: 'column', gap: 4,
                }}
              >
                <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink)' }}>＋ {t.label}</span>
                <span style={{ fontSize: 12, color: 'var(--mut)', lineHeight: 1.4 }}>{t.blurb}</span>
              </button>
            ))}
          </div>
        </Card>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          {filtered.map(r => {
            const busy = runningIds.has(r.id) || r.running
            const [stLabel, stTone] = statusBadge(r.last_status, busy)
            const openHist = expandedId === r.id
            const runs = runsByRoutine[r.id] ?? r.recent_runs ?? []
            return (
              <Card key={r.id} style={{ padding: 0, overflow: 'hidden', opacity: r.enabled ? 1 : 0.78 }}>
                <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12, padding: '14px 16px', flexWrap: 'wrap' }}>
                  <div style={{ flex: '1 1 280px', minWidth: 0 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                      <span style={{ fontSize: 15, fontWeight: 600, color: 'var(--ink)' }}>{r.name}</span>
                      <Badge tone={stTone}>{stLabel}</Badge>
                      <Badge tone="mut">{wsName(r.project_id)}</Badge>
                      <Badge tone="acc">{agentModeLabel(r)}</Badge>
                      <Badge tone="mut">{deliveryLabel(r.delivery)}</Badge>
                    </div>
                    {r.description && (
                      <div style={{ fontSize: 13, color: 'var(--ink2)', marginTop: 4 }}>{r.description}</div>
                    )}
                    <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', marginTop: 6, fontSize: 12, fontFamily: 'var(--font-mono)', color: 'var(--mut)' }}>
                      <span>◷ {r.trigger_label}</span>
                      <span>· next: {r.enabled ? formatNextRun(r.next_run_at) : 'paused'}</span>
                      {r.last_run_at && <span>· last: {timeAgo(r.last_run_at)}</span>}
                      {r.command && <span>· cmd: {r.command.slice(0, 40)}{r.command.length > 40 ? '…' : ''}</span>}
                    </div>
                  </div>

                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <Toggle checked={r.enabled} onChange={v => handleToggle(r, v)} small label={`Enable ${r.name}`} />
                    <button
                      type="button"
                      className="btn-secondary btn-small"
                      disabled={busy}
                      onClick={() => handleRunNow(r)}
                      style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}
                    >
                      {busy ? (<><Spinner size={12} /> Running…</>) : '▶ Run now'}
                    </button>
                    <button type="button" className="btn-ghost btn-small" onClick={() => toggleHistory(r)}>
                      {openHist ? 'Hide runs' : 'Runs'}
                    </button>
                    <button type="button" className="btn-ghost btn-small" onClick={() => openEdit(r)}>Edit</button>
                    <button
                      type="button"
                      className="btn-ghost btn-small"
                      aria-label={`Delete ${r.name}`}
                      onClick={() => setConfirmDelete(r)}
                      style={{ color: 'var(--err)' }}
                    >
                      ✕
                    </button>
                  </div>
                </div>

                {openHist && (
                  <div style={{ borderTop: 'var(--bw) solid var(--line)', background: 'var(--card2)', padding: '12px 16px', display: 'flex', flexDirection: 'column', gap: 8 }}>
                    <div style={{ fontSize: 11, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--mut)' }}>
                      Recent runs ({runs.length})
                    </div>
                    {runs.length === 0 ? (
                      <div style={{ fontSize: 12.5, color: 'var(--mut)' }}>No runs recorded yet. Click <strong>Run now</strong> to test it.</div>
                    ) : runs.map(run => {
                      const [rl, rt] = statusBadge(run.status, false)
                      const dur = run.finished_at ? `${Math.max(0.1, run.finished_at - run.started_at).toFixed(1)}s` : '…'
                      return (
                        <div
                          key={run.id}
                          style={{
                            padding: '10px 12px', borderRadius: 'var(--r-sm)',
                            background: 'var(--card)', border: 'var(--bw) solid var(--line)',
                            display: 'flex', flexDirection: 'column', gap: 4,
                          }}
                        >
                          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
                            <Badge tone={rt}>{rl}</Badge>
                            <span style={{ fontFamily: 'var(--font-mono)', color: 'var(--mut)' }}>
                              {timeAgo(run.started_at)} · {run.trigger_reason} · {dur}
                            </span>
                            {run.delivered_to.length > 0 && (
                              <span style={{ fontSize: 11.5, color: 'var(--mut)' }}>
                                delivered to {run.delivered_to.join(', ')}
                              </span>
                            )}
                            {run.session_id && (
                              <Link to={`/agent/${run.session_id}`} style={{ marginLeft: 'auto', fontSize: 12, fontWeight: 600, color: 'var(--acc)' }}>
                                View agent thread →
                              </Link>
                            )}
                          </div>
                          {run.error && <div style={{ fontSize: 12.5, color: 'var(--err)' }}>{run.error}</div>}
                          {run.output && (
                            <pre style={{
                              margin: 0, fontSize: 12, fontFamily: 'var(--font-mono)', color: 'var(--ink2)',
                              whiteSpace: 'pre-wrap', wordBreak: 'break-word', maxHeight: 160, overflowY: 'auto',
                            }}>
                              {run.output}
                            </pre>
                          )}
                        </div>
                      )
                    })}
                  </div>
                )}
              </Card>
            )
          })}
          {filtered.length === 0 && (
            <Card style={{ padding: 20, fontSize: 13, color: 'var(--mut)', textAlign: 'center' }}>
              No routines match this filter.
            </Card>
          )}
        </div>
      )}

      {dialogOpen && (
        <RoutineDialog
          key={editing?.id ?? template?.name ?? 'new'}
          open
          routine={editing}
          initialTemplate={template}
          defaultWorkspace={scope}
          workspaces={workspaces}
          tools={tools}
          onClose={() => setDialogOpen(false)}
          onSaved={() => { setDialogOpen(false); load() }}
        />
      )}

      {confirmDelete && (
        <ConfirmDialog
          open
          title={`Delete "${confirmDelete.name}"?`}
          message="This removes the routine and all of its run history."
          confirmLabel="Delete"
          danger
          onConfirm={() => handleDelete(confirmDelete)}
          onCancel={() => setConfirmDelete(null)}
        />
      )}
    </DeskLayout>
  )
}
