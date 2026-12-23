import { useEffect, useRef, useState } from 'react'
import { fetchWorkspaces, type Workspace } from '../lib/api'
import { shortPath } from '../lib/format'
import { useClickOutside } from '../lib/useClickOutside'
import { useWorkspaceScope } from '../lib/workspaceContext'
import { WORKSPACES_CHANGED_EVENT } from '../lib/workspace'

type Variant = 'block' | 'pill'

/** Which workspace the app is scoped to. `block` is the sidebar's
 * two-line button (name, then the folder or a workspace count); `pill`
 * is the one-line button the tablet and phone bars use. */
function WorkspaceSwitcher({ variant = 'pill' }: { variant?: Variant }) {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([])
  const [open, setOpen] = useState(false)
  const { workspace, setWorkspace } = useWorkspaceScope()
  const ref = useRef<HTMLDivElement>(null)

  // Refetch whenever the dropdown opens too, so a workspace created
  // elsewhere (Settings) shows up without a reload.
  useEffect(() => {
    const refresh = () => { fetchWorkspaces().then(d => setWorkspaces(d.workspaces)).catch(() => {}) }
    refresh()
    window.addEventListener(WORKSPACES_CHANGED_EVENT, refresh)
    return () => window.removeEventListener(WORKSPACES_CHANGED_EVENT, refresh)
  }, [open])

  useClickOutside(ref, open, () => setOpen(false))

  const current = workspaces.find(w => w.id === workspace)
  const label = current ? current.name : 'All workspaces'
  const sub = current
    ? shortPath(current.repository)
    : `${workspaces.length} workspace${workspaces.length === 1 ? '' : 's'}`

  const choose = (id: string) => { setWorkspace(id); setOpen(false) }

  return (
    <div ref={ref} style={{ position: 'relative', minWidth: 0 }}>
      {variant === 'block' ? (
        <button
          onClick={() => setOpen(o => !o)}
          title={current?.repository || label}
          aria-haspopup="listbox"
          aria-expanded={open}
          style={{
            display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: 2, width: '100%',
            minHeight: 52, padding: '6px 10px', textAlign: 'left',
            background: 'var(--card2)', border: 'var(--bw) solid var(--line)', borderRadius: 'var(--r-sm)', color: 'var(--ink)',
          }}
        >
          <span style={{ display: 'flex', width: '100%', justifyContent: 'space-between', gap: 6, fontWeight: 600, fontSize: 13 }}>
            <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{current ? '' : '◇ '}{label}</span>
            <span aria-hidden="true">▾</span>
          </span>
          <span style={{ width: '100%', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', fontFamily: 'var(--font-mono)', fontSize: 11, color: 'var(--mut)' }}>
            {sub}
          </span>
        </button>
      ) : (
        <button
          onClick={() => setOpen(o => !o)}
          title={label}
          aria-haspopup="listbox"
          aria-expanded={open}
          style={{
            display: 'flex', alignItems: 'center', gap: 6, minHeight: 36, padding: '0 10px', borderRadius: 'var(--r-sm)',
            fontSize: 12.5, fontWeight: 600, border: 'var(--bw) solid var(--line)', background: 'var(--card2)',
            color: 'var(--ink)', maxWidth: 180, whiteSpace: 'nowrap',
          }}
        >
          <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{label}</span>
          <span aria-hidden="true" style={{ fontSize: 9, color: 'var(--mut)' }}>▾</span>
        </button>
      )}

      {open && (
        <div role="listbox" style={{
          position: 'absolute', top: '100%', [variant === 'block' ? 'left' : 'right']: 0, marginTop: 6,
          minWidth: 220, maxHeight: 320, overflowY: 'auto',
          background: 'var(--card)', border: 'var(--bw) solid var(--line)', borderRadius: 'var(--r)',
          boxShadow: 'var(--shadow-lg)', zIndex: 200, padding: 4,
        }}>
          <Row label="All workspaces" sub={`${workspaces.length} workspaces`} active={!workspace} onClick={() => choose('')} />
          {workspaces.map(w => (
            <Row key={w.id} label={w.name} sub={shortPath(w.repository)} active={workspace === w.id} onClick={() => choose(w.id)} />
          ))}
          {workspaces.length === 0 && (
            <div style={{ padding: '8px 10px', fontSize: 12, color: 'var(--mut)' }}>No workspaces yet.</div>
          )}
        </div>
      )}
    </div>
  )
}

function Row({ label, sub, active, onClick }: { label: string; sub: string; active: boolean; onClick: () => void }) {
  return (
    <button
      role="option"
      aria-selected={active}
      onClick={onClick}
      style={{
        display: 'flex', flexDirection: 'column', alignItems: 'flex-start', width: '100%', minHeight: 44,
        justifyContent: 'center', padding: '4px 10px', borderRadius: 'var(--r-sm)', textAlign: 'left',
        color: active ? 'var(--acc)' : 'var(--ink)', background: active ? 'var(--acc-soft)' : 'transparent',
      }}
    >
      <span style={{ fontSize: 12.5, fontWeight: active ? 700 : 500, maxWidth: '100%', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{label}</span>
      <span style={{ fontSize: 10.5, fontFamily: 'var(--font-mono)', color: 'var(--mut)', maxWidth: '100%', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{sub}</span>
    </button>
  )
}

export default WorkspaceSwitcher
