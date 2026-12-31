import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import {
  deleteLeadSession, fetchAgents, fetchLeadSessions, fetchModelHealth, fetchSettings, interruptAgent, messageLead,
  openLead, resumeLead, startNewLead,
  type AgentInfo, type LeadSessionSummary, type ModelHealth, type Plan,
} from '../../lib/api'
import { subscribeToAgent, type SSEEvent } from '../../lib/sse'
import { useWorkspaceScope } from '../../lib/workspaceContext'
import { LeadMark } from '../../components/LeadMark'
import Markdown from '../../components/Markdown'
import { Badge, type Tone } from '../../components/primitives'
import SetupWizard from '../../components/SetupWizard'
import ConfirmDialog from '../../components/ConfirmDialog'
import { AgentPromptDialog } from '../../components/PromptLayers'
import { AgentMessage, EventRow } from '../AgentThread/EventRow'
import { PlanCard } from './PlanCard'
import { ProviderChip } from '../../components/ProviderChip'
import { reduceEvent, type EventItem } from '../AgentThread/types'
import { useClickOutside } from '../../lib/useClickOutside'
import { timeAgo } from '../../lib/format'
import { isSetupWizardSkipped } from '../../lib/setup'

const RAIL_BREAKPOINT = 1100
const TURN_MARKERS = new Set(['Agent started.', 'Agent finished.'])

const STARTERS_WORKSPACE = [
  'What changed in this repo recently?',
  'What tasks are open, and what should I look at first?',
  'Plan how we would add …',
]
const STARTERS_GLOBAL = [
  "What's running across my workspaces?",
  'Which workspaces have work waiting for review?',
]

type Phase = 'loading' | 'ready' | 'setup' | 'skipped' | 'error'

interface Pending { id: number; text: string }

/** Lead chat — the home screen. You talk to the lead for the current
 * workspace scope (or the global lead under "All workspaces"); it plans,
 * makes tasks and hands work to subagents, whose reports come back into
 * this same conversation. See session/lead.py. */
export default function LeadChat() {
  const { workspace } = useWorkspaceScope()
  const location = useLocation()
  const navigate = useNavigate()
  const [phase, setPhase] = useState<Phase>('loading')
  const [error, setError] = useState('')
  const [lead, setLead] = useState<AgentInfo | null>(null)
  const [resumed, setResumed] = useState(false)
  const [events, setEvents] = useState<EventItem[]>([])
  const [agents, setAgents] = useState<AgentInfo[]>([])
  const [providers, setProviders] = useState<ModelHealth[]>([])
  useEffect(() => { fetchModelHealth().then(d => setProviders(d.models)).catch(() => {}) }, [])
  const [draft, setDraft] = useState('')
  const [pendingFocusDraft, setPendingFocusDraft] = useState(false)
  const [pending, setPending] = useState<Pending[]>([])
  const [openDelegates, setOpenDelegates] = useState<Set<number>>(new Set())
  const [collapsedThinks, setCollapsedThinks] = useState<Set<number>>(new Set())
  const [confirmSwitch, setConfirmSwitch] = useState<{ kind: 'new' } | { kind: 'resume'; id: string; title: string } | null>(null)
  const [switching, setSwitching] = useState(false)
  const [promptOpen, setPromptOpen] = useState(false)
  const [wide, setWide] = useState(() => window.innerWidth >= RAIL_BREAKPOINT)
  const counterRef = useRef(0)
  const leadIdRef = useRef<string | null>(null)
  const pendingIdRef = useRef(0)
  const endRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    const onResize = () => setWide(window.innerWidth >= RAIL_BREAKPOINT)
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])

  // Open (or resume, or start) the lead for this scope.
  const open = useCallback(async () => {
    setPhase('loading')
    // Drop the previous lead first: that closes its event stream, so
    // nothing it streams while the new one opens lands in this view.
    leadIdRef.current = null
    setLead(null)
    setEvents([])
    setPending([])
    counterRef.current = 0
    try {
      const s = await fetchSettings()
      if (!s.configured) { setPhase(isSetupWizardSkipped() ? 'skipped' : 'setup'); return }
      const res = await openLead(workspace)
      leadIdRef.current = res.lead.id
      setLead(res.lead)
      setResumed(res.status === 'resumed')
      setPhase('ready')
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      setPhase('error')
    }
  }, [workspace])

  useEffect(() => { open() }, [open])

  // Accept pre-filled composer drafts passed via router state (e.g. "Build with Lead" from /routines).
  useEffect(() => {
    const incoming = (location.state as { draft?: unknown } | null)?.draft
    if (typeof incoming === 'string' && incoming) {
      setDraft(incoming)
      setPendingFocusDraft(true)
      navigate(location.pathname, { replace: true, state: null })
    }
  }, [location.pathname, location.state, navigate])

  useEffect(() => {
    if (!pendingFocusDraft || phase !== 'ready') return
    const el = inputRef.current
    if (!el) return
    el.focus()
    const len = el.value.length
    el.setSelectionRange(len, len)
    setPendingFocusDraft(false)
  }, [pendingFocusDraft, phase])

  // Live events for the lead.
  useEffect(() => {
    if (!lead) return
    const es = subscribeToAgent(lead.id, (evt: SSEEvent) => {
      // Belt and braces: only the lead on screen may add to this view.
      if (evt.session_id !== leadIdRef.current) return
      // Take the id now: the updater runs later, after a burst of
      // events may have moved the counter on, and ids must be unique.
      const nextId = ++counterRef.current
      setEvents(prev => reduceEvent(prev, evt, nextId))
      if (evt.type === 'user' && !evt.data?.source) {
        // Queued messages of ours just reached the lead. Several queued
        // ones arrive together as one message, so clear every one it
        // contains, not just the first.
        setPending(prev => prev.filter(p => !evt.message.includes(p.text)))
      }
    })
    return () => es.close()
  }, [lead?.id])  // eslint-disable-line react-hooks/exhaustive-deps

  // Running state and subagents aren't on the SSE stream; poll them.
  useEffect(() => {
    if (!lead) return
    let mounted = true
    const poll = async () => {
      try {
        const data = await fetchAgents()
        if (!mounted) return
        setAgents(data.agents)
        const me = data.agents.find(a => a.id === lead.id)
        if (me) setLead(prev => (prev && prev.id === me.id ? { ...prev, running: me.running, pending_question: me.pending_question } : prev))
      } catch { /* ignore */ }
    }
    poll()
    const t = setInterval(poll, 2500)
    return () => { mounted = false; clearInterval(t) }
  }, [lead?.id])  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { endRef.current?.scrollIntoView({ behavior: 'smooth' }) }, [events, pending])

  const visible = useMemo(() => events.filter(e => {
    // Result *notices* duplicate the report message that follows them.
    if (e.type === 'delegate' && e.data?.kind === 'result') return false
    // The SUB-AGENT card that follows says the same thing, readably.
    if (e.type === 'tool_call' && e.tool_call?.name === 'spawn_agent') return false
    // The plan card shows the plan; the raw call would repeat it.
    if (e.type === 'tool_call' && e.tool_call?.name === 'propose_plan') return false
    // Turn markers: the header already shows working / ready.
    if (e.type === 'state_change' && TURN_MARKERS.has(e.message)) return false
    if ((e.type === 'message' || e.type === 'thinking') && !e.message?.trim()) return false
    return true
  }).filter((e, i, all) =>
    // Several restarts in a row with nothing said between them read as
    // one line, not a stack of "agent-knots restarted…".
    !(e.type === 'state_change' && i > 0 && all[i - 1].type === 'state_change' && all[i - 1].message === e.message),
  ), [events])
  // The rail shows every agent working in this scope, not only the ones
  // this lead started, plus the lead's finished ones.
  const railAgents = useMemo(() => agents.filter(a =>
    a.role !== 'lead' && (!workspace || a.project_id === workspace)
    && (a.running || a.pending_question || (lead && a.parent_id === lead.id)),
  ), [agents, workspace, lead])
  const waiting = useMemo(
    () => agents.filter(a => a.pending_question && (!workspace || a.project_id === workspace)),
    [agents, workspace],
  )
  const empty = visible.filter(e => e.type === 'user' || e.type === 'message').length === 0
  // Only the newest plan can still be answered, and only while the lead waits on it.
  const activePlanId = useMemo(() => {
    if (!lead?.pending_question?.plan) return null
    const plans = visible.filter(e => e.type === 'blocker' && e.data?.kind === 'plan')
    return plans.length ? plans[plans.length - 1].id : null
  }, [visible, lead?.pending_question?.plan])

  const send = useCallback(async (text?: string) => {
    const message = (text ?? draft).trim()
    if (!lead || !message) return
    if (text === undefined) setDraft('')
    try {
      const res = await messageLead(lead.id, message)
      if (res.status === 'queued') {
        pendingIdRef.current += 1
        setPending(prev => [...prev, { id: pendingIdRef.current, text: message }])
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
    inputRef.current?.focus()
  }, [lead, draft])

  const swapToLead = useCallback(async (action: () => Promise<{ lead: AgentInfo; status: string }>) => {
    setSwitching(true)
    setError('')
    leadIdRef.current = null
    setLead(null)
    setEvents([])
    setPending([])
    counterRef.current = 0
    try {
      const res = await action()
      leadIdRef.current = res.lead.id
      setLead(res.lead)
      setResumed(res.status === 'resumed')
      setPhase('ready')
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
      setPhase('error')
    } finally {
      setSwitching(false)
    }
  }, [])

  const startFresh = useCallback(async () => {
    setConfirmSwitch(null)
    await swapToLead(() => startNewLead(workspace))
    inputRef.current?.focus()
  }, [workspace, swapToLead])

  const switchTo = useCallback(async (sessionId: string) => {
    setConfirmSwitch(null)
    await swapToLead(() => resumeLead(sessionId))
    inputRef.current?.focus()
  }, [swapToLead])

  const requestNew = useCallback(() => {
    if (!lead || switching) return
    if (lead.running) {
      setConfirmSwitch({ kind: 'new' })
    } else {
      startFresh()
    }
  }, [lead, switching, startFresh])

  const requestResume = useCallback((session: LeadSessionSummary) => {
    if (switching || session.id === lead?.id) return
    if (lead?.running) {
      setConfirmSwitch({ kind: 'resume', id: session.id, title: session.title || 'earlier conversation' })
    } else {
      switchTo(session.id)
    }
  }, [lead, switching, switchTo])

  const scopeLabel = workspace || 'All workspaces'

  if (phase === 'setup') {
    return (
      <div style={{ flex: 1, overflowY: 'auto', padding: 16 }}>
        <SetupWizard onComplete={() => open()} onSkip={() => setPhase('skipped')} />
      </div>
    )
  }

  return (
    // As in the mockup: the conversation sits on the page background,
    // with the plan cards and the composer raised on it, and the agents
    // rail as a white column on the right.
    <div style={{ display: 'flex', flex: 1, minHeight: 0, overflow: 'hidden' }}>
      <section aria-label="Lead conversation" style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
        {/* Header */}
        <div className="lead-pad" style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '12px 24px', borderBottom: 'var(--bw) solid var(--line)', flexShrink: 0, flexWrap: 'wrap' }}>
          <LeadMark />
          <div style={{ minWidth: 0 }}>
            <div style={{ fontWeight: 700, fontSize: 14, color: 'var(--ink)' }}>Lead</div>
            <div style={{ fontSize: 11.5, fontFamily: 'var(--font-mono)', color: 'var(--mut)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
              {scopeLabel}
            </div>
          </div>
          {lead && <StatusPill running={lead.running} waiting={!!lead.pending_question} />}
          <div style={{ marginLeft: 'auto', display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            {!wide && railAgents.length + waiting.length > 0 && (
              <Link to="/agents" style={pillLink}>
                {railAgents.length} agent{railAgents.length === 1 ? '' : 's'}{waiting.length ? ` · ${waiting.length} need${waiting.length === 1 ? 's' : ''} you` : ''}
              </Link>
            )}
            {lead?.running && (
              <button onClick={() => lead && interruptAgent(lead.id)} style={ghostBtn}>Stop</button>
            )}
            {lead && (
              <button
                onClick={requestNew}
                disabled={switching || (empty && !lead.running)}
                title={empty && !lead.running ? 'Already on a fresh conversation' : 'Save this conversation and start a new one'}
                style={{
                  ...ghostBtn,
                  color: 'var(--acc)',
                  borderColor: 'var(--line2)',
                  opacity: switching || (empty && !lead.running) ? 0.55 : 1,
                }}
              >
                + New chat
              </button>
            )}
            {lead && <button onClick={() => setPromptOpen(true)} style={linkBtn}>Prompt</button>}
            <HistoryMenu
              workspace={workspace}
              currentId={lead?.id}
              onNew={lead && !(empty && !lead.running) ? requestNew : undefined}
              onResume={requestResume}
            />
          </div>
        </div>

        {/* Thread */}
        <div style={{ flex: 1, overflowY: 'auto' }}>
          <div className="lead-thread" style={{ maxWidth: 780, margin: '0 auto', padding: '18px 24px 24px' }}>
            {phase === 'loading' && <div style={muted}>Opening the lead…</div>}
            {phase === 'skipped' && (
              <div role="status" style={muted}>
                No model provider is configured. Chat is paused until you add one.{' '}
                <button onClick={() => setPhase('setup')} style={{ color: 'var(--acc)', fontWeight: 600 }}>Set up a provider</button>
                {' '}or check <Link to="/settings" style={{ color: 'var(--acc)' }}>Settings</Link>.
              </div>
            )}
            {phase === 'error' && (
              <div role="alert" style={{ ...muted, color: 'var(--err)' }}>
                Couldn't open the lead. {error || 'The server did not give a reason.'}{' '}
                <button onClick={() => open()} style={{ color: 'var(--acc)', fontWeight: 600 }}>Try again</button>
                {' '}or check <Link to="/settings" style={{ color: 'var(--acc)' }}>Settings</Link>.
              </div>
            )}
            {phase === 'ready' && resumed && events.length > 0 && (
              <div style={{ ...muted, textAlign: 'center', marginBottom: 10 }}>Continuing your earlier conversation.</div>
            )}
            {phase === 'ready' && empty && (
              <EmptyState
                global={!workspace}
                onPick={t => {
                  // An unfinished starter goes into the composer for you to finish.
                  if (t.endsWith('…')) { setDraft(t.slice(0, -1)); inputRef.current?.focus() }
                  else send(t)
                }}
              />
            )}
            {visible.map(evt => {
              if (evt.type === 'blocker' && evt.data?.kind === 'plan' && lead) {
                const d = new Date(evt.timestamp * 1000), at = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
                return (
                  <AgentMessage key={evt.id} name="Lead" ts={at} lead>
                    <PlanCard plan={evt.data.plan as Plan} leadId={lead.id} active={evt.id === activePlanId} providers={providers} />
                  </AgentMessage>
                )
              }
              const source = evt.type === 'user' ? (evt.data?.source as string | undefined) : undefined
              if (source && source !== 'user') return <AgentReport key={evt.id} evt={evt} indent={wide} />
              return (
                <EventRow
                  key={evt.id}
                  evt={evt}
                  collapsed={!collapsedThinks.has(evt.id)}
                  onToggleCollapse={() => setCollapsedThinks(prev => toggle(prev, evt.id))}
                  delegateOpen={openDelegates.has(evt.id)}
                  onToggleDelegate={() => setOpenDelegates(prev => toggle(prev, evt.id))}
                  onOpenPreview={url => window.open(url, '_blank', 'noopener')}
                  agentId={lead?.id}
                  agentName="Lead"
                  isLead
                />
              )
            })}
            {pending.map(p => (
              <div key={p.id} style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', margin: '8px 0' }}>
                <div style={{ maxWidth: '72%', background: 'var(--acc-soft)', border: 'var(--bw) dashed var(--acc)', borderRadius: 'var(--r)', padding: '8px 12px', fontSize: 13.5, color: 'var(--ink)' }}>{p.text}</div>
                <div style={{ ...muted, fontSize: 11, marginTop: 3 }}>queued · sent when the lead finishes what it's doing</div>
              </div>
            ))}
            <div ref={endRef} />
          </div>
        </div>

        {/* Composer */}
        <div className="lead-pad" style={{ padding: '10px 24px 14px', flexShrink: 0 }}>
          <div className="lead-composer" style={{ maxWidth: 780, margin: '0 auto', display: 'flex', gap: 8, alignItems: 'flex-end', padding: 6, background: 'var(--card)', border: 'var(--bw) solid var(--line)', borderRadius: 'var(--r)', boxShadow: 'var(--shadow)' }}>
            <label htmlFor="lead-composer" style={srOnly}>Message the lead</label>
            <textarea
              id="lead-composer"
              ref={inputRef}
              value={draft}
              disabled={phase !== 'ready'}
              onChange={e => setDraft(e.target.value)}
              onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send() } }}
              placeholder={activePlanId ? 'Reply, or tell the lead what to change in the plan…' : workspace ? 'Ask, or describe a change…' : 'Ask about any workspace…'}
              rows={Math.min(6, Math.max(1, draft.split('\n').length))}
              style={{
                flex: 1, resize: 'none', minHeight: 44, padding: '11px 10px', borderRadius: 'var(--r-sm)',
                border: 'none', outline: 'none', background: 'transparent', color: 'var(--ink)',
                fontSize: 14, fontFamily: 'inherit', lineHeight: 1.45,
              }}
            />
            <button
              onClick={() => send()}
              disabled={!draft.trim() || phase !== 'ready'}
              style={{
                minHeight: 44, padding: '0 18px', borderRadius: 'var(--r-sm)', fontWeight: 600, fontSize: 14,
                background: 'var(--acc)', color: 'var(--acc-ink)', opacity: draft.trim() ? 1 : 0.55,
              }}
            >
              {lead?.running ? 'Queue' : 'Send'}
            </button>
          </div>
          <div style={{ maxWidth: 780, margin: '8px auto 0', fontSize: 11, color: 'var(--mut)' }}>
            <span style={{ fontFamily: 'var(--font-mono)' }}>lead · {lead?.provider || 'primary'} · {lead?.model.split('/').pop() ?? '…'} · workspace {scopeLabel}</span>
            <span> · Enter to send, Shift+Enter for a new line</span>
          </div>
        </div>
      </section>

      {wide && <Rail lead={lead} agents={railAgents} waiting={waiting} providers={providers} />}

      <AgentPromptDialog agentId={lead?.id ?? null} open={promptOpen} onClose={() => setPromptOpen(false)} />
      {confirmSwitch && (
        <ConfirmDialog
          open={!!confirmSwitch}
          title={confirmSwitch.kind === 'new' ? 'Interrupt reply and start a new chat?' : 'Interrupt reply and switch conversations?'}
          message={
            confirmSwitch.kind === 'new'
              ? 'The lead is mid-reply. Switching cancels the current turn and saves this conversation in History so you can resume it anytime.'
              : `The lead is mid-reply. Switching cancels the current turn, saves this conversation in History, and resumes "${confirmSwitch.title}".`
          }
          confirmLabel={confirmSwitch.kind === 'new' ? 'New chat' : 'Switch & resume'}
          onConfirm={() => (confirmSwitch.kind === 'new' ? startFresh() : switchTo(confirmSwitch.id))}
          onCancel={() => setConfirmSwitch(null)}
        />
      )}
    </div>
  )
}

function toggle(s: Set<number>, id: number): Set<number> {
  const n = new Set(s)
  if (n.has(id)) n.delete(id)
  else n.add(id)
  return n
}

/** A report or question from a subagent, posted into the lead's thread.
 * Not your message, so not shown as one: a compact card, expandable. */
function AgentReport({ evt, indent }: { evt: EventItem; indent: boolean }) {
  const [open, setOpen] = useState(false)
  const lines = (evt.message || '').split('\n')
  const isQuestion = lines[0].startsWith('[subagent question]')
  const isRoutine = lines[0].startsWith('[routine:') || evt.data?.source === 'routine'
  const isWorkflow = lines[0].startsWith('[workflow:') || evt.data?.source === 'workflow'
  const headline = lines[0]
    .replace(/^\[subagent (result|question)\]\s*/, '')
    .replace(/^\[routine:\s*([^\]]+)\]\s*/, '$1 · ')
    .replace(/^\[workflow:\s*([^\]]+)\]\s*/, '$1 · ')
  const facts = !isQuestion ? lines[1] : ''
  const rest = lines.slice(isQuestion ? 1 : 2).join('\n')
  const badgeStyle = isQuestion
    ? { background: 'var(--warn-soft)', color: 'var(--warn-ink)' }
    : isRoutine || isWorkflow
      ? { background: 'var(--acc-soft)', color: 'var(--acc)' }
      : { background: 'var(--ok-soft)', color: 'var(--ink)' }
  const badgeLabel = isQuestion ? 'QUESTION' : isRoutine ? 'ROUTINE' : isWorkflow ? 'WORKFLOW' : 'AGENT REPORT'
  return (
    <div style={{ margin: indent ? '10px 0 10px 36px' : '10px 0', border: 'var(--bw) solid var(--line)', borderRadius: 'var(--r)', background: 'var(--card2)', overflow: 'hidden' }}>
      <button
        onClick={() => setOpen(o => !o)}
        aria-expanded={open}
        style={{ display: 'flex', width: '100%', gap: 8, alignItems: 'flex-start', padding: '9px 12px', textAlign: 'left', minHeight: 44 }}
      >
        <span style={{
          fontSize: 9.5, fontWeight: 700, letterSpacing: '0.05em', padding: '2px 6px', borderRadius: 'var(--r-xs)', flexShrink: 0, marginTop: 1,
          ...badgeStyle,
        }}>{badgeLabel}</span>
        <span style={{ flex: 1, minWidth: 0 }}>
          <span style={{ display: 'block', fontSize: 13, color: 'var(--ink)', fontWeight: 600 }}>{headline}</span>
          {facts && <span style={{ display: 'block', fontSize: 11.5, fontFamily: 'var(--font-mono)', color: 'var(--ink2)', marginTop: 2 }}>{facts}</span>}
        </span>
        <span aria-hidden="true" style={{ fontSize: 10, color: 'var(--mut)', marginTop: 3 }}>{open ? '▾' : '▸'}</span>
      </button>
      {open && (
        <div style={{ padding: '4px 12px 10px', borderTop: 'var(--bw) solid var(--line)', fontSize: 13 }}>
          <Markdown>{rest}</Markdown>
        </div>
      )}
    </div>
  )
}

function Rail({ lead, agents, waiting, providers }: { lead: AgentInfo | null; agents: AgentInfo[]; waiting: AgentInfo[]; providers: ModelHealth[] }) {
  const active = agents.filter(c => c.running || c.pending_question)
  const rest = agents.filter(c => !c.running && !c.pending_question)
  return (
    <aside aria-label="Agents" style={{ width: 300, flexShrink: 0, borderLeft: 'var(--bw) solid var(--line)', background: 'var(--card)', overflowY: 'auto', padding: 14, display: 'flex', flexDirection: 'column', gap: 18 }}>
      <div>
        <RailLabel>Agents{agents.length ? ` · ${active.length} active` : ''}</RailLabel>
        {agents.length === 0 && (
          <div style={muted}>{lead ? 'None yet. When the lead hands work off, its agents show up here.' : ''}</div>
        )}
        {[...active, ...rest].map(a => <AgentCard key={a.id} a={a} providers={providers} />)}
      </div>
      {waiting.length > 0 && (
        <div>
          <RailLabel>Needs you</RailLabel>
          {waiting.map(a => (
            <Link key={a.id} to={`/agent/${a.id}`} title={a.pending_question?.question}
              style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', minHeight: 44, padding: '6px 10px', marginBottom: 6, borderRadius: 'var(--r-sm)', border: 'var(--bw) solid var(--line2)', background: 'var(--card2)', color: 'var(--ink)', fontSize: 13, fontWeight: 600, textAlign: 'center', textDecoration: 'none' }}>
              <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {a.role === 'lead' ? 'Lead: plan to approve' : `${a.name}: ${a.pending_question?.question}`}
              </span>
            </Link>
          ))}
        </div>
      )}
    </aside>
  )
}

function AgentCard({ a, providers }: { a: AgentInfo; providers: ModelHealth[] }) {
  const [label, tone]: [string, Tone] = a.pending_question ? ['▲ needs you', 'warn'] : a.running ? ['● running', 'acc'] : a.error ? ['✕ failed', 'err'] : ['✓ done', 'ok']
  const mins = Math.max(0, Math.round((Date.now() / 1000 - a.started_at) / 60))
  const total = a.criteria_total ?? 0
  const met = a.criteria_met ?? 0
  const prov = providers.find(p => p.name === a.provider)
  return (
    <Link to={`/agent/${a.id}`} style={{ display: 'block', padding: 10, borderRadius: 'var(--r-sm)', background: 'var(--card2)', marginBottom: 8, textDecoration: 'none', minHeight: 44 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
        <Badge tone={tone}>{label}</Badge>
        <span style={{ fontSize: 11.5, fontFamily: 'var(--font-mono)', color: 'var(--mut)' }}>{mins < 60 ? `${mins} min` : `${Math.round(mins / 60)} h`}</span>
      </div>
      <div style={{ fontSize: 13, fontFamily: 'var(--font-mono)', color: 'var(--ink)', marginTop: 6, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={a.name}>{a.name}</div>
      {a.task_title && <div style={{ fontSize: 12, color: 'var(--ink2)', marginTop: 2, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={a.task_title}>{a.task_title}</div>}
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 8 }}>
        {total > 0 && (
          <>
            <span role="progressbar" aria-label="Criteria met" aria-valuemin={0} aria-valuemax={total} aria-valuenow={met}
              style={{ flex: '0 1 70px', height: 5, borderRadius: 99, background: 'var(--line2)', overflow: 'hidden' }}>
              <span style={{ display: 'block', height: '100%', width: `${(met / total) * 100}%`, background: 'var(--acc)' }} />
            </span>
            <span style={{ fontSize: 11.5, fontFamily: 'var(--font-mono)', color: 'var(--mut)' }}>{met}/{total}</span>
          </>
        )}
        <span style={{ flex: 1 }} />
        {a.provider && <ProviderChip name={a.provider} isDefault={prov ? prov.is_default : a.provider === 'primary'} />}
      </div>
    </Link>
  )
}

function EmptyState({ global, onPick }: { global: boolean; onPick: (t: string) => void }) {
  const starters = global ? STARTERS_GLOBAL : STARTERS_WORKSPACE
  return (
    <div style={{ padding: '40px 8px 16px', textAlign: 'center' }}>
      <div style={{ fontSize: 18, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', color: 'var(--ink)' }}>{global ? 'Lead for all workspaces' : 'What are we working on?'}</div>
      <div style={{ fontSize: 13.5, color: 'var(--ink2)', marginTop: 6, maxWidth: 520, marginInline: 'auto', lineHeight: 1.5 }}>
        {global
          ? 'This lead can see every workspace. It asks which one before starting anything that could belong to more than one.'
          : 'Ask questions about the code or tasks, or describe a change. The lead plans it, checks with you, and hands the work to agents on their own branches.'}
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, justifyContent: 'center', marginTop: 18 }}>
        {starters.map(s => (
          <button key={s} onClick={() => onPick(s)}
            style={{ minHeight: 44, padding: '0 14px', borderRadius: 'var(--r)', border: 'var(--bw) solid var(--line2)', background: 'var(--card)', color: 'var(--ink2)', fontSize: 13 }}>
            {s}
          </button>
        ))}
      </div>
    </div>
  )
}

function StatusPill({ running, waiting }: { running: boolean; waiting?: boolean }) {
  if (waiting) {
    return <span style={{ fontSize: 11, fontWeight: 600, padding: '2px 8px', borderRadius: 'var(--r-sm)', background: 'var(--warn-soft)', color: 'var(--warn-ink)' }}>▲ waiting on you</span>
  }
  return (
    <span style={{
      fontSize: 11, fontWeight: 600, padding: '2px 8px', borderRadius: 'var(--r-sm)',
      background: running ? 'var(--acc-soft)' : 'var(--card2)', color: running ? 'var(--acc)' : 'var(--ink2)',
    }}>{running ? '● working' : 'ready'}</span>
  )
}

/** Lead conversations in this scope (current, paused, and ended).
 * Clicking any past conversation resumes it directly in Lead Chat. */
function HistoryMenu({ workspace, currentId, onNew, onResume }: {
  workspace: string
  currentId?: string
  onNew?: () => void
  onResume: (session: LeadSessionSummary) => void
}) {
  const [open, setOpen] = useState(false)
  const [items, setItems] = useState<LeadSessionSummary[] | null>(null)
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null)
  const ref = useRef<HTMLDivElement>(null)
  useClickOutside(ref, open, () => { setOpen(false); setConfirmDeleteId(null) })

  const refresh = useCallback(() => {
    fetchLeadSessions(workspace)
      .then(d => setItems(d.sessions))
      .catch(() => setItems([]))
  }, [workspace])

  useEffect(() => {
    if (!open) return
    refresh()
  }, [open, refresh, currentId])

  const handleDelete = async (id: string) => {
    setConfirmDeleteId(null)
    await deleteLeadSession(id).catch(() => {})
    setItems(prev => (prev ? prev.filter(x => x.id !== id) : prev))
  }

  return (
    <div ref={ref} style={{ position: 'relative' }}>
      <button onClick={() => setOpen(o => !o)} aria-expanded={open} style={linkBtn}>
        History ▾
      </button>
      {open && (
        <div
          role="menu"
          aria-label="Lead conversations"
          style={{
            position: 'absolute', right: 0, top: '100%', marginTop: 4, zIndex: 20,
            width: 340, maxWidth: 'calc(100vw - 32px)', maxHeight: 380, overflowY: 'auto',
            padding: 6, borderRadius: 'var(--r-sm)', background: 'var(--card)',
            border: 'var(--bw) solid var(--line2)', boxShadow: 'var(--shadow)',
          }}
        >
          {onNew && (
            <button
              role="menuitem"
              onClick={() => { setOpen(false); onNew() }}
              style={{
                display: 'flex', width: '100%', alignItems: 'center', minHeight: 38,
                padding: '0 8px', marginBottom: 4, borderRadius: 'var(--r-xs)',
                color: 'var(--acc)', fontWeight: 600, fontSize: 13,
                borderBottom: 'var(--bw) solid var(--line)',
              }}
            >
              + Start a new chat
            </button>
          )}
          {items === null && <div style={{ ...muted, padding: 8 }}>Loading…</div>}
          {items?.length === 0 && <div style={{ ...muted, padding: 8 }}>No conversations here yet.</div>}
          {items?.map(s => {
            const isCurrent = s.id === currentId
            const label = s.title || 'New conversation'
            return (
              <div
                key={s.id}
                style={{
                  display: 'flex', alignItems: 'center', gap: 6,
                  padding: '6px 8px', borderRadius: 'var(--r-xs)',
                  background: isCurrent ? 'var(--acc-soft)' : 'transparent',
                }}
              >
                <button
                  role="menuitem"
                  type="button"
                  disabled={isCurrent}
                  onClick={() => { setOpen(false); onResume(s) }}
                  style={{
                    flex: 1, minWidth: 0, textAlign: 'left',
                    cursor: isCurrent ? 'default' : 'pointer',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                    <span style={{
                      fontSize: 13, fontWeight: isCurrent ? 700 : 500, color: 'var(--ink)',
                      overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: 1,
                    }}>
                      {label}
                    </span>
                    {isCurrent && <Badge tone="acc">current</Badge>}
                  </div>
                  <div style={{
                    display: 'flex', alignItems: 'center', gap: 8, marginTop: 2,
                    fontSize: 11, color: 'var(--mut)', fontFamily: 'var(--font-mono)',
                  }}>
                    <span>{timeAgo(s.updated_at || s.started_at)}</span>
                    {s.message_count > 0 && <span>· {s.message_count} msg{s.message_count === 1 ? '' : 's'}</span>}
                    {s.tokens_used > 0 && <span>· {s.tokens_used.toLocaleString()} tok</span>}
                  </div>
                </button>
                {!isCurrent && (
                  confirmDeleteId === s.id ? (
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, flexShrink: 0 }}>
                      <button
                        type="button"
                        onClick={() => handleDelete(s.id)}
                        style={{ fontSize: 11.5, fontWeight: 700, color: 'var(--err)', padding: '2px 5px' }}
                      >
                        Delete
                      </button>
                      <button
                        type="button"
                        onClick={() => setConfirmDeleteId(null)}
                        style={{ fontSize: 11.5, color: 'var(--mut)', padding: '2px 4px' }}
                      >
                        Keep
                      </button>
                    </span>
                  ) : (
                    <button
                      type="button"
                      aria-label={`Delete conversation ${label}`}
                      title="Delete conversation"
                      onClick={() => setConfirmDeleteId(s.id)}
                      style={{
                        flexShrink: 0, width: 24, height: 24, borderRadius: 'var(--r-xs)',
                        display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
                        color: 'var(--mut)', fontSize: 12,
                      }}
                    >
                      ✕
                    </button>
                  )
                )}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

function RailLabel({ children }: { children: React.ReactNode }) {
  return <div className="section-label" style={{ marginBottom: 8 }}>{children}</div>
}

const muted: React.CSSProperties = { fontSize: 12.5, color: 'var(--mut)', lineHeight: 1.5 }
const linkBtn: React.CSSProperties = { display: 'inline-flex', alignItems: 'center', minHeight: 36, padding: '0 8px', fontSize: 13, fontWeight: 600, color: 'var(--acc)', textDecoration: 'none', background: 'none' }
const ghostBtn: React.CSSProperties = { minHeight: 36, padding: '0 12px', borderRadius: 'var(--r-sm)', fontSize: 12.5, fontWeight: 600, color: 'var(--ink2)', border: 'var(--bw) solid var(--line)', background: 'var(--card)' }
const pillLink: React.CSSProperties = { fontSize: 12, fontWeight: 600, color: 'var(--acc)', textDecoration: 'none', padding: '6px 10px', borderRadius: 'var(--r-sm)', background: 'var(--acc-soft)' }
const srOnly: React.CSSProperties = { position: 'absolute', width: 1, height: 1, overflow: 'hidden', clip: 'rect(0 0 0 0)', whiteSpace: 'nowrap' }
