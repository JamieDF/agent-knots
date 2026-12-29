import { Fragment, useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import DeskLayout from '../components/DeskLayout'
import DiffView from '../components/DiffView'
import { Badge, Card, Dialog, Field, Seg, inputStyle } from '../components/primitives'
import type { Tone } from '../components/primitives/Badge'
import {
  approveReview, askReviewExplain, discardReview, explainReview, fetchReviewDiffText,
  fetchReviewDiffs, fetchReviewTasks, fetchTask, mergeTask, openTaskPullRequest, rejectReview,
  type ReviewDiff, type ReviewExplainStep, type ReviewTask, type ReviewWalkthrough,
  type TaskDetail, type TaskFinishState,
} from '../lib/api'
import { shortTaskId, timeAgo } from '../lib/format'

type QueueFilter = 'all' | 'ready' | 'attention' | 'urgent'
type DiffMode = 'unified' | 'split'

interface ReviewBanner {
  tone: 'ok' | 'mut'
  text: string
  taskId?: string
  finish?: TaskFinishState | null
}

const DIFF_MODE_KEY = 'ak.review.diffMode'

function loadSavedDiffMode(): DiffMode {
  try {
    const v = window.localStorage.getItem(DIFF_MODE_KEY)
    if (v === 'split' || v === 'unified') return v
  } catch { /* ignore */ }
  return 'unified'
}

function isTaskReady(t: ReviewTask): boolean {
  const total = t.criteria_total ?? 0
  const met = t.criteria_met ?? 0
  return total === 0 || met >= total
}

function priorityTone(p: string): Tone {
  if (p === 'urgent') return 'err'
  if (p === 'high') return 'warn'
  if (p === 'medium') return 'acc'
  return 'mut'
}

/** Staggered pulsing 3-dot ellipsis indicator for active Helper model work. */
function AnimatedDots() {
  return (
    <span className="ak-dots" aria-hidden="true">
      <span /><span /><span />
    </span>
  )
}

/** Render inline backtick spans (`foo`) as crisp monospace code pills. */
function renderInlineCode(text: string): ReactNode {
  const parts = text.split(/(`[^`]+`)/g)
  if (parts.length === 1) return text
  return parts.map((part, i) => {
    if (part.length >= 2 && part.startsWith('`') && part.endsWith('`')) {
      return (
        <code
          key={i}
          style={{
            fontFamily: 'var(--font-mono)',
            fontSize: '0.92em',
            padding: '1px 4px',
            borderRadius: 4,
            background: 'color-mix(in srgb, var(--acc) 11%, var(--card2))',
            color: 'var(--ink)',
          }}
        >
          {part.slice(1, -1)}
        </code>
      )
    }
    return <Fragment key={i}>{part}</Fragment>
  })
}

/** Review — two-part layout:
 *  1) Top Review Overview: KPI counters + collapsible filterable queue to jump straight to any task.
 *  2) Bottom Review Workbench: GitHub-style Unified/Split expandable diff viewer + collapsible brief rail. */
function Review() {
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const [queue, setQueue] = useState<ReviewTask[] | null>(null)
  const [filter, setFilter] = useState<QueueFilter>('all')
  const [queueCollapsed, setQueueCollapsed] = useState(false)
  const [banner, setBanner] = useState<ReviewBanner | null>(null)
  const [bannerError, setBannerError] = useState('')
  const [finishingBanner, setFinishingBanner] = useState(false)

  const loadQueue = useCallback(() => {
    fetchReviewTasks().then(r => setQueue(r.tasks)).catch(() => setQueue([]))
  }, [])
  useEffect(() => {
    loadQueue()
    const t = setInterval(loadQueue, 10000)
    return () => clearInterval(t)
  }, [loadQueue])

  const allTasks = useMemo(() => queue ?? [], [queue])
  const stats = useMemo(() => {
    let ready = 0
    let unmet = 0
    let urgent = 0
    let files = 0
    let added = 0
    let deleted = 0
    let branches = 0
    for (const t of allTasks) {
      if (isTaskReady(t)) ready++
      else unmet++
      if (t.priority === 'urgent') urgent++
      files += t.file_count
      added += t.added
      deleted += t.deleted
      if (t.has_repo) branches++
    }
    return { total: allTasks.length, ready, unmet, urgent, files, added, deleted, branches }
  }, [allTasks])

  const filteredQueue = useMemo(() => {
    if (filter === 'ready') return allTasks.filter(isTaskReady)
    if (filter === 'attention') return allTasks.filter(t => !isTaskReady(t) || t.priority === 'urgent')
    if (filter === 'urgent') return allTasks.filter(t => t.priority === 'urgent')
    return allTasks
  }, [allTasks, filter])

  const handleTaskCompleted = useCallback((completedId: string, nextBanner: ReviewBanner) => {
    setBannerError('')
    setBanner(nextBanner)
    const remainingFiltered = filteredQueue.filter(t => t.id !== completedId)
    const remainingAll = allTasks.filter(t => t.id !== completedId)
    const nextTask = remainingFiltered[0] ?? remainingAll[0]
    setQueue(prev => (prev ? prev.filter(t => t.id !== completedId) : prev))
    if (nextTask) navigate(`/review/${nextTask.id}`, { replace: true })
    else navigate('/review', { replace: true })
    loadQueue()
  }, [allTasks, filteredQueue, loadQueue, navigate])

  const handleBannerFinish = async () => {
    if (!banner?.taskId || !banner.finish) return
    setFinishingBanner(true)
    setBannerError('')
    try {
      if (banner.finish.finish_action === 'pull_request') await openTaskPullRequest(banner.taskId)
      else await mergeTask(banner.taskId)
      const t = await fetchTask(banner.taskId)
      setBanner({
        tone: 'ok',
        taskId: banner.taskId,
        finish: t.finish,
        text: t.merged_into
          ? `Merged “${t.title}” into ${t.merged_into}.`
          : `Opened pull request for “${t.title}”.`,
      })
    } catch (e) {
      setBannerError(e instanceof Error ? e.message : 'Could not finish this task')
    } finally {
      setFinishingBanner(false)
    }
  }

  const renderBanner = () => (
    <>
      {banner && (
        <Card style={{
          padding: '10px 14px',
          borderColor: banner.tone === 'ok' ? 'var(--ok)' : 'var(--line)',
          background: banner.tone === 'ok' ? 'var(--ok-soft)' : 'var(--card2)',
          display: 'flex',
          alignItems: 'center',
          gap: 12,
          flexWrap: 'wrap',
        }}>
          <span style={{ color: banner.tone === 'ok' ? 'var(--ok)' : 'var(--ink)', fontSize: 13, fontWeight: 600, flex: 1 }}>
            {banner.tone === 'ok' ? '✓ ' : ''}{banner.text}
          </span>
          {banner.taskId && (
            <Link to={`/tasks/${banner.taskId}`} style={{ fontSize: 12, fontWeight: 600, color: 'var(--acc)' }}>
              View task
            </Link>
          )}
          {banner.finish?.has_repo && banner.finish.commits_ahead > 0 && banner.finish.finish_action !== 'none' && (
            <button type="button" className="btn-primary btn-small" onClick={handleBannerFinish} disabled={finishingBanner}>
              {finishingBanner ? '…' : banner.finish.finish_action === 'pull_request' ? 'Open pull request' : `Merge into ${banner.finish.base}`}
            </button>
          )}
          <button
            type="button"
            aria-label="Dismiss notice"
            onClick={() => { setBanner(null); setBannerError('') }}
            style={{ background: 'transparent', border: 'none', color: 'var(--mut)', cursor: 'pointer', fontSize: 14, padding: '2px 6px' }}
          >
            ✕
          </button>
        </Card>
      )}
      {bannerError && (
        <Card style={{ padding: '10px 14px', borderColor: 'var(--err)', color: 'var(--err)', fontSize: 13 }}>
          {bannerError}
        </Card>
      )}
    </>
  )

  if (queue === null && !id) return <DeskLayout><Card>Loading…</Card></DeskLayout>

  // If the URL points to a task that's no longer in the review queue (e.g. just approved),
  // fall through cleanly to the next waiting task rather than showing stale review controls.
  const idInQueue = id ? allTasks.some(t => t.id === id) : false
  const activeId = (idInQueue ? id : undefined) ?? filteredQueue[0]?.id ?? allTasks[0]?.id
  if (!activeId) {
    return (
      <DeskLayout scale="full">
        <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          <div className="page-head" style={{ marginBottom: 0 }}>
            <h1 className="page-title">Review</h1>
          </div>
          {renderBanner()}
          <Card style={{ textAlign: 'center', color: 'var(--mut)', fontSize: 13.5, padding: 32 }}>
            Nothing waiting on review. Tasks land here when an agent finishes and moves them to Review.
          </Card>
        </div>
      </DeskLayout>
    )
  }

  const activeEntry = allTasks.find(t => t.id === activeId)
  const attentionCount = allTasks.filter(t => !isTaskReady(t) || t.priority === 'urgent').length

  const selectTask = (taskId: string) => {
    navigate(`/review/${taskId}`)
  }

  const filterButtons: { id: QueueFilter; label: string }[] = [
    { id: 'all', label: `All (${stats.total})` },
    { id: 'ready', label: `Ready (${stats.ready})` },
    { id: 'attention', label: `Needs attention (${attentionCount})` },
    ...(stats.urgent > 0 ? [{ id: 'urgent' as const, label: `Urgent (${stats.urgent})` }] : []),
  ]

  return (
    <DeskLayout scale="full">
      <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
        {/* ── PART 1: REVIEW OVERVIEW + COLLAPSIBLE JUMP QUEUE ─────────────── */}
        <section style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div className="page-head" style={{ marginBottom: 0 }}>
            <div>
              <h1 className="page-title">Review</h1>
              <div className="page-sub">
                {stats.total} waiting · {stats.files} changed file{stats.files === 1 ? '' : 's'}
                {stats.unmet > 0 ? ` · ${stats.unmet} with unmet criteria` : ''}
              </div>
            </div>
          </div>

          {renderBanner()}

          {/* 4 KPI Summary Cards */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(175px, 1fr))', gap: 10 }}>
            <Card style={{ padding: '12px 14px' }}>
              <div style={{ fontSize: 11.5, color: 'var(--mut)', fontWeight: 500 }}>Waiting on review</div>
              <div style={{ fontSize: 24, fontWeight: 700, fontFamily: 'var(--font-head)', lineHeight: 1.2, marginTop: 2, fontVariantNumeric: 'tabular-nums' }}>
                {stats.total}
              </div>
              <div style={{ fontSize: 11.5, color: 'var(--mut)', marginTop: 2 }}>
                {stats.urgent > 0 ? `${stats.urgent} urgent · ` : ''}{stats.files} file{stats.files === 1 ? '' : 's'}
              </div>
            </Card>

            <Card style={{ padding: '12px 14px' }}>
              <div style={{ fontSize: 11.5, color: 'var(--mut)', fontWeight: 500 }}>Ready to approve</div>
              <div style={{ fontSize: 24, fontWeight: 700, fontFamily: 'var(--font-head)', lineHeight: 1.2, marginTop: 2, color: 'var(--ok)', fontVariantNumeric: 'tabular-nums' }}>
                {stats.ready}
              </div>
              <div style={{ fontSize: 11.5, color: 'var(--mut)', marginTop: 2 }}>All criteria met</div>
            </Card>

            <Card style={{ padding: '12px 14px' }}>
              <div style={{ fontSize: 11.5, color: 'var(--mut)', fontWeight: 500 }}>Needs attention</div>
              <div style={{ fontSize: 24, fontWeight: 700, fontFamily: 'var(--font-head)', lineHeight: 1.2, marginTop: 2, color: stats.unmet > 0 ? 'var(--warn-ink)' : 'var(--mut)', fontVariantNumeric: 'tabular-nums' }}>
                {stats.unmet}
              </div>
              <div style={{ fontSize: 11.5, color: 'var(--mut)', marginTop: 2 }}>Unmet criteria</div>
            </Card>

            <Card style={{ padding: '12px 14px' }}>
              <div style={{ fontSize: 11.5, color: 'var(--mut)', fontWeight: 500 }}>Total diff volume</div>
              <div style={{ fontSize: 20, fontWeight: 700, fontFamily: 'var(--font-mono)', lineHeight: 1.4, marginTop: 2, fontVariantNumeric: 'tabular-nums' }}>
                <span style={{ color: 'var(--ok)' }}>+{stats.added}</span>{' '}
                <span style={{ color: 'var(--err)' }}>−{stats.deleted}</span>
              </div>
              <div style={{ fontSize: 11.5, color: 'var(--mut)', marginTop: 2 }}>
                Across {stats.branches} repo branch{stats.branches === 1 ? '' : 'es'}
              </div>
            </Card>
          </div>

          {/* Filterable Jump Queue */}
          <Card style={{ padding: 0, overflow: 'hidden' }}>
            <div style={{
              padding: '10px 14px',
              borderBottom: queueCollapsed ? 'none' : '1px solid var(--line)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 10,
              flexWrap: 'wrap',
              background: 'var(--card2)',
            }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <span className="section-label" style={{ margin: 0 }}>Review queue</span>
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                  {filterButtons.map(b => {
                    const active = filter === b.id
                    return (
                      <button
                        key={b.id}
                        type="button"
                        onClick={() => setFilter(b.id)}
                        style={{
                          padding: '3px 10px',
                          borderRadius: 999,
                          fontSize: 12,
                          fontWeight: active ? 600 : 500,
                          border: `1px solid ${active ? 'var(--acc)' : 'var(--line)'}`,
                          background: active ? 'var(--acc)' : 'var(--card)',
                          color: active ? 'var(--acc-ink, #fff)' : 'var(--ink2)',
                          cursor: 'pointer',
                        }}
                      >
                        {b.label}
                      </button>
                    )
                  })}
                </div>
              </div>
              <button
                type="button"
                onClick={() => setQueueCollapsed(c => !c)}
                style={{ fontSize: 12, fontWeight: 600, color: 'var(--acc)', background: 'transparent', border: 'none', cursor: 'pointer', padding: '2px 4px' }}
              >
                {queueCollapsed ? `Expand queue (${filteredQueue.length}) ▾` : 'Collapse queue ▴'}
              </button>
            </div>

            {!queueCollapsed && (
              filteredQueue.length === 0 ? (
                <div style={{ padding: 18, fontSize: 13, color: 'var(--mut)', textAlign: 'center' }}>
                  No tasks match this filter.
                </div>
              ) : (
                <div role="list" aria-label="Tasks waiting on review" style={{ maxHeight: 272, overflowY: 'auto' }}>
                  {filteredQueue.map((item, idx) => {
                    const active = item.id === activeId
                    const ready = isTaskReady(item)
                    const totalCrit = item.criteria_total ?? 0
                    const metCrit = item.criteria_met ?? 0
                    const who = item.session_name || item.last_author
                    return (
                      <button
                        key={item.id}
                        type="button"
                        role="listitem"
                        aria-current={active ? 'true' : undefined}
                        onClick={() => selectTask(item.id)}
                        style={{
                          width: '100%',
                          textAlign: 'left',
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          gap: 12,
                          flexWrap: 'wrap',
                          padding: '10px 14px',
                          border: 'none',
                          borderTop: idx === 0 ? 'none' : '1px solid var(--line)',
                          borderLeft: `3px solid ${active ? 'var(--acc)' : 'transparent'}`,
                          background: active ? 'color-mix(in srgb, var(--acc) 9%, var(--card))' : 'var(--card)',
                          cursor: 'pointer',
                        }}
                      >
                        <div style={{ flex: 1, minWidth: 220 }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 7, flexWrap: 'wrap' }}>
                            <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11.5, color: 'var(--mut)' }}>#{shortTaskId(item.id)}</span>
                            <span style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink)' }}>{item.title}</span>
                            {item.project_name && <Badge tone="mut">{item.project_name}</Badge>}
                            {item.has_uncommitted && <Badge tone="acc">unstaged</Badge>}
                          </div>
                          <div style={{ fontSize: 12, color: 'var(--mut)', marginTop: 2, display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
                            {who && <span>{who}</span>}
                            {item.has_repo && item.branch && (
                              <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11.5 }}>⎇ {item.branch}</span>
                            )}
                            {item.updated_at ? <span>{timeAgo(item.updated_at)}</span> : null}
                          </div>
                        </div>

                        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0, flexWrap: 'wrap' }}>
                          <Badge tone={priorityTone(item.priority)}>{item.priority}</Badge>
                          {item.has_repo ? (
                            <span style={{ fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--mut)' }}>
                              {item.file_count}f{' '}
                              <span style={{ color: 'var(--ok)' }}>+{item.added}</span>{' '}
                              <span style={{ color: 'var(--err)' }}>−{item.deleted}</span>
                            </span>
                          ) : (
                            <span style={{ fontSize: 11.5, color: 'var(--mut)' }}>no repo</span>
                          )}
                          {totalCrit > 0 && (
                            <Badge tone={ready ? 'ok' : 'warn'}>
                              {metCrit}/{totalCrit} {ready ? '✓' : '!'}
                            </Badge>
                          )}
                        </div>
                      </button>
                    )
                  })}
                </div>
              )
            )}
          </Card>
        </section>

        {/* ── PART 2: ACTIVE REVIEW WORKBENCH ──────────────────────────────── */}
        <ReviewWorkbench
          key={activeId}
          taskId={activeId}
          entry={activeEntry}
          onCompleted={handleTaskCompleted}
        />
      </div>
    </DeskLayout>
  )
}

function ReviewWorkbench({
  taskId,
  entry,
  onCompleted,
}: {
  taskId: string
  entry?: ReviewTask
  onCompleted: (taskId: string, banner: ReviewBanner) => void
}) {
  const [task, setTask] = useState<TaskDetail | null>(null)
  const [diffs, setDiffs] = useState<ReviewDiff[]>([])
  const [hasRepo, setHasRepo] = useState(true)
  const [branch, setBranch] = useState<string | null>(null)
  const [approved, setApproved] = useState<Set<string>>(new Set())
  const [selected, setSelected] = useState<string | null>(null)
  const [diffText, setDiffText] = useState<Record<string, string>>({})
  const [diffMode, setDiffMode] = useState<DiffMode>(loadSavedDiffMode)
  const [fullFile, setFullFile] = useState(false)
  const [wrapLines, setWrapLines] = useState(true)
  const [briefOpen, setBriefOpen] = useState(() => loadSavedDiffMode() !== 'split' || window.innerWidth >= 1440)
  const [rightTab, setRightTab] = useState<'brief' | 'explain'>('brief')
  const [walkthrough, setWalkthrough] = useState<ReviewWalkthrough | null>(null)
  const [explainLoading, setExplainLoading] = useState(false)
  const [explainError, setExplainError] = useState('')
  const [activeStepIdx, setActiveStepIdx] = useState<number | null>(null)
  const [qaTurns, setQaTurns] = useState<{ q: string; a: string; suggestion: string }[]>([])
  const [qaInput, setQaInput] = useState('')
  const [qaPending, setQaPending] = useState('')
  const [qaLoading, setQaLoading] = useState(false)
  const [qaError, setQaError] = useState('')
  const [rejectTarget, setRejectTarget] = useState<'all' | string | null>(null)
  const [reason, setReason] = useState('')
  const [discarding, setDiscarding] = useState(false)
  const [error, setError] = useState('')
  const [sending, setSending] = useState(false)
  const [approving, setApproving] = useState(false)

  const loadWalkthrough = useCallback((refresh = false) => {
    setExplainLoading(true)
    setExplainError('')
    explainReview(taskId, refresh)
      .then(res => {
        setWalkthrough(res)
        if (refresh) setActiveStepIdx(null)
      })
      .catch(e => setExplainError(e instanceof Error ? e.message : 'Could not generate walkthrough'))
      .finally(() => setExplainLoading(false))
  }, [taskId])

  const openExplainTab = () => {
    setBriefOpen(true)
    setRightTab('explain')
    if (!walkthrough && !explainLoading) loadWalkthrough(false)
  }

  const handleSelectStep = (idx: number, step: ReviewExplainStep) => {
    if (activeStepIdx === idx) {
      setActiveStepIdx(null)
      return
    }
    setActiveStepIdx(idx)
    if (step.file && diffs.some(d => d.file === step.file)) {
      setSelected(step.file)
    }
  }

  const handleAskQuestion = async (e: React.FormEvent) => {
    e.preventDefault()
    const q = qaInput.trim()
    if (!q || qaLoading) return
    setQaLoading(true)
    setQaPending(q)
    setQaInput('')
    setQaError('')
    try {
      const res = await askReviewExplain(
        taskId,
        q,
        selected ?? '',
        qaTurns.map(({ q: prevQ, a: prevA }) => ({ q: prevQ, a: prevA })),
      )
      setQaTurns(prev => [...prev, { q, a: res.answer, suggestion: res.suggested_change_request }])
    } catch (err) {
      setQaError(err instanceof Error ? err.message : 'Could not answer question')
      setQaInput(q)
    } finally {
      setQaPending('')
      setQaLoading(false)
    }
  }

  const openPrefilledChangeRequest = (file: string, note: string) => {
    const target = file && diffs.some(d => d.file === file) ? file : 'all'
    setRejectTarget(target)
    setReason(note)
  }

  const handleDiffMode = (m: DiffMode) => {
    setDiffMode(m)
    try { window.localStorage.setItem(DIFF_MODE_KEY, m) } catch { /* ignore */ }
    // Give Split view maximum horizontal room on standard desktop screens;
    // the user can still re-open the brief rail with one click.
    if (m === 'split' && window.innerWidth < 1440) setBriefOpen(false)
    if (m === 'unified') setBriefOpen(true)
  }

  const load = useCallback(() => {
    fetchTask(taskId).then(setTask).catch(() => {})
    fetchReviewDiffs(taskId).then(r => {
      setDiffs(r.diffs); setHasRepo(r.has_repo); setBranch(r.branch)
      setSelected(s => (s && r.diffs.some(d => d.file === s) ? s : r.diffs[0]?.file ?? null))
    }).catch(() => {})
  }, [taskId])
  useEffect(() => { load() }, [load])

  // Fetch full-file unified diff (`full=true`) so GitHub-style inline context
  // expansion AND one-click "Show full file" work instantaneously in both Unified & Split.
  useEffect(() => {
    if (selected && diffText[selected] === undefined) {
      fetchReviewDiffText(taskId, selected, true)
        .then(r => setDiffText(p => ({ ...p, [selected]: r.diff })))
        .catch(() => {})
    }
  }, [selected, taskId, diffText])

  const pending = diffs.filter(d => !approved.has(d.file))
  const perFile = hasRepo && pending.length > 0

  const approve = async (file?: string) => {
    setError('')
    setApproving(true)
    try {
      const keepOpen = !!file && pending.some(p => p.file !== file)
      const res = await approveReview(taskId, file, keepOpen)
      const justApproved = file ? [file] : pending.map(p => p.file)
      setApproved(prev => new Set([...prev, ...justApproved]))
      setSelected(pending.find(p => !justApproved.includes(p.file))?.file ?? null)
      setDiffText(prev => Object.fromEntries(Object.entries(prev).filter(([f]) => !justApproved.includes(f))))
      if (res.task_status === 'done') {
        const updated = await fetchTask(taskId).catch(() => null)
        const title = updated?.title ?? task?.title ?? `#${shortTaskId(taskId)}`
        onCompleted(taskId, {
          tone: 'ok',
          taskId,
          finish: updated?.finish ?? null,
          text: updated?.merged_into
            ? `Approved “${title}” and merged into ${updated.merged_into}.`
            : hasRepo
              ? `Approved “${title}” — changes committed and moved to Done.`
              : `Approved “${title}” — moved to Done.`,
        })
        return
      }
      if (res.done_error) {
        setError(res.done_error)
      }
      load()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Approve failed. The workspace may have changed branch; refresh and retry.')
    } finally {
      setApproving(false)
    }
  }

  const submitReject = async () => {
    if (!rejectTarget || !reason.trim()) return
    setSending(true); setError('')
    try {
      await rejectReview(taskId, reason.trim(), [...approved], rejectTarget === 'all' ? undefined : rejectTarget)
      const title = task?.title ?? `#${shortTaskId(taskId)}`
      onCompleted(taskId, {
        tone: 'mut',
        taskId,
        text: `Sent “${title}” back to In Progress with your review notes.`,
      })
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not send it back')
      setSending(false)
    }
  }

  const submitDiscard = async () => {
    setSending(true); setError('')
    try {
      await discardReview(taskId)
      const title = task?.title ?? `#${shortTaskId(taskId)}`
      onCompleted(taskId, {
        tone: 'mut',
        text: `Discarded branch and abandoned “${title}”.`,
      })
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not delete the branch')
      setDiscarding(false)
      setSending(false)
    }
  }

  if (!task) return <Card>Loading review…</Card>

  const action = task.finish?.finish_action
  const thenWhat = action === 'pull_request' ? 'Open PR' : action === 'merge' ? 'Merge' : ''
  const lastProgress = task.progress[task.progress.length - 1]?.entry
  const metCount = task.acceptance_criteria.filter(c => task.criteria_met.includes(c)).length
  const sel = diffs.find(d => d.file === selected)
  const baseLabel = `Before (${task.finish?.base || 'main'})`
  const activeStep = activeStepIdx !== null && walkthrough ? walkthrough.steps[activeStepIdx] ?? null : null
  const highlightLines = activeStep && (!activeStep.file || activeStep.file === selected) && activeStep.start_line !== null
    ? { start: activeStep.start_line, end: activeStep.end_line ?? activeStep.start_line }
    : null
  // When there are no file diffs (e.g. non-git workspace), the diff toolbar is hidden,
  // so always show the brief rail so criteria & agent summary remain visible.
  const showBrief = briefOpen || diffs.length === 0

  return (
    <Card style={{ padding: 0, overflow: 'hidden' }}>
      {/* Workbench Header + Primary Actions */}
      <div style={{
        padding: '14px 16px',
        background: 'var(--card2)',
        borderBottom: '1px solid var(--line)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        gap: 14,
        flexWrap: 'wrap',
      }}>
        <div style={{ flex: '1 1 320px', minWidth: 240 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span style={{ fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--mut)' }}>#{shortTaskId(task.id)}</span>
            <Link to={`/tasks/${task.id}`} style={{ fontSize: 15.5, fontWeight: 700, fontFamily: 'var(--font-head)', color: 'var(--ink)', textDecoration: 'none' }}>
              {task.title}
            </Link>
            <Badge tone={priorityTone(task.priority)}>{task.priority}</Badge>
          </div>
          <div style={{ fontSize: 12, color: 'var(--mut)', marginTop: 3, display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            {entry?.session_name ? (
              <span>
                by {entry.session_id ? <Link to={`/agent/${entry.session_id}`}>{entry.session_name}</Link> : entry.session_name}
              </span>
            ) : task.progress[task.progress.length - 1]?.caller ? (
              <span>by {task.progress[task.progress.length - 1].caller}</span>
            ) : null}
            {(branch || task.branch) && (
              <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11.5 }}>⎇ {branch || task.branch}</span>
            )}
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <button type="button" className="btn-primary btn-small" disabled={approving} onClick={() => approve()}>
            {approving ? 'Approving…' : perFile && diffs.length > 1 ? `Approve all ${pending.length} files` : 'Approve'}
          </button>
          <button type="button" className="btn-secondary btn-small" disabled={approving} onClick={() => { setRejectTarget('all'); setReason('') }}>
            Request changes
          </button>
          <button type="button" className="btn-ghost btn-small" disabled={approving} style={{ color: 'var(--err)' }} onClick={() => setDiscarding(true)}>
            {hasRepo ? 'Discard branch' : 'Abandon task'}
          </button>
        </div>
      </div>

      {/* Error banner */}
      {error && (
        <div role="alert" style={{ padding: '10px 16px', borderBottom: '1px solid var(--line)', background: 'color-mix(in srgb, var(--err) 10%, var(--card))', color: 'var(--err)', fontSize: 13 }}>
          {error}
        </div>
      )}

      {/* Diff Controls Toolbar (File Tabs + Unified/Split + Full File + Brief Toggle) */}
      {diffs.length > 0 && (
        <div style={{
          padding: '10px 16px',
          borderBottom: '1px solid var(--line)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 12,
          flexWrap: 'wrap',
        }}>
          <div role="tablist" aria-label="Changed files" style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            {diffs.map(d => {
              const on = d.file === selected
              const done = approved.has(d.file)
              return (
                <button
                  key={d.file}
                  type="button"
                  role="tab"
                  aria-selected={on}
                  onClick={() => setSelected(d.file)}
                  style={{
                    minHeight: 34,
                    padding: '4px 10px',
                    borderRadius: 'var(--r-sm)',
                    fontFamily: 'var(--font-mono)',
                    fontSize: 12,
                    border: `1px solid ${on ? 'var(--acc)' : 'var(--line)'}`,
                    background: on ? 'var(--acc-soft)' : 'var(--card)',
                    color: on ? 'var(--acc)' : 'var(--ink)',
                    textDecoration: done ? 'line-through' : undefined,
                    opacity: done ? 0.72 : 1,
                    cursor: 'pointer',
                  }}
                >
                  {d.file}{' '}
                  <span style={{ color: 'var(--ok)' }}>+{d.added}</span>{' '}
                  <span style={{ color: 'var(--err)' }}>−{d.deleted}</span>
                  {done ? ' ✓' : ''}
                </button>
              )
            })}
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <Seg
              label="Diff layout"
              value={diffMode}
              onChange={handleDiffMode}
              options={[
                { value: 'unified', label: 'Unified' },
                { value: 'split', label: 'Split' },
              ]}
            />
            <button
              type="button"
              aria-pressed={fullFile}
              onClick={() => setFullFile(v => !v)}
              style={{
                minHeight: 34,
                padding: '0 11px',
                borderRadius: 'var(--r-sm)',
                fontSize: 12,
                fontWeight: 600,
                whiteSpace: 'nowrap',
                border: `1px solid ${fullFile ? 'var(--acc)' : 'var(--line)'}`,
                background: fullFile ? 'var(--acc)' : 'var(--card)',
                color: fullFile ? 'var(--acc-ink, #fff)' : 'var(--ink)',
                cursor: 'pointer',
              }}
            >
              {fullFile ? '✓ Full file' : 'Full file'}
            </button>
            <button
              type="button"
              aria-pressed={wrapLines}
              onClick={() => setWrapLines(v => !v)}
              style={{
                minHeight: 34,
                padding: '0 11px',
                borderRadius: 'var(--r-sm)',
                fontSize: 12,
                fontWeight: 600,
                whiteSpace: 'nowrap',
                border: `1px solid ${wrapLines ? 'var(--acc)' : 'var(--line)'}`,
                background: wrapLines ? 'var(--acc-soft)' : 'var(--card)',
                color: wrapLines ? 'var(--acc)' : 'var(--ink2)',
                cursor: 'pointer',
              }}
            >
              {wrapLines ? '✓ Wrap' : 'Wrap'}
            </button>
            <button
              type="button"
              aria-pressed={showBrief && rightTab === 'explain'}
              onClick={() => {
                if (showBrief && rightTab === 'explain') setRightTab('brief')
                else openExplainTab()
              }}
              style={{
                minHeight: 34,
                padding: '0 11px',
                borderRadius: 'var(--r-sm)',
                fontSize: 12,
                fontWeight: 600,
                whiteSpace: 'nowrap',
                display: 'inline-flex',
                alignItems: 'center',
                gap: 6,
                border: `1px solid ${showBrief && rightTab === 'explain' ? 'var(--acc)' : 'color-mix(in srgb, var(--acc) 45%, var(--line))'}`,
                background: showBrief && rightTab === 'explain' ? 'var(--acc)' : 'var(--acc-soft)',
                color: showBrief && rightTab === 'explain' ? 'var(--acc-ink, #fff)' : 'var(--acc)',
                cursor: 'pointer',
              }}
            >
              {explainLoading ? <>✦ Explaining <AnimatedDots /></> : '✦ Walkthrough'}
            </button>
            <button
              type="button"
              aria-pressed={briefOpen}
              onClick={() => setBriefOpen(o => !o)}
              style={{
                minHeight: 34,
                padding: '0 11px',
                borderRadius: 'var(--r-sm)',
                fontSize: 12,
                fontWeight: 600,
                whiteSpace: 'nowrap',
                border: `1px solid ${briefOpen ? 'var(--line)' : 'var(--acc)'}`,
                background: briefOpen ? 'var(--card)' : 'var(--acc-soft)',
                color: briefOpen ? 'var(--ink2)' : 'var(--acc)',
                cursor: 'pointer',
              }}
            >
              {briefOpen ? 'Hide panel' : 'Show panel'}
            </button>
          </div>
        </div>
      )}

      {/* Main Content: Diff Viewer Left + Optional Collapsible Brief Rail Right */}
      <div className={showBrief ? 'review-layout' : undefined} style={{ gap: 0 }}>
        <div style={{ flex: 1, minWidth: 0, width: '100%', padding: 16 }}>
          {diffs.length === 0 ? (
            <div style={{ fontSize: 13, color: 'var(--mut)', lineHeight: 1.6, padding: '8px 2px' }}>
              {hasRepo
                ? 'Nothing has changed on this branch since it started, committed or not. Approve to close the task, or request changes to send it back.'
                : "This workspace isn't a git repository, so there are no file diffs. Check the criteria and the agent's summary, then approve or request changes."}
            </div>
          ) : (
            <>
              <div style={{ fontSize: 12, color: 'var(--mut)', marginBottom: 10, display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                <span style={{ flex: 1 }}>
                  <strong style={{ fontFamily: 'var(--font-mono)', color: 'var(--ink)' }}>{selected}</strong>
                  {' · '}
                  {perFile ? `${pending.length} file${pending.length === 1 ? '' : 's'} pending` : 'All files approved'}
                  {sel && ` · ${sel.committed ? 'committed on branch' : 'uncommitted — approving commits it'}`}
                </span>
                {sel && !approved.has(sel.file) && diffs.length > 1 && (
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    <button type="button" className="btn-ghost btn-small" onClick={() => approve(sel.file)}>Approve this file</button>
                    <button type="button" className="btn-ghost btn-small" onClick={() => { setRejectTarget(sel.file); setReason('') }}>
                      Request changes to this file
                    </button>
                  </div>
                )}
              </div>

              <DiffView
                text={selected ? diffText[selected] : undefined}
                filename={selected ?? undefined}
                mode={diffMode}
                fullFile={fullFile}
                wrapLines={wrapLines}
                highlightLines={highlightLines}
                expandable
                resetKey={`${taskId}:${selected ?? ''}`}
                beforeLabel={baseLabel}
                afterLabel={selected ? `After (${selected})` : 'After'}
              />
            </>
          )}
        </div>

        {showBrief && (
          <aside
            className="review-side"
            style={{
              width: rightTab === 'explain' ? 340 : 290,
              borderLeft: '1px solid var(--line)',
              background: 'var(--card)',
              display: 'flex',
              flexDirection: 'column',
            }}
          >
            {/* Pattern 2 Rail Switcher: Brief | ✦ Explain */}
            <div style={{
              padding: 10,
              borderBottom: '1px solid var(--line)',
              background: 'var(--card2)',
              display: 'grid',
              gridTemplateColumns: '1fr 1fr',
              gap: 6,
            }}>
              <button
                type="button"
                aria-pressed={rightTab === 'brief'}
                onClick={() => setRightTab('brief')}
                style={{
                  minHeight: 32,
                  padding: '4px 8px',
                  borderRadius: 'var(--r-sm)',
                  fontSize: 12,
                  fontWeight: 600,
                  cursor: 'pointer',
                  border: `1px solid ${rightTab === 'brief' ? 'var(--acc)' : 'var(--line)'}`,
                  background: rightTab === 'brief' ? 'var(--acc)' : 'var(--card)',
                  color: rightTab === 'brief' ? 'var(--acc-ink, #fff)' : 'var(--ink2)',
                }}
              >
                Brief{task.acceptance_criteria.length > 0 ? ` · ${metCount}/${task.acceptance_criteria.length}` : ''}
              </button>
              <button
                type="button"
                aria-pressed={rightTab === 'explain'}
                onClick={openExplainTab}
                style={{
                  minHeight: 32,
                  padding: '4px 8px',
                  borderRadius: 'var(--r-sm)',
                  fontSize: 12,
                  fontWeight: 600,
                  cursor: 'pointer',
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: 6,
                  border: `1px solid ${rightTab === 'explain' ? 'var(--acc)' : 'var(--line)'}`,
                  background: rightTab === 'explain' ? 'var(--acc)' : 'var(--card)',
                  color: rightTab === 'explain' ? 'var(--acc-ink, #fff)' : 'var(--acc)',
                }}
              >
                {explainLoading || qaLoading ? <>✦ Working <AnimatedDots /></> : '✦ Explain'}
              </button>
            </div>

            {rightTab === 'brief' ? (
              <div style={{ padding: 16 }}>
                {task.acceptance_criteria.length > 0 && (
                  <div style={{ marginBottom: 16 }}>
                    <div className="section-label">Acceptance criteria · {metCount}/{task.acceptance_criteria.length}</div>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginTop: 8 }}>
                      {task.acceptance_criteria.map(c => {
                        const met = task.criteria_met.includes(c)
                        return (
                          <div key={c} style={{ display: 'flex', gap: 8, alignItems: 'flex-start', fontSize: 12.5, lineHeight: 1.45 }}>
                            <Badge tone={met ? 'ok' : 'warn'}>{met ? '✓' : '!'}</Badge>
                            <span style={{ color: 'var(--ink)' }}>
                              {c}
                              {met ? '' : <span style={{ color: 'var(--warn-ink)', fontWeight: 600 }}> · not met</span>}
                            </span>
                          </div>
                        )
                      })}
                    </div>
                  </div>
                )}

                {lastProgress && (
                  <div style={{ marginBottom: 16, paddingTop: task.acceptance_criteria.length > 0 ? 14 : 0, borderTop: task.acceptance_criteria.length > 0 ? '1px solid var(--line)' : 'none' }}>
                    <div className="section-label">Agent summary</div>
                    <div style={{ marginTop: 6, fontSize: 12.5, lineHeight: 1.55, color: 'var(--ink)' }}>{lastProgress}</div>
                  </div>
                )}

                <div style={{
                  paddingTop: (task.acceptance_criteria.length > 0 || lastProgress) ? 14 : 0,
                  borderTop: (task.acceptance_criteria.length > 0 || lastProgress) ? '1px solid var(--line)' : 'none',
                  fontSize: 12,
                  color: 'var(--mut)',
                  lineHeight: 1.55,
                }}>
                  {hasRepo ? 'Approving commits pending changes and moves the task to Done.' : 'Approving moves the task to Done.'}
                  {thenWhat && <> This workspace then finishes tasks with “{thenWhat}”.</>}
                </div>
              </div>
            ) : (
              <div style={{ padding: 14, display: 'flex', flexDirection: 'column', gap: 14, maxHeight: '72vh', overflowY: 'auto' }}>
                {explainLoading && (
                  <div
                    role="status"
                    aria-live="polite"
                    style={{
                      padding: 14,
                      borderRadius: 'var(--r-sm)',
                      border: '1px solid color-mix(in srgb, var(--acc) 35%, var(--line))',
                      background: 'color-mix(in srgb, var(--acc) 7%, var(--card2))',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 6,
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12.5, fontWeight: 600, color: 'var(--acc)' }}>
                      <span>✦ Analyzing changes</span>
                      <AnimatedDots />
                    </div>
                    <div style={{ fontSize: 11.5, color: 'var(--mut)', lineHeight: 1.45 }}>
                      Reading task criteria, agent notes, and diffs with your Helper model…
                    </div>
                  </div>
                )}

                {explainError && (
                  <div role="alert" style={{ padding: 10, borderRadius: 'var(--r-sm)', border: '1px solid var(--err)', color: 'var(--err)', fontSize: 12.5, display: 'flex', flexDirection: 'column', gap: 8 }}>
                    <span>{explainError}</span>
                    <button type="button" className="btn-secondary btn-small" onClick={() => loadWalkthrough(true)}>Retry</button>
                  </div>
                )}

                {walkthrough && !explainLoading && (
                  <>
                    {/* Overview */}
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, flexWrap: 'wrap' }}>
                        <span className="section-label" style={{ margin: 0 }}>Justification</span>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                          <Badge tone="acc">{walkthrough.model}</Badge>
                          <button
                            type="button"
                            title="Regenerate walkthrough"
                            onClick={() => loadWalkthrough(true)}
                            style={{ background: 'transparent', border: 'none', color: 'var(--mut)', cursor: 'pointer', fontSize: 12, padding: '2px 4px' }}
                          >
                            ↻
                          </button>
                        </div>
                      </div>
                      <p style={{ margin: 0, fontSize: 12.5, lineHeight: 1.55, color: 'var(--ink)' }}>{renderInlineCode(walkthrough.overview)}</p>
                    </div>

                    {/* Clickable Walkthrough Steps */}
                    {walkthrough.steps.length > 0 && (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                        <div className="section-label" style={{ margin: 0 }}>Walkthrough · click to highlight</div>
                        {walkthrough.steps.map((step, idx) => {
                          const active = activeStepIdx === idx
                          const lineSpan = step.start_line !== null
                            ? (step.end_line && step.end_line !== step.start_line
                                ? `lines ${step.start_line}–${step.end_line}`
                                : `line ${step.start_line}`)
                            : ''
                          return (
                            <button
                              key={`${step.title}-${idx}`}
                              type="button"
                              onClick={() => handleSelectStep(idx, step)}
                              style={{
                                width: '100%',
                                textAlign: 'left',
                                padding: 10,
                                borderRadius: 'var(--r-sm)',
                                border: `1px solid ${active ? 'var(--acc)' : 'var(--line)'}`,
                                background: active ? 'color-mix(in srgb, var(--acc) 10%, var(--card))' : 'var(--card2)',
                                cursor: 'pointer',
                                display: 'flex',
                                flexDirection: 'column',
                                gap: 4,
                              }}
                            >
                              <div style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
                                <span style={{
                                  width: 20,
                                  height: 20,
                                  borderRadius: 999,
                                  display: 'inline-flex',
                                  alignItems: 'center',
                                  justifyContent: 'center',
                                  fontSize: 11,
                                  fontWeight: 700,
                                  flexShrink: 0,
                                  background: active ? 'var(--acc)' : 'var(--card)',
                                  color: active ? 'var(--acc-ink, #fff)' : 'var(--ink)',
                                  border: `1px solid ${active ? 'var(--acc)' : 'var(--line)'}`,
                                }}>
                                  {idx + 1}
                                </span>
                                <span style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--ink)' }}>{step.title}</span>
                              </div>
                              {(step.file || lineSpan) && (
                                <div style={{ fontFamily: 'var(--font-mono)', fontSize: 11, color: 'var(--acc)', paddingLeft: 27 }}>
                                  {step.file}{step.file && lineSpan ? ' · ' : ''}{lineSpan}
                                </div>
                              )}
                              <div style={{ fontSize: 12, lineHeight: 1.5, color: 'var(--mut)', paddingLeft: 27 }}>
                                {renderInlineCode(step.explanation)}
                              </div>
                            </button>
                          )
                        })}
                      </div>
                    )}

                    {/* Worth Double-Checking */}
                    {walkthrough.checks.length > 0 && (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                        <div className="section-label" style={{ margin: 0, color: 'var(--warn-ink)' }}>Worth double-checking</div>
                        {walkthrough.checks.map((chk, idx) => (
                          <div
                            key={`${chk.title}-${idx}`}
                            style={{
                              padding: 10,
                              borderRadius: 'var(--r-sm)',
                              border: '1px solid var(--line)',
                              background: 'var(--card2)',
                              display: 'flex',
                              flexDirection: 'column',
                              gap: 4,
                            }}
                          >
                            <div style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--warn-ink)' }}>{chk.title}</div>
                            <div style={{ fontSize: 12, lineHeight: 1.5, color: 'var(--ink2)' }}>{renderInlineCode(chk.detail)}</div>
                            <div>
                              <button
                                type="button"
                                onClick={() => openPrefilledChangeRequest(chk.file, chk.suggestion || `${chk.title}: ${chk.detail}`)}
                                style={{
                                  marginTop: 2,
                                  padding: 0,
                                  background: 'transparent',
                                  border: 'none',
                                  color: 'var(--acc)',
                                  fontSize: 11.5,
                                  fontWeight: 600,
                                  cursor: 'pointer',
                                }}
                              >
                                → Turn into change request
                              </button>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </>
                )}

                {/* Follow-up Q&A */}
                <div style={{ paddingTop: 12, borderTop: '1px solid var(--line)', display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <div className="section-label" style={{ margin: 0 }}>Ask about this review</div>
                  {qaTurns.map((turn, i) => (
                    <div key={i} style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                      <div style={{ fontWeight: 600, color: 'var(--ink)' }}>You: {turn.q}</div>
                      <div style={{ paddingLeft: 10, borderLeft: '2px solid var(--acc)', color: 'var(--ink2)', lineHeight: 1.5 }}>
                        {renderInlineCode(turn.a)}
                      </div>
                      {turn.suggestion && (
                        <button
                          type="button"
                          onClick={() => openPrefilledChangeRequest(selected ?? '', turn.suggestion)}
                          style={{ alignSelf: 'flex-start', paddingLeft: 10, background: 'transparent', border: 'none', color: 'var(--acc)', fontSize: 11.5, fontWeight: 600, cursor: 'pointer' }}
                        >
                          → Turn into change request
                        </button>
                      )}
                    </div>
                  ))}
                  {qaLoading && qaPending && (
                    <div role="status" aria-live="polite" style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
                      <div style={{ fontWeight: 600, color: 'var(--ink)' }}>You: {qaPending}</div>
                      <div style={{ paddingLeft: 10, borderLeft: '2px solid var(--acc)', color: 'var(--acc)', display: 'flex', alignItems: 'center', gap: 7, fontWeight: 500 }}>
                        <span>✦ Thinking</span>
                        <AnimatedDots />
                      </div>
                    </div>
                  )}
                  {qaError && <div style={{ fontSize: 12, color: 'var(--err)' }}>{qaError}</div>}
                  <form onSubmit={handleAskQuestion} style={{ display: 'flex', gap: 6 }}>
                    <input
                      aria-label="Ask about this review"
                      value={qaInput}
                      onChange={e => setQaInput(e.target.value)}
                      placeholder="Ask why something was done…"
                      disabled={qaLoading}
                      style={{ ...inputStyle, flex: 1, minWidth: 0, fontSize: 12, padding: '6px 10px' }}
                    />
                    <button
                      type="submit"
                      className="btn-primary btn-small"
                      disabled={!qaInput.trim() || qaLoading}
                      style={{ minHeight: 34, padding: '0 12px', fontSize: 12, display: 'inline-flex', alignItems: 'center', gap: 4 }}
                    >
                      {qaLoading ? <AnimatedDots /> : 'Ask'}
                    </button>
                  </form>
                </div>
              </div>
            )}
          </aside>
        )}
      </div>

      {/* Dialogs */}
      <Dialog open={rejectTarget !== null} onClose={() => setRejectTarget(null)} width={440}>
        <div style={{ fontSize: 15, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', marginBottom: 4, color: 'var(--ink)' }}>
          Request changes{rejectTarget && rejectTarget !== 'all' ? ` to ${rejectTarget}` : ''}
        </div>
        <div style={{ fontSize: 12.5, color: 'var(--mut)', marginBottom: 14 }}>
          Nothing is discarded. The agent picks up your notes and keeps working.
          {approved.size > 0 && ` Files you already approved (${[...approved].join(', ')}) are marked as fine.`}
        </div>
        <Field label="What should change">
          <textarea value={reason} onChange={e => setReason(e.target.value)} rows={4} placeholder="What's wrong, and what should change…" style={{ ...inputStyle, resize: 'vertical' }} />
        </Field>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 16 }}>
          <button type="button" className="btn-secondary" onClick={() => setRejectTarget(null)}>Cancel</button>
          <button type="button" className="btn-primary" onClick={submitReject} disabled={!reason.trim() || sending}>Send back</button>
        </div>
      </Dialog>

      <Dialog open={discarding} onClose={() => setDiscarding(false)} width={440}>
        <div style={{ fontSize: 15, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', marginBottom: 4, color: 'var(--ink)' }}>
          {hasRepo ? 'Reject and delete the branch?' : 'Abandon this task?'}
        </div>
        <div style={{ fontSize: 12.5, color: 'var(--mut)', marginBottom: 14, lineHeight: 1.5 }}>
          {hasRepo
            ? <>This stops the agent, deletes {branch || task.branch ? <code>{branch || task.branch}</code> : 'its branch'} and its worktree with every change on them, and marks the task abandoned. It can't be undone.</>
            : <>This stops the agent and marks the task abandoned. It can't be undone.</>}
        </div>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
          <button type="button" className="btn-secondary" onClick={() => setDiscarding(false)}>Cancel</button>
          <button type="button" className="btn-primary" style={{ background: 'var(--err)', borderColor: 'var(--err)' }} onClick={submitDiscard} disabled={sending}>
            {hasRepo ? 'Delete branch' : 'Abandon task'}
          </button>
        </div>
      </Dialog>
    </Card>
  )
}

export default Review
