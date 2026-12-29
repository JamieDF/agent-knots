import { useEffect, useState } from 'react'
import { fetchReviewDiffText, fetchReviewDiffs, type ReviewDiff } from '../../lib/api'
import DiffView from '../../components/DiffView'

/** What the agent has changed on its branch so far, against where the
 * branch started: committed work and uncommitted edits, file by file.
 * Refreshes while the tab is open. */
export function DiffPanel({ taskId, active }: { taskId: string | null; active: boolean }) {
  const [diffs, setDiffs] = useState<ReviewDiff[] | null>(null)
  const [branch, setBranch] = useState<string | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const [text, setText] = useState<Record<string, string>>({})

  useEffect(() => {
    if (!taskId || !active) return
    let live = true
    const load = () => fetchReviewDiffs(taskId)
      .then(d => { if (live) { setDiffs(d.diffs); setBranch(d.branch) } })
      .catch(() => { if (live) setDiffs([]) })
    load()
    const t = setInterval(load, 5000)
    return () => { live = false; clearInterval(t) }
  }, [taskId, active])

  useEffect(() => {
    if (!taskId || !open) return
    fetchReviewDiffText(taskId, open).then(d => setText(t => ({ ...t, [open]: d.diff }))).catch(() => {})
  }, [taskId, open, diffs])

  if (!taskId) return <Empty>This agent has no task, so there's no branch to diff.</Empty>
  if (diffs === null) return <Empty>Loading…</Empty>
  if (diffs.length === 0) return <Empty>No changes on {branch ? <code>{branch}</code> : 'its branch'} yet.</Empty>
  const added = diffs.reduce((n, d) => n + d.added, 0), deleted = diffs.reduce((n, d) => n + d.deleted, 0)
  return (
    <div style={{ padding: 10, display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div style={{ fontSize: 12, color: 'var(--mut)', fontFamily: 'var(--font-mono)', padding: '2px 4px 6px' }}>
        {diffs.length} file{diffs.length === 1 ? '' : 's'} · <span style={{ color: 'var(--ok)' }}>+{added}</span> <span style={{ color: 'var(--err)' }}>−{deleted}</span>
        {branch && <> · ⎇ {branch}</>}
      </div>
      {diffs.map(d => (
        <div key={d.file}>
          <button onClick={() => setOpen(o => (o === d.file ? null : d.file))} aria-expanded={open === d.file}
            style={{ display: 'flex', width: '100%', gap: 8, alignItems: 'center', minHeight: 40, padding: '0 8px', borderRadius: 'var(--r-sm)', background: open === d.file ? 'var(--card2)' : 'transparent', textAlign: 'left' }}>
            <span aria-hidden="true" style={{ fontSize: 10, color: 'var(--mut)' }}>{open === d.file ? '▾' : '▸'}</span>
            <span style={{ flex: 1, minWidth: 0, fontFamily: 'var(--font-mono)', fontSize: 12.5, color: 'var(--ink)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={d.file}>{d.file}</span>
            {d.committed === false && <span title="Not committed yet" style={{ fontSize: 11, color: 'var(--warn-ink)' }}>uncommitted</span>}
            <span style={{ fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--ok)' }}>+{d.added}</span>
            <span style={{ fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--err)' }}>−{d.deleted}</span>
          </button>
          {open === d.file && <div style={{ margin: '4px 0 8px' }}><DiffView text={text[d.file]} filename={d.file} /></div>}
        </div>
      ))}
    </div>
  )
}

function Empty({ children }: { children: React.ReactNode }) {
  return <div style={{ padding: 16, fontSize: 12.5, color: 'var(--mut)' }}>{children}</div>
}
