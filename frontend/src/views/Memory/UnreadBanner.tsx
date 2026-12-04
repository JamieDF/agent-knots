import { useCallback, useEffect, useState } from 'react'
import { fetchCuratorStatus, runCurator, stopCurator, type CuratorStatus } from '../../lib/api'
import { timeAgo } from '../../lib/format'

function when(ts: number | null): string {
  if (!ts) return 'not scheduled'
  const d = new Date(ts * 1000)
  const mins = Math.round((ts * 1000 - Date.now()) / 60000)
  if (mins <= 1) return 'due now'
  if (mins < 60) return `in ${mins} min`
  return `at ${d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })}`
}

/** "N sessions not yet read for memories" with Read now. Reading old
 * sessions never happens on its own; this also runs the curator early. */
export function UnreadBanner({ onDone }: { onDone: () => void }) {
  const [s, setS] = useState<CuratorStatus | null>(null)
  const [error, setError] = useState('')
  const load = useCallback(() => { fetchCuratorStatus().then(setS).catch(() => {}) }, [])
  useEffect(load, [load])

  const running = !!s?.progress.running
  useEffect(() => {
    if (!running) return
    const t = setInterval(() => {
      fetchCuratorStatus().then(next => { setS(next); if (!next.progress.running) onDone() }).catch(() => {})
    }, 2000)
    return () => clearInterval(t)
  }, [running, onDone])

  if (!s || (!running && s.unread === 0 && !error && !s.progress.error)) return null
  const p = s.progress
  const start = async () => {
    setError('')
    try { setS(await runCurator()) } catch (e) { setError(e instanceof Error ? e.message : 'Could not start') }
  }

  return (
    <div role="status" style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px 14px', padding: '10px 14px', borderRadius: 'var(--r)', background: 'var(--acc-soft)', marginBottom: 14 }}>
      <span style={{ flex: '1 1 240px', color: 'var(--ink)', fontSize: 13.5 }}>
        {running
          ? <>Reading {Math.min(p.done + 1, p.total)} of {p.total}{p.current ? <>: “{p.current}”</> : null}…</>
          : <><b>{s.unread} session{s.unread === 1 ? '' : 's'}</b> not yet read for memories. {s.last_pass ? `Last pass ${timeAgo(s.last_pass)}; ` : ''}the curator's next pass is {when(s.next_pass)}.{s.unread > s.unread_scheduled ? ' It only reads recent sessions, so older ones wait for Read now.' : ''}</>}
        {(error || (!running && p.error)) && <span style={{ display: 'block', color: 'var(--err)' }}>{error || p.error}</span>}
      </span>
      {running
        ? <button className="btn-secondary btn-small" onClick={() => stopCurator().then(load)}>Stop</button>
        : s.unread > 0 && <button className="btn-primary btn-small" onClick={start}>Read now</button>}
    </div>
  )
}
