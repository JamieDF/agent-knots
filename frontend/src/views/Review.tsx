import { useCallback, useEffect, useState } from 'react'
import DiffView from '../components/DiffView'
import { Link, useNavigate, useParams } from 'react-router-dom'
import DeskLayout from '../components/DeskLayout'
import { Badge, Card, Dialog, Field, inputStyle } from '../components/primitives'
import {
  approveReview, discardReview, fetchReviewDiffText, fetchReviewDiffs, fetchReviewTasks, fetchTask, mergeTask, openTaskPullRequest,
  rejectReview, type ReviewDiff, type ReviewTask, type TaskDetail, type TaskFinishState,
} from '../lib/api'
import { shortTaskId } from '../lib/format'

/** Review: one task at a time, as in the design lab. /review opens the
 * first task waiting; the pager steps through the rest. */
function Review() {
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const [queue, setQueue] = useState<ReviewTask[] | null>(null)

  const loadQueue = useCallback(() => {
    fetchReviewTasks().then(r => setQueue(r.tasks)).catch(() => setQueue([]))
  }, [])
  useEffect(() => {
    loadQueue()
    const t = setInterval(loadQueue, 10000)
    return () => clearInterval(t)
  }, [loadQueue])

  if (queue === null && !id) return <DeskLayout><Card>Loading…</Card></DeskLayout>
  const current = id ?? queue?.[0]?.id
  if (!current) {
    return (
      <DeskLayout>
        <div className="page-head"><h1 className="page-title">Review</h1></div>
        <Card style={{ textAlign: 'center', color: 'var(--mut)', fontSize: 13.5, padding: 24 }}>
          Nothing waiting on review. Tasks land here when an agent finishes and moves them to Review.
        </Card>
      </DeskLayout>
    )
  }
  const pos = queue?.findIndex(t => t.id === current) ?? -1
  const go = (i: number) => queue && navigate(`/review/${queue[(i + queue.length) % queue.length].id}`)
  return (
    <ReviewOne
      key={current}
      taskId={current}
      entry={pos >= 0 ? queue![pos] : undefined}
      pager={queue && queue.length > 0 && pos >= 0 ? { pos, total: queue.length, prev: () => go(pos - 1), next: () => go(pos + 1) } : null}
      onDone={loadQueue}
    />
  )
}

type Pager = { pos: number; total: number; prev: () => void; next: () => void }

function ReviewOne({ taskId, entry, pager, onDone }: { taskId: string; entry?: ReviewTask; pager: Pager | null; onDone: () => void }) {
  const navigate = useNavigate()
  const [task, setTask] = useState<TaskDetail | null>(null)
  const [diffs, setDiffs] = useState<ReviewDiff[]>([])
  const [hasRepo, setHasRepo] = useState(true)
  const [branch, setBranch] = useState<string | null>(null)
  // Files you've approved on this screen. A file that was already
  // committed on the branch stays listed after approval, so this, not
  // the diff list, is what says which ones you've been through.
  const [approved, setApproved] = useState<Set<string>>(new Set())
  const [selected, setSelected] = useState<string | null>(null)
  const [diffText, setDiffText] = useState<Record<string, string>>({})
  // 'all' sends the whole task back; a file name sends back just that file.
  const [rejectTarget, setRejectTarget] = useState<'all' | string | null>(null)
  const [reason, setReason] = useState('')
  const [discarding, setDiscarding] = useState(false)
  const [error, setError] = useState('')
  const [doneMessage, setDoneMessage] = useState('')
  const [sending, setSending] = useState(false)
  const [finishState, setFinishState] = useState<TaskFinishState | null>(null)
  const [finishing, setFinishing] = useState(false)

  const load = useCallback(() => {
    fetchTask(taskId).then(setTask).catch(() => {})
    fetchReviewDiffs(taskId).then(r => {
      setDiffs(r.diffs); setHasRepo(r.has_repo); setBranch(r.branch)
      // Keep the selection only while that file is still listed.
      setSelected(s => (s && r.diffs.some(d => d.file === s) ? s : r.diffs[0]?.file ?? null))
    }).catch(() => {})
  }, [taskId])
  useEffect(() => { load() }, [load])

  useEffect(() => {
    if (selected && diffText[selected] === undefined) {
      fetchReviewDiffText(taskId, selected).then(r => setDiffText(p => ({ ...p, [selected]: r.diff }))).catch(() => {})
    }
  }, [selected, taskId, diffText])

  const pending = diffs.filter(d => !approved.has(d.file))
  // A task in review can always be actioned, even with nothing pending
  // (a non-git workspace, or an agent that committed its own work).
  const perFile = hasRepo && pending.length > 0

  const approve = async (file?: string) => {
    setError('')
    try {
      // Approving one file leaves the task in review while others you
      // haven't approved remain; the last one closes it.
      const keepOpen = !!file && pending.some(p => p.file !== file)
      const res = await approveReview(taskId, file, keepOpen)
      const justApproved = file ? [file] : pending.map(p => p.file)
      setApproved(prev => new Set([...prev, ...justApproved]))
      // Move on to the next file still pending, and forget the approved
      // files' diff text so it can't stay on screen.
      setSelected(pending.find(p => !justApproved.includes(p.file))?.file ?? null)
      setDiffText(prev => Object.fromEntries(Object.entries(prev).filter(([f]) => !justApproved.includes(f))))
      if (res.task_status === 'done') {
        fetchTask(taskId).then(t => setFinishState(t.finish)).catch(() => {})
        setDoneMessage(hasRepo ? 'Approved: every file committed, and the task moved to done.' : 'Approved: the task moved to done.')
        onDone()
      } else if (res.done_error) {
        setError(res.done_error)
      }
      load()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Approve failed. The workspace may have changed branch; refresh and retry.')
    }
  }

  const finish = async () => {
    if (!finishState) return
    setFinishing(true); setError('')
    try {
      if (finishState.finish_action === 'pull_request') await openTaskPullRequest(taskId)
      else await mergeTask(taskId)
      const t = await fetchTask(taskId)
      setFinishState(t.finish)
      setDoneMessage(t.merged_into ? `Merged into ${t.merged_into}.` : 'Pull request opened.')
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not finish this task')
    } finally { setFinishing(false) }
  }

  const submitReject = async () => {
    if (!rejectTarget || !reason.trim()) return
    setSending(true); setError('')
    try {
      await rejectReview(taskId, reason.trim(), [...approved], rejectTarget === 'all' ? undefined : rejectTarget)
      onDone()
      navigate('/review')
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not send it back')
      setSending(false)
    }
  }

  const submitDiscard = async () => {
    setSending(true); setError('')
    try {
      await discardReview(taskId)
      onDone()
      navigate('/review')
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not delete the branch')
      setDiscarding(false)
      setSending(false)
    }
  }

  if (!task) return <DeskLayout><Card>Loading…</Card></DeskLayout>

  const action = task.finish?.finish_action
  const thenWhat = action === 'pull_request' ? 'Open PR' : action === 'merge' ? 'Merge' : ''
  const lastProgress = task.progress[task.progress.length - 1]?.entry
  const metCount = task.acceptance_criteria.filter(c => task.criteria_met.includes(c)).length
  const sel = diffs.find(d => d.file === selected)

  return (
    <DeskLayout scale="full">
      <div className="page-head">
        <div style={{ flex: 1, minWidth: 0 }}>
          <h1 className="page-title">Review · #{shortTaskId(task.id)}</h1>
          <div className="page-sub">
            <Link to={`/tasks/${task.id}`}>{task.title}</Link>
            {entry?.session_name ? <> · by {entry.session_id ? <Link to={`/agent/${entry.session_id}`}>{entry.session_name}</Link> : entry.session_name}</> : null}
          </div>
        </div>
        {pager && pager.total > 1 ? (
          <div style={{ display: 'flex', alignItems: 'center' }}>
            <button className="btn-ghost" onClick={pager.prev} aria-label="Previous task">‹</button>
            <span style={{ fontSize: 13, color: 'var(--acc)', fontWeight: 600 }}>{pager.pos + 1} of {pager.total}</span>
            <button className="btn-ghost" onClick={pager.next} aria-label="Next task">›</button>
          </div>
        ) : pager ? <span style={{ fontSize: 13, color: 'var(--mut)' }}>1 of 1</span> : null}
      </div>

      {doneMessage && (
        <Card style={{ marginBottom: 16, borderColor: 'var(--ok)', background: 'var(--ok-soft)', display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
          <span style={{ color: 'var(--ok)', fontSize: 13.5, fontWeight: 600, flex: 1 }}>✓ {doneMessage}</span>
          {finishState?.has_repo && finishState.commits_ahead > 0 && finishState.finish_action !== 'none' && (
            <button className="btn-primary" onClick={finish} disabled={finishing}>
              {finishing ? '…' : finishState.finish_action === 'pull_request' ? 'Open pull request' : `Merge into ${finishState.base}`}
            </button>
          )}
        </Card>
      )}
      {error && <Card style={{ marginBottom: 16, borderColor: 'var(--err)' }}><span style={{ color: 'var(--err)', fontSize: 13 }}>{error}</span></Card>}

      <div className="review-layout">
        <Card style={{ flex: 1, minWidth: 0, width: '100%' }}>
          {diffs.length === 0 ? (
            <div style={{ fontSize: 13, color: 'var(--mut)', lineHeight: 1.55 }}>
              {hasRepo
                ? 'Nothing has changed on this branch since it started, committed or not. Approve to close the task, or request changes to send it back.'
                : "This workspace isn't a git repository, so there are no file diffs. Check the criteria and the agent's summary, then approve or request changes."}
            </div>
          ) : (
            <>
              <div role="tablist" aria-label="Changed files" style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 10 }}>
                {diffs.map(d => {
                  const on = d.file === selected, done = approved.has(d.file)
                  return (
                    <button key={d.file} role="tab" aria-selected={on} onClick={() => setSelected(d.file)} style={{
                      minHeight: 44, padding: '0 10px', borderRadius: 'var(--r-sm)', fontFamily: 'var(--font-mono)', fontSize: 12,
                      border: `1px solid ${on ? 'var(--acc)' : 'var(--line)'}`, background: on ? 'var(--acc-soft)' : 'var(--card)',
                      color: on ? 'var(--acc)' : 'var(--ink)', textDecoration: done ? 'line-through' : undefined,
                    }}>
                      {d.file} <span style={{ color: 'var(--mut)' }}>+{d.added} −{d.deleted}</span>{done ? ' ✓' : ''}
                    </button>
                  )
                })}
              </div>
              <div style={{ fontSize: 12.5, color: 'var(--mut)', marginBottom: 8, display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <span style={{ flex: 1 }}>
                  {perFile ? `${pending.length} file${pending.length === 1 ? '' : 's'} pending` : 'All files approved'}
                  {sel && ` · ${sel.committed ? 'this file is already committed on the branch' : 'not committed yet: approving commits it'}`}
                </span>
                {sel && !approved.has(sel.file) && diffs.length > 1 && (
                  <>
                    <button className="btn-ghost btn-small" onClick={() => approve(sel.file)}>Approve this file</button>
                    <button className="btn-ghost btn-small" onClick={() => { setRejectTarget(sel.file); setReason('') }}>Request changes to this file</button>
                  </>
                )}
              </div>
              <DiffView text={selected ? diffText[selected] : undefined} />
            </>
          )}
        </Card>

        <Card className="review-side">
          {task.acceptance_criteria.length > 0 && (
            <>
              <div className="section-label">Acceptance criteria · {metCount}/{task.acceptance_criteria.length}</div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 2, margin: '6px 0 14px' }}>
                {task.acceptance_criteria.map(c => {
                  const met = task.criteria_met.includes(c)
                  return (
                    <div key={c} style={{ display: 'flex', gap: 8, alignItems: 'flex-start', minHeight: 32, paddingTop: 4, fontSize: 13 }}>
                      <Badge tone={met ? 'ok' : 'mut'}>{met ? '✓' : '○'}</Badge>
                      <span style={{ color: 'var(--ink)' }}>{c}{met ? '' : <span style={{ color: 'var(--mut)' }}> · not met</span>}</span>
                    </div>
                  )
                })}
              </div>
            </>
          )}
          {lastProgress && (
            <>
              <div className="section-label">Agent summary</div>
              <div style={{ margin: '6px 0 12px', fontSize: 13, lineHeight: 1.55, color: 'var(--ink)' }}>{lastProgress}</div>
            </>
          )}
          {(branch || task.branch) && <div style={{ fontFamily: 'var(--font-mono)', fontSize: 11.5, color: 'var(--mut)', margin: '4px 0 12px', overflowWrap: 'anywhere' }}>⎇ {branch || task.branch}</div>}
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            <button className="btn-primary" style={{ justifyContent: 'center' }} onClick={() => approve()}>
              {perFile && diffs.length > 1 ? `Approve all ${pending.length} files` : 'Approve'}
            </button>
            <button className="btn-secondary" style={{ justifyContent: 'center' }} onClick={() => { setRejectTarget('all'); setReason('') }}>Request changes</button>
            <button className="btn-ghost" style={{ justifyContent: 'center', color: 'var(--err)' }} onClick={() => setDiscarding(true)}>Reject and delete branch</button>
          </div>
          <div style={{ marginTop: 10, fontSize: 12, color: 'var(--mut)', lineHeight: 1.5 }}>
            Approving commits the changes and moves the task to Done.
            {thenWhat && <> This workspace then finishes tasks with “{thenWhat}”.</>}
          </div>
        </Card>
      </div>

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
          <button className="btn-secondary" onClick={() => setRejectTarget(null)}>Cancel</button>
          <button className="btn-primary" onClick={submitReject} disabled={!reason.trim() || sending}>Send back</button>
        </div>
      </Dialog>

      <Dialog open={discarding} onClose={() => setDiscarding(false)} width={440}>
        <div style={{ fontSize: 15, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', marginBottom: 4, color: 'var(--ink)' }}>
          Reject and delete the branch?
        </div>
        <div style={{ fontSize: 12.5, color: 'var(--mut)', marginBottom: 14, lineHeight: 1.5 }}>
          This stops the agent, deletes {branch || task.branch ? <code>{branch || task.branch}</code> : 'its branch'} and its worktree with every change on them, and marks the task abandoned. It can't be undone.
        </div>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
          <button className="btn-secondary" onClick={() => setDiscarding(false)}>Cancel</button>
          <button className="btn-primary" style={{ background: 'var(--err)', borderColor: 'var(--err)' }} onClick={submitDiscard} disabled={sending}>Delete branch</button>
        </div>
      </Dialog>
    </DeskLayout>
  )
}

/** A unified diff with a +/− gutter and tinted added/removed lines. */
export default Review
