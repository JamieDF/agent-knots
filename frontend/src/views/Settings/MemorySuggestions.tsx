import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Badge, Card, inputStyle } from '../../components/primitives'
import { acceptPromptSuggestion, dismissPromptSuggestion, fetchPromptSuggestions, type PromptSuggestion } from '../../lib/api'
import { timeAgo } from '../../lib/format'

const hint: React.CSSProperties = { fontSize: 12.5, color: 'var(--mut)' }
const mono: React.CSSProperties = { fontFamily: 'var(--font-mono)', fontSize: 12.5, lineHeight: 1.6, padding: '4px 10px', overflowWrap: 'anywhere', whiteSpace: 'pre-wrap' }

/** A line diff: unchanged lines, then lines removed (-) and added (+). */
function Diff({ before, after }: { before: string; after: string }) {
  const a = before.split('\n'), b = after.split('\n')
  const inA = new Set(a), inB = new Set(b)
  const rows: { t: string; kind: ' ' | '+' | '-' }[] = []
  for (const line of a) rows.push({ t: line, kind: inB.has(line) ? ' ' : '-' })
  for (const line of b) if (!inA.has(line)) rows.push({ t: line, kind: '+' })
  return (
    <div style={{ border: 'var(--bw) solid var(--line)', borderRadius: 'var(--r-sm)', overflow: 'hidden' }}>
      {rows.filter(r => r.t.trim() || r.kind !== ' ').map((r, i) => (
        <div key={i} style={{ ...mono, background: r.kind === '+' ? 'color-mix(in srgb, var(--ok) 14%, var(--card))' : r.kind === '-' ? 'color-mix(in srgb, var(--err) 12%, var(--card))' : 'var(--card2)', color: 'var(--ink)' }}>
          {r.kind === ' ' ? '  ' : `${r.kind} `}{r.t}
        </div>
      ))}
    </div>
  )
}

function Suggestion({ s, onDone }: { s: PromptSuggestion; onDone: (accepted: boolean) => void }) {
  const [editing, setEditing] = useState(false)
  const [text, setText] = useState(s.after)
  const [error, setError] = useState('')
  const run = async (f: () => Promise<void>, accepted: boolean) => {
    setError('')
    try { await f(); onDone(accepted) } catch (e) { setError(e instanceof Error ? e.message : 'That didn’t work') }
  }
  return (
    <Card style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
        <Badge tone="acc">suggested by memory review</Badge>
        <span style={hint}>{timeAgo(s.created_at)}</span>
      </div>
      <div style={{ fontSize: 16, fontWeight: 600, color: 'var(--ink)' }}>{s.label}</div>
      {s.reason && <div style={{ ...hint, fontSize: 13.5 }}>{s.reason} Once it's in the prompt, the memories behind it are archived.</div>}
      {editing
        ? <textarea aria-label="Edit the suggestion" value={text} onChange={e => setText(e.target.value)} rows={8}
            style={{ ...inputStyle, resize: 'vertical', fontFamily: 'var(--font-mono)', fontSize: 12.5, lineHeight: 1.5 }} />
        : <Diff before={s.before} after={s.after} />}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
        <span style={{ fontSize: 12, fontWeight: 700, color: 'var(--mut)' }}>Based on</span>
        {s.memories.map(m => (
          <Link key={m.id} to={`/memory/${encodeURIComponent(m.id)}`} title={m.hint} style={{ textDecoration: 'none' }}>
            <Badge tone="acc">{m.id} · {m.evidence} sessions</Badge>
          </Link>
        ))}
      </div>
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13 }}>{error}</div>}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
        <button className="btn-primary btn-small" onClick={() => run(() => acceptPromptSuggestion(s.id, editing ? text : undefined), true)}>Accept</button>
        {!editing && <button className="btn-secondary btn-small" onClick={() => setEditing(true)}>Edit first</button>}
        <button className="btn-secondary btn-small" onClick={() => run(() => dismissPromptSuggestion(s.id), false)}>Dismiss</button>
      </div>
    </Card>
  )
}

/** Suggestions from the weekly memory review. Nothing shows when there
 * are none. */
export function MemorySuggestions({ onAccepted }: { onAccepted: () => void }) {
  const [list, setList] = useState<PromptSuggestion[]>([])
  const load = useCallback(() => { fetchPromptSuggestions().then(d => setList(d.suggestions)).catch(() => {}) }, [])
  useEffect(load, [load])
  return <>{list.map(s => <Suggestion key={s.id} s={s} onDone={accepted => { load(); if (accepted) onAccepted() }} />)}</>
}
