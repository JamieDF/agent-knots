import { useEffect, useRef, useState, type ReactNode } from 'react'
import { NavLink, useLocation, useNavigate } from 'react-router-dom'
import { KB_REVIEWED, fetchKnowledgeBases, fetchModelHealth, fetchReviewTasks, type AgentInfo, type ModelHealth } from '../lib/api'
import { useClickOutside } from '../lib/useClickOutside'
import { useWorkspaceScope } from '../lib/workspaceContext'
import { useTheme } from '../theme/ThemeContext'
import WorkspaceSwitcher from './WorkspaceSwitcher'

type NavId = 'chat' | 'agents' | 'tasks' | 'review' | 'workflows' | 'routines' | 'memory' | 'knowledge' | 'settings'

const NAV: { id: NavId; to: string; label: string; icon: string; end?: boolean }[] = [
  { id: 'chat', to: '/', label: 'Chat', icon: '⌂', end: true },
  { id: 'agents', to: '/agents', label: 'Agents', icon: '◎' },
  { id: 'tasks', to: '/tasks', label: 'Tasks', icon: '▦' },
  { id: 'review', to: '/review', label: 'Review', icon: '✓' },
  { id: 'workflows', to: '/workflows', label: 'Workflows', icon: '⇄' },
  { id: 'routines', to: '/routines', label: 'Routines', icon: '◷' },
  { id: 'memory', to: '/memory', label: 'Memory', icon: '✦' },
  { id: 'knowledge', to: '/knowledge', label: 'Knowledge', icon: '❖' },
  { id: 'settings', to: '/settings', label: 'Settings', icon: '⚙' },
]
// The phone's bottom bar has room for four, plus More for the rest.
const PHONE_TABS: NavId[] = ['chat', 'agents', 'tasks', 'review']

/** The app frame: a sidebar on desktop, a top bar with the nav on
 * tablet, and a short top bar plus bottom tabs on a phone. CSS picks
 * which one shows (see `.ak-side` and friends in index.css), so nothing
 * here measures the window. */
function Shell({ agents, children }: { agents: AgentInfo[]; children: ReactNode }) {
  const { workspace } = useWorkspaceScope()
  const counts = useNavCounts(agents, workspace)
  const models = useModelHealth()

  return (
    <div className="ak-shell">
      <aside className="ak-side" aria-label="Main">
        <Brand />
        <WorkspaceSwitcher variant="block" />
        <nav style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
          {NAV.map(n => <SideLink key={n.id} item={n} count={counts[n.id]} />)}
        </nav>
        <div style={{ flex: 1 }} />
        <ModelsBlock models={models} />
      </aside>

      <div className="ak-main">
        <header className="ak-tbar">
          <Brand compact />
          <nav className="ak-hscroll" aria-label="Main" style={{ display: 'flex', gap: 2, flex: 1, minWidth: 0 }}>
            {NAV.map(n => <BarLink key={n.id} item={n} count={counts[n.id]} />)}
          </nav>
          <WorkspaceSwitcher />
        </header>

        <PhoneTop />

        <main className="canvas">{children}</main>

        <PhoneTabs counts={counts} />
      </div>
    </div>
  )
}

/** Agents: running or waiting on you. Review: tasks waiting for review.
 * Both follow the workspace scope. Knowledge: agent notes waiting for you. */
function useNavCounts(agents: AgentInfo[], workspace: string): Partial<Record<NavId, number>> {
  const [review, setReview] = useState<{ project: string }[]>([])
  useEffect(() => {
    let live = true
    const poll = () => fetchReviewTasks().then(d => { if (live) setReview(d.tasks) }).catch(() => {})
    poll()
    const t = setInterval(poll, 10000)
    return () => { live = false; clearInterval(t) }
  }, [])
  const [knowledge, setKnowledge] = useState(0)
  useEffect(() => {
    let live = true
    const poll = () => fetchKnowledgeBases().then(d => { if (live) setKnowledge(d.unapproved) }).catch(() => {})
    poll()
    const t = setInterval(poll, 60000)
    window.addEventListener(KB_REVIEWED, poll)
    return () => { live = false; clearInterval(t); window.removeEventListener(KB_REVIEWED, poll) }
  }, [])
  const inScope = (project: string | null) => !workspace || project === workspace
  return {
    knowledge,
    agents: agents.filter(a => inScope(a.project_id) && (a.running || a.pending_question)).length,
    review: review.filter(t => inScope(t.project)).length,
  }
}

function useModelHealth(): ModelHealth[] | null {
  const [models, setModels] = useState<ModelHealth[] | null>(null)
  useEffect(() => {
    let live = true
    const poll = () => fetchModelHealth().then(d => { if (live) setModels(d.models) }).catch(() => {})
    poll()
    const t = setInterval(poll, 30000)
    return () => { live = false; clearInterval(t) }
  }, [])
  return models
}

function Brand({ compact }: { compact?: boolean }) {
  const { theme } = useTheme()
  return (
    <NavLink to="/" aria-label="agent-knots, home" style={{ display: 'flex', alignItems: 'center', gap: 10, padding: compact ? 0 : '4px 4px 0', color: 'var(--ink)', textDecoration: 'none', flex: 'none' }}>
      <img src={theme === 'dark' ? '/logoDark.svg' : '/logo.svg'} alt="" style={{ height: compact ? 18 : 20, width: 'auto' }} />
      {!compact && <span style={{ fontFamily: 'var(--font-head)', fontWeight: 'var(--head-weight)', fontSize: 16 }}>agent-knots</span>}
    </NavLink>
  )
}

function CountPill({ n }: { n?: number }) {
  if (!n) return null
  return (
    <span aria-label={`${n} need attention`} style={{
      minWidth: 20, height: 20, padding: '0 6px', borderRadius: 10, background: 'var(--acc)', color: 'var(--acc-ink)',
      fontSize: 11, fontWeight: 700, fontFamily: 'var(--font-mono)', display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
    }}>{n}</span>
  )
}

function SideLink({ item, count }: { item: typeof NAV[number]; count?: number }) {
  return (
    <NavLink to={item.to} end={item.end} style={({ isActive }) => ({
      display: 'flex', alignItems: 'center', gap: 10, minHeight: 44, padding: '0 10px', borderRadius: 'var(--r-sm)',
      textDecoration: 'none', fontSize: 14, fontWeight: isActive ? 600 : 500,
      background: isActive ? 'var(--acc-soft)' : 'transparent', color: isActive ? 'var(--acc)' : 'var(--ink)',
    })}>
      <span aria-hidden="true" style={{ width: 18, textAlign: 'center' }}>{item.icon}</span>
      <span style={{ flex: 1 }}>{item.label}</span>
      <CountPill n={count} />
    </NavLink>
  )
}

function BarLink({ item, count }: { item: typeof NAV[number]; count?: number }) {
  return (
    <NavLink to={item.to} end={item.end} style={({ isActive }) => ({
      display: 'inline-flex', alignItems: 'center', gap: 6, minHeight: 44, padding: '0 12px', borderRadius: 'var(--r-sm)',
      textDecoration: 'none', whiteSpace: 'nowrap', fontSize: 13, fontWeight: isActive ? 600 : 500,
      background: isActive ? 'var(--acc-soft)' : 'transparent', color: isActive ? 'var(--acc)' : 'var(--mut)',
    })}>
      {item.label}<CountPill n={count} />
    </NavLink>
  )
}

function ModelsBlock({ models }: { models: ModelHealth[] | null }) {
  const navigate = useNavigate()
  return (
    <div>
      <div style={{ fontSize: 11, fontWeight: 700, letterSpacing: '.06em', textTransform: 'uppercase', color: 'var(--mut)', marginBottom: 2 }}>Models</div>
      {models === null && <div style={{ fontSize: 12, color: 'var(--mut)', padding: '6px 0' }}>Checking…</div>}
      {models?.length === 0 && (
        <button onClick={() => navigate('/settings/models')} style={{ minHeight: 44, fontSize: 12.5, color: 'var(--acc)', fontWeight: 600 }}>Add a model provider</button>
      )}
      {models?.map(m => {
        const ok = m.state === 'online'
        return (
          <button key={m.name} onClick={() => navigate('/settings/models')} title={`${m.host} · ${m.state}`}
            style={{ display: 'flex', flexDirection: 'column', gap: 2, width: '100%', minHeight: 44, padding: '6px 0', textAlign: 'left' }}>
            <span style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, width: '100%' }}>
              <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11.5, color: 'var(--ink)' }}>{m.name}</span>
              <span style={{
                padding: '1px 7px', borderRadius: 999, fontSize: 11, fontWeight: 600,
                background: ok ? 'var(--ok-soft)' : 'var(--warn-soft)', color: ok ? 'var(--ok)' : 'var(--warn-ink)',
              }}>{ok ? '● online' : `✕ ${m.state}`}</span>
            </span>
            <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11, color: 'var(--mut)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: '100%' }}>{m.model}</span>
          </button>
        )
      })}
    </div>
  )
}

const TITLES: Record<string, string> = {
  '': 'Chat', agents: 'Agents', agent: 'Agent', tasks: 'Tasks', review: 'Review', workflows: 'Workflows', settings: 'Settings',
}

function PhoneTop() {
  const { pathname } = useLocation()
  const title = TITLES[pathname.split('/')[1] ?? ''] ?? 'agent-knots'
  return (
    <header className="ak-pbar">
      <Brand compact />
      <div style={{ flex: 1, minWidth: 0, fontFamily: 'var(--font-head)', fontWeight: 'var(--head-weight)', fontSize: 17, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{title}</div>
      <WorkspaceSwitcher />
    </header>
  )
}

function PhoneTabs({ counts }: { counts: Partial<Record<NavId, number>> }) {
  const [more, setMore] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  const { pathname } = useLocation()
  useClickOutside(ref, more, () => setMore(false))
  useEffect(() => { setMore(false) }, [pathname])
  const rest = NAV.filter(n => !PHONE_TABS.includes(n.id))
  const onRest = rest.some(n => pathname.startsWith(n.to))
  const tab = { flex: 1, minHeight: 60, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 2, fontSize: 11, position: 'relative', textDecoration: 'none' } as const
  return (
    <nav className="ak-ptabs" aria-label="Main" ref={ref}>
      {NAV.filter(n => PHONE_TABS.includes(n.id)).map(n => (
        <NavLink key={n.id} to={n.to} end={n.end} style={({ isActive }) => ({ ...tab, color: isActive ? 'var(--acc)' : 'var(--mut)', fontWeight: isActive ? 700 : 500 })}>
          <span aria-hidden="true" style={{ fontSize: 18, lineHeight: 1 }}>{n.icon}</span>{n.label}
          {counts[n.id] ? <span style={{ position: 'absolute', top: 6, left: '56%' }}><CountPill n={counts[n.id]} /></span> : null}
        </NavLink>
      ))}
      <button onClick={() => setMore(m => !m)} aria-expanded={more} style={{ ...tab, color: onRest || more ? 'var(--acc)' : 'var(--mut)', fontWeight: onRest ? 700 : 500 }}>
        <span aria-hidden="true" style={{ fontSize: 18, lineHeight: 1 }}>≡</span>More
      </button>
      {more && (
        <div style={{ position: 'absolute', right: 8, bottom: 'calc(100% + 8px)', minWidth: 200, padding: 4, background: 'var(--card)', border: 'var(--bw) solid var(--line)', borderRadius: 'var(--r)', boxShadow: 'var(--shadow-lg)', zIndex: 200 }}>
          {rest.map(n => (
            <NavLink key={n.id} to={n.to} style={({ isActive }) => ({ display: 'flex', alignItems: 'center', gap: 10, minHeight: 44, padding: '0 12px', borderRadius: 'var(--r-sm)', textDecoration: 'none', color: isActive ? 'var(--acc)' : 'var(--ink)', background: isActive ? 'var(--acc-soft)' : 'transparent', fontSize: 14 })}>
              <span aria-hidden="true" style={{ width: 18, textAlign: 'center' }}>{n.icon}</span>{n.label}
            </NavLink>
          ))}
        </div>
      )}
    </nav>
  )
}

export default Shell
