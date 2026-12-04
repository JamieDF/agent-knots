import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Badge, type Tone } from '../../components/primitives'
import { fetchWorkspaces, type Memory, type MemoryKind, type Workspace } from '../../lib/api'

export const KIND_LABEL: Record<MemoryKind, string> = {
  preference: 'preference', fact: 'fact', howto: 'how-to', lesson: 'lesson',
}
const KIND_TONE: Record<MemoryKind, Tone> = { preference: 'acc', fact: 'mut', howto: 'ok', lesson: 'warn' }
export const KINDS: MemoryKind[] = ['preference', 'fact', 'howto', 'lesson']

// Hinted this many times and never opened: flagged as probably useless.
export const NEVER_OPENED_FLAG = 20

export const hint: React.CSSProperties = { fontSize: 12.5, color: 'var(--mut)' }
export const mono: React.CSSProperties = { fontFamily: 'var(--font-mono)', fontSize: 12, color: 'var(--mut)' }
export const selectStyle: React.CSSProperties = {
  minHeight: 40, padding: '0 10px', borderRadius: 'var(--r-sm)', border: 'var(--bw) solid var(--line2)',
  background: 'var(--card)', color: 'var(--ink)', fontSize: 13.5,
}

export function KindBadge({ kind }: { kind: MemoryKind }) {
  return <Badge tone={KIND_TONE[kind] ?? 'mut'}>{KIND_LABEL[kind] ?? kind}</Badge>
}

/** The workspaces, for naming a memory's scope. */
export function useWorkspaceNames(): { names: Record<string, string>; list: Workspace[] } {
  const [list, setList] = useState<Workspace[]>([])
  useEffect(() => { fetchWorkspaces().then(d => setList(d.workspaces)).catch(() => {}) }, [])
  const names: Record<string, string> = {}
  for (const w of list) names[w.id] = w.name || w.id
  return { names, list }
}

export function scopeLabel(scope: string, names: Record<string, string>): string {
  return scope ? (names[scope] ?? scope) : 'Everywhere'
}

/** Confidence as a short bar. */
export function ConfBar({ value }: { value: number }) {
  return (
    <span title={`Confidence ${value.toFixed(2)}`} aria-label={`Confidence ${Math.round(value * 100)}%`} style={{
      display: 'inline-block', width: 46, height: 6, borderRadius: 3, background: 'var(--line2)', overflow: 'hidden', verticalAlign: 'middle', flex: 'none',
    }}>
      <span style={{ display: 'block', height: '100%', width: `${Math.round(value * 100)}%`, background: 'var(--acc)' }} />
    </span>
  )
}

export function openRate(m: Memory): string {
  return m.hinted ? ` (${Math.round((m.opened / m.hinted) * 100)}%)` : ''
}

export function stateBadges(m: Memory) {
  const out = []
  if (m.state === 'held') out.push(<Badge key="held" tone="warn">held for approval</Badge>)
  else if (!m.approved && m.state !== 'superseded') out.push(<Badge key="un" tone="warn">unapproved</Badge>)
  if (m.state === 'conflict') out.push(<Badge key="c" tone="warn">▲ in conflict</Badge>)
  if (m.state === 'archived') out.push(<Badge key="a">archived</Badge>)
  if (m.state === 'superseded') out.push(<Badge key="s">no longer true</Badge>)
  if (m.pinned) out.push(<Badge key="p" tone="acc">pinned</Badge>)
  if (m.hinted >= NEVER_OPENED_FLAG && m.opened === 0) out.push(<Badge key="n" tone="err">never opened</Badge>)
  return out
}

/** One memory in a list: hint, kind, scope and state on the left; how
 * well it's backed up and whether agents open it on the right. */
export function MemoryRow({ m, names, extra }: { m: Memory; names: Record<string, string>; extra?: React.ReactNode }) {
  return (
    <Link to={`/memory/${encodeURIComponent(m.id)}`} className="ak-list-row memory-row" style={{ color: 'inherit', textDecoration: 'none' }}>
      <div style={{ minWidth: 0 }}>
        <div style={{ fontWeight: 600, color: 'var(--ink)', overflowWrap: 'anywhere', fontSize: 14 }}>
          <span style={{ ...mono, marginRight: 6 }}>{m.id}</span>{m.hint}
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', marginTop: 4 }}>
          <KindBadge kind={m.kind} />
          <span style={hint}>{scopeLabel(m.scope, names)}</span>
          {stateBadges(m)}
        </div>
      </div>
      <div className="memory-row-stats">
        <span style={{ display: 'flex', alignItems: 'center', gap: 8, ...hint, whiteSpace: 'nowrap' }}>
          <ConfBar value={m.confidence} />
          seen in {m.evidence} · opened {m.opened.toLocaleString()} of {m.hinted.toLocaleString()}{openRate(m)}
        </span>
        {extra}
      </div>
    </Link>
  )
}

/** Tabs along the top of the Memory page. */
export function MemoryTabs({ tabs, value, onChange }: {
  tabs: { id: string; label: string; count?: number }[]; value: string; onChange: (id: string) => void
}) {
  return (
    <div role="tablist" aria-label="Memory views" className="ak-hscroll" style={{ display: 'flex', gap: 4, borderBottom: 'var(--bw) solid var(--line)', marginBottom: 14 }}>
      {tabs.map(t => {
        const on = t.id === value
        return (
          <button key={t.id} role="tab" aria-selected={on} onClick={() => onChange(t.id)} style={{
            flex: 'none', minHeight: 44, padding: '0 12px', display: 'flex', alignItems: 'center', gap: 6,
            color: on ? 'var(--acc)' : 'var(--mut)', fontWeight: on ? 700 : 500, fontSize: 13.5,
            borderBottom: `2px solid ${on ? 'var(--acc)' : 'transparent'}`, marginBottom: -1,
          }}>
            {t.label}{t.count !== undefined && <span style={{ fontSize: 12, color: 'var(--mut)', fontWeight: 500 }}>{t.count}</span>}
          </button>
        )
      })}
    </div>
  )
}
