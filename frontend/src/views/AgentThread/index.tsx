import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useParams, useNavigate, Link } from 'react-router-dom'
import {
  setAutonomous, sendMessage, interruptAgent, previewAgentPort,
  fetchTask, fetchAgent, deleteAgent, fetchModelHealth, type AgentInfo, type TaskDetail,
} from '../../lib/api'
import { subscribeToAgent, type SSEEvent } from '../../lib/sse'
import { Badge, Toggle, type Tone } from '../../components/primitives'
import { shortTaskId } from '../../lib/format'
import { AttachSessionDialog } from '../../components/AttachSessionDialog'
import ConfirmDialog from '../../components/ConfirmDialog'
import { AgentPromptDialog } from '../../components/PromptLayers'
import { BrowserPanel } from './BrowserPanel'
import { CommandLogPanel } from './CommandLogPanel'
import { DiffPanel } from './DiffPanel'
import { ProviderChip as ProviderChipDefault } from '../../components/ProviderChip'
import { EventRow } from './EventRow'
import { FilesPanel } from './FilesPanel'
import { TerminalPanel } from './TerminalPanel'
import {
  type BrowserTab, type CommandEntry, type EventItem, type FileChange, type Tab,
  newBrowserTabId, recordCommand, recordFileTouch, reduceEvent,
} from './types'

const RAIL_WIDTH_KEY = 'agent-knots-thread-rail-width'
// Bounds are a fraction of the width being split between the thread
// and the side panel, so they stay sane at any window size.
const RAIL_MIN_FRACTION = 0.05
const RAIL_MAX_FRACTION = 0.95

/** One agent, as in the design lab: a header with its state, model and
 * the controls (Take over, Stop), the transcript with a "started by"
 * line, the composer, and a side panel (Terminal / Files / Diff, with
 * Commands and Browser behind ⋯). */
function AgentThread() {
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const eventsEndRef = useRef<HTMLDivElement>(null)
  const counterRef = useRef(0)
  const rowRef = useRef<HTMLDivElement>(null)
  const composerRef = useRef<HTMLInputElement>(null)

  const [agent, setAgent] = useState<AgentInfo | null>(null)
  const [task, setTask] = useState<TaskDetail | null>(null)
  const [events, setEvents] = useState<EventItem[]>([])
  const [collapsedThinks, setCollapsedThinks] = useState<Set<number>>(new Set())
  const [openDelegates, setOpenDelegates] = useState<Set<number>>(new Set())
  const [draft, setDraft] = useState('')
  const [tab, setTab] = useState<Tab>('terminal')
  const [moreOpen, setMoreOpen] = useState(false)
  const [promptOpen, setPromptOpen] = useState(false)
  const [attachOpen, setAttachOpen] = useState<'attach' | 'handoff' | null>(null)
  // Phones show one pane at a time: the transcript or a tool.
  const [pane, setPane] = useState<'transcript' | 'tools'>('transcript')
  const [files, setFiles] = useState<FileChange[]>([])
  const [commands, setCommands] = useState<CommandEntry[]>([])
  const [replayPos, setReplayPos] = useState<number | null>(null)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [browserTabs, setBrowserTabs] = useState<BrowserTab[]>(() => [{ id: newBrowserTabId(), url: '' }])
  const [activeBrowserTabId, setActiveBrowserTabId] = useState(() => browserTabs[0].id)
  const [railWidth, setRailWidth] = useState(() => {
    const stored = Number(localStorage.getItem(RAIL_WIDTH_KEY))
    // Wide enough for a usable terminal (~60 columns) by default.
    return stored > 0 && stored < window.innerWidth ? stored : Math.min(480, Math.round(window.innerWidth * 0.35))
  })
  const [resizing, setResizing] = useState(false)

  const ended = useMemo(() => events.some(e => e.type === 'ended'), [events])
  const [defaultProvider, setDefaultProvider] = useState('')
  useEffect(() => { fetchModelHealth().then(d => setDefaultProvider(d.models.find(m => m.is_default)?.name ?? '')).catch(() => {}) }, [])

  // Poll agent + task (mode/tokens/cost/running aren't carried on SSE).
  useEffect(() => {
    if (!id) return
    let mounted = true
    const poll = async () => {
      try {
        const a = await fetchAgent(id)
        if (!mounted) return
        setAgent(a)
        if (a.task_id) fetchTask(a.task_id).then(t => { if (mounted) setTask(t) }).catch(() => {})
      } catch { /* agent may have been deleted */ }
    }
    poll()
    const interval = setInterval(poll, 3000)
    return () => { mounted = false; clearInterval(interval) }
  }, [id])

  // SSE subscription.
  useEffect(() => {
    if (!id) return
    const es = subscribeToAgent(
      id,
      (evt: SSEEvent) => {
        // Take the id now: the updater runs later, after a burst of
        // events may have moved the counter on, and ids must be unique.
        const nextId = ++counterRef.current
        setEvents(prev => reduceEvent(prev, evt, nextId))

        if (evt.type === 'tool_call' && evt.tool_call) {
          recordFileTouch(evt.tool_call, setFiles)
          recordCommand(evt.tool_call, setCommands)
        }
      },
    )
    return () => es.close()
  }, [id])

  useEffect(() => {
    if (replayPos === null) eventsEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [events, replayPos])

  // The single Autonomous toggle — only meaningful for a task-attached
  // session (there's no task to self-direct from otherwise). Turning it
  // off is the "hold up" action: interrupts whatever's running right now
  // and stops the agent from self-continuing. Turning it back on nudges
  // it to resume the task. See SessionManager.set_autonomous().
  const handleToggleAutonomous = useCallback(async (on: boolean) => {
    if (!id) return
    // Optimistic — the mode/composer state otherwise looks unresponsive
    // for up to one 3s poll cycle after clicking, even though the
    // backend already applied it.
    setAgent(prev => prev ? { ...prev, mode: on ? 'agent' : 'assistant' } : prev)
    await setAutonomous(id, on)
  }, [id])
  const handleDelete = useCallback(async () => {
    if (!id) return
    await deleteAgent(id)
    navigate('/agents')
  }, [id, navigate])
  // Cancels the current turn only — the session stays open (unlike
  // Delete). Only shown while the agent is actually running, since
  // there's nothing to interrupt otherwise.
  const handleInterrupt = useCallback(async () => { if (id) await interruptAgent(id) }, [id])
  const handleSend = useCallback(async () => {
    if (!id || !draft.trim()) return
    const text = draft.trim()
    setDraft('')
    try {
      // Sending a message while autonomous is itself the "hold up" — it
      // interrupts whatever's running and pauses self-continuation, no
      // separate toggle-off click required first.
      if (task && agent?.mode === 'agent') {
        setAgent(prev => prev ? { ...prev, mode: 'assistant' } : prev)
        await setAutonomous(id, false)
      }
      await sendMessage(id, text)
    } catch {
      // Restore draft on error so the message isn't lost.
      setDraft(text)
    }
  }, [id, draft, agent, task])
  // A URL the agent mentions in chat (e.g. a dev server it just started)
  // opens in a brand-new Browser tab — like clicking a link in a real
  // Translate localhost:<port> URLs through the container's dynamic loopback
  // forwarder when this session is running inside a container.
  const resolvePreviewUrl = useCallback(async (rawUrl: string): Promise<string> => {
    if (!id || !agent?.container?.preview_available) return rawUrl
    try {
      const parsed = new URL(rawUrl)
      if ((parsed.hostname === 'localhost' || parsed.hostname === '127.0.0.1' || parsed.hostname === '0.0.0.0') && parsed.port) {
        const portNum = Number(parsed.port)
        // Avoid double-forwarding if already pointing at an active host_port.
        const existingHostPorts = new Set((agent.container.ports ?? []).map(p => p.host_port))
        if (portNum >= 1 && portNum <= 65535 && !existingHostPorts.has(portNum)) {
          const mapping = await previewAgentPort(id, portNum)
          parsed.hostname = '127.0.0.1'
          parsed.port = String(mapping.host_port)
          return parsed.toString()
        }
      }
    } catch {
      // Leave malformed or non-HTTP URLs untouched.
    }
    return rawUrl
  }, [id, agent?.container])

  // browser, it doesn't clobber whatever the user already has open there.
  const openInNewBrowserTab = useCallback((url: string) => {
    const tabId = newBrowserTabId()
    setBrowserTabs(prev => [...prev, { id: tabId, url }])
    setActiveBrowserTabId(tabId)
    setTab('browser')
    if (agent?.container?.preview_available) {
      resolvePreviewUrl(url).then(resolved => {
        if (resolved !== url) {
          setBrowserTabs(prev => prev.map(t => (t.id === tabId ? { ...t, url: resolved } : t)))
        }
      }).catch(() => {})
    }
  }, [agent?.container?.preview_available, resolvePreviewUrl])
  const newBrowserTab = useCallback(() => {
    const id = newBrowserTabId()
    setBrowserTabs(prev => [...prev, { id, url: '' }])
    setActiveBrowserTabId(id)
  }, [])
  const closeBrowserTab = useCallback((id: string) => {
    const idx = browserTabs.findIndex(t => t.id === id)
    const next = browserTabs.filter(t => t.id !== id)
    if (next.length === 0) {
      const freshId = newBrowserTabId()
      setBrowserTabs([{ id: freshId, url: '' }])
      setActiveBrowserTabId(freshId)
      return
    }
    setBrowserTabs(next)
    if (activeBrowserTabId === id) {
      const neighbor = next[Math.max(0, idx - 1)] ?? next[0]
      setActiveBrowserTabId(neighbor.id)
    }
  }, [browserTabs, activeBrowserTabId])
  const updateBrowserTabUrl = useCallback((tabId: string, url: string) => {
    setBrowserTabs(prev => prev.map(t => (t.id === tabId ? { ...t, url } : t)))
    if (agent?.container?.preview_available) {
      resolvePreviewUrl(url).then(resolved => {
        if (resolved !== url) {
          setBrowserTabs(prev => prev.map(t => (t.id === tabId ? { ...t, url: resolved } : t)))
        }
      }).catch(() => {})
    }
  }, [agent?.container?.preview_available, resolvePreviewUrl])

  // Drag-to-resize the right rail. Tracks the drag with window-level
  // listeners (not React state per mouse-move — that would re-render on
  // every pixel) and only commits to state/localStorage on mouseup, via
  // a ref holding the live width during the drag. Min/max are computed
  // fresh at drag-start from the row's actual current width, so they
  // stay correct across window resizes rather than baking in stale
  // pixel bounds from whenever the component first mounted.
  const dragRef = useRef<{ startX: number; startWidth: number; minWidth: number; maxWidth: number } | null>(null)
  const railWidthRef = useRef(railWidth)
  railWidthRef.current = railWidth

  const handleResizeStart = useCallback((e: React.MouseEvent) => {
    e.preventDefault()
    const rowWidth = rowRef.current?.getBoundingClientRect().width ?? window.innerWidth
    const splittableWidth = rowWidth
    dragRef.current = {
      startX: e.clientX,
      startWidth: railWidthRef.current,
      minWidth: splittableWidth * RAIL_MIN_FRACTION,
      maxWidth: splittableWidth * RAIL_MAX_FRACTION,
    }
    setResizing(true)

    const onMove = (ev: MouseEvent) => {
      if (!dragRef.current) return
      const { startX, startWidth, minWidth, maxWidth } = dragRef.current
      const delta = startX - ev.clientX // drag left = wider rail
      const next = Math.min(maxWidth, Math.max(minWidth, startWidth + delta))
      setRailWidth(next)
    }
    const onUp = () => {
      dragRef.current = null
      setResizing(false)
      localStorage.setItem(RAIL_WIDTH_KEY, String(railWidthRef.current))
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', onUp)
    }
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
  }, [])

  if (!id) return null
  // Autonomous only means anything for a task-attached session — there's
  // no task to self-direct from otherwise.
  const isAutonomous = !!task && agent?.mode === 'agent'
  const visibleEvents = replayPos !== null ? events.slice(0, replayPos) : events
  const uptime = agent ? formatUptime(Date.now() / 1000 - agent.started_at) : ''
  const limited = agent?.stop_reason?.startsWith('limit_') ?? false
  const limitLabel = agent?.stop_reason?.replace('limit_', '').replaceAll('_', ' ') || ''

  const state: [string, Tone] = ended ? (agent?.error ? ['✕ failed', 'err'] : ['✓ done', 'ok'])
    : agent?.pending_question ? ['▲ needs you', 'warn']
    : agent?.running ? ['● running', 'acc']
    : limited ? [`■ ${limitLabel} limit`, 'warn']
    : agent?.error ? ['✕ failed', 'err'] : ['‖ idle', 'mut']
  const started = agent ? new Date(agent.started_at * 1000) : null
  const startedStr = started ? `${String(started.getHours()).padStart(2, '0')}:${String(started.getMinutes()).padStart(2, '0')}` : ''
  const name = agent?.name || id
  const lastAsk = [...events].reverse().find(e => e.type === 'blocker' || (e.type === 'tool_call' && e.tool_call?.name === 'ask_user'))
  const askedAt = lastAsk ? hhmm(lastAsk.timestamp) : ''
  const requestUsage = agent?.request_usage
  const usageTitle = requestUsage?.turns !== undefined
    ? `${requestUsage.turns} turns · ${requestUsage.total_tokens.toLocaleString()} total tokens · ${requestUsage.output_tokens.toLocaleString()} output tokens`
    : undefined
  const takeOver = async () => {
    if (isAutonomous) await handleToggleAutonomous(false)
    else if (agent?.running) await handleInterrupt()
    composerRef.current?.focus()
  }

  return (
    <div className="thread-page">
      <div className="thread-head">
        <button onClick={() => navigate('/agents')} className="btn-ghost" aria-label="Back to agents">← <span className="hide-phone">Back</span></button>
        <div className="thread-title" style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontFamily: 'var(--font-mono)', fontSize: 16, color: 'var(--ink)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={name}>{name}</div>
          <div style={{ fontSize: 13, color: 'var(--mut)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', display: 'flex', alignItems: 'center', gap: 8 }}>
            {task ? <Link to={`/tasks/${task.id}`}>{task.title}</Link> : <span>No task</span>}
            {agent && !ended && agent.role !== 'lead' && !agent.advisory && (
              !task ? (
                <button
                  type="button"
                  onClick={() => setAttachOpen('attach')}
                  style={{ fontSize: 12, fontWeight: 600, color: 'var(--acc)' }}
                >
                  Attach…
                </button>
              ) : !agent.branch ? (
                <button
                  type="button"
                  onClick={() => setAttachOpen('handoff')}
                  style={{ fontSize: 12, fontWeight: 600, color: 'var(--acc)' }}
                >
                  Workspace session…
                </button>
              ) : null
            )}
          </div>
        </div>
        <Badge tone={state[1]}>{state[0]}</Badge>
        {agent?.container && (
          <Badge
            tone="acc"
            title={`${agent.container.engine} · ${agent.container.image} · network: ${agent.container.network_mode} · ${agent.container.container_id}`}
          >
            Container · {agent.container.network_mode}
          </Badge>
        )}
        {agent?.model && <span className="hide-phone" style={{ display: 'inline-flex', minWidth: 0 }}><ProviderChipDefault name={agent.provider || 'model'} model={modelShort(agent.model)} isDefault={!agent.provider || agent.provider === 'primary' || agent.provider === defaultProvider} /></span>}
        <span className="hide-phone" title={usageTitle} style={{ fontSize: 11.5, fontFamily: 'var(--font-mono)', color: 'var(--mut)', whiteSpace: 'nowrap' }}>
          {agent?.tokens_used.toLocaleString() ?? 0} tok · {uptime}
        </span>
        {/* Autonomous only means anything with a task to self-direct
            from. Off is the "hold up": it interrupts the current turn. */}
        {task && !ended && (
          <span title={isAutonomous ? 'Autonomous: working on the task on its own. Turn off to hold up.' : 'Paused: reply below, or turn Autonomous back on to resume the task.'}
            style={{ display: 'inline-flex', alignItems: 'center', gap: 7 }}>
            <Toggle checked={isAutonomous} onChange={handleToggleAutonomous} small label="Autonomous" />
            <span className="hide-phone" style={{ fontSize: 12, fontWeight: 600, color: isAutonomous ? 'var(--acc)' : 'var(--mut)' }}>
              {isAutonomous ? 'Autonomous' : 'Paused'}
            </span>
          </span>
        )}
        {!ended && (
          <button onClick={takeOver} className="btn-secondary btn-small" title="Pause the agent and type to it yourself">Take over</button>
        )}
        {agent?.running && !ended && (
          <button onClick={handleInterrupt} className="btn-danger btn-small" title="Cancel the agent's current action. The session stays open; send another message to continue.">Stop</button>
        )}
        {(ended || !agent?.running) && (
          <button onClick={() => setConfirmDelete(true)} title="Delete this session" aria-label="Delete this session" className="btn-ghost btn-small" style={{ color: 'var(--err)' }}>✕</button>
        )}
      </div>

      <AgentPromptDialog agentId={id ?? null} open={promptOpen} onClose={() => setPromptOpen(false)} />
      {agent && attachOpen && (
        <AttachSessionDialog
          open
          agent={agent}
          initialTab={attachOpen}
          onClose={() => setAttachOpen(null)}
          onAttached={updated => {
            setAgent(updated)
            if (updated.task_id) fetchTask(updated.task_id).then(setTask).catch(() => {})
          }}
        />
      )}
      <ConfirmDialog
        open={confirmDelete}
        title="Delete this session?"
        message="This ends the agent and removes its thread. This cannot be undone."
        confirmLabel="Delete"
        danger
        onConfirm={() => { setConfirmDelete(false); handleDelete() }}
        onCancel={() => setConfirmDelete(false)}
      />

      <div ref={rowRef} className="thread-row" data-pane={pane} style={{ userSelect: resizing ? 'none' : undefined }}>
        <div className="thread-main">
          <div style={{ flex: 1, overflowY: 'auto' }}>
            <div style={{ maxWidth: 780, margin: '0 auto', padding: '16px var(--page-pad-x) 24px' }}>
              {agent && (
                <div style={{ textAlign: 'center', fontSize: 11.5, fontFamily: 'var(--font-mono)', color: 'var(--mut)', marginBottom: 8 }}>
                  started by {agent.parent_id ? 'the lead' : 'you'} · {startedStr}
                  {task && <> · task <Link to={`/tasks/${task.id}`}>#{shortTaskId(task.id)}</Link></>}
                  {agent.branch && <> · ⎇ {agent.branch}</>}
                </div>
              )}
              {visibleEvents.length === 0 && <div style={{ fontSize: 12.5, color: 'var(--mut)', padding: 10, textAlign: 'center' }}>Waiting for events…</div>}
              {visibleEvents.map(evt => (
                <EventRow
                  key={evt.id}
                  evt={evt}
                  agentName={agent?.name}
                  collapsed={collapsedThinks.has(evt.id)}
                  onToggleCollapse={() => setCollapsedThinks(s => toggle(s, evt.id))}
                  delegateOpen={openDelegates.has(evt.id)}
                  onToggleDelegate={() => setOpenDelegates(s => toggle(s, evt.id))}
                  onOpenPreview={openInNewBrowserTab}
                  agentId={id}
                  sessionEnded={ended}
                />
              ))}
              {agent?.parent_id && agent.pending_question && !ended && (
                <div style={{ textAlign: 'center', fontSize: 11.5, fontFamily: 'var(--font-mono)', color: 'var(--mut)', margin: '10px 0' }}>
                  ▲ asked the lead{askedAt ? ` · ${askedAt}` : ''} → it answers, or forwards it to you · you can answer here too
                </div>
              )}
              <div ref={eventsEndRef} />
            </div>
          </div>

          {ended ? (
            <div style={{ padding: '12px var(--page-pad-x)', borderTop: 'var(--bw) solid var(--line)' }}>
              <input
                type="range" min={0} max={events.length} value={replayPos ?? events.length}
                onChange={e => setReplayPos(Number(e.target.value))}
                aria-label="Replay the session"
                style={{ width: '100%', marginBottom: 6 }}
              />
              <div style={{ fontSize: 11.5, color: 'var(--mut)', textAlign: 'center' }}>{replayPos !== null && replayPos < events.length ? `Replaying ${replayPos} of ${events.length} events` : 'Drag to replay the session'}</div>
            </div>
          ) : (
            <div style={{ padding: '10px var(--page-pad-x) 14px' }}>
              <div style={{ maxWidth: 780, margin: '0 auto' }}>
                {/* Typing and sending is itself the "hold up" that pauses
                    Autonomous; no separate toggle step first. */}
                {isAutonomous && (
                  <div style={{ fontSize: 12, color: 'var(--mut)', marginBottom: 6 }}>
                    ▶ Working autonomously on the task. Type a message anytime to step in.
                  </div>
                )}
                <div style={{ display: 'flex', gap: 8, alignItems: 'flex-end', padding: 6, background: 'var(--card)', border: 'var(--bw) solid var(--line)', borderRadius: 'var(--r)', boxShadow: 'var(--shadow-lg)' }}>
                  <input
                    ref={composerRef}
                    value={draft} onChange={e => setDraft(e.target.value)}
                    onKeyDown={e => { if (e.key === 'Enter') handleSend() }}
                    placeholder={isAutonomous ? 'Type to step in…' : 'Message the agent…'}
                    aria-label={`Message ${name}`}
                    style={{ flex: 1, minHeight: 44, padding: '0 8px', border: 'none', background: 'transparent', color: 'var(--ink)', fontSize: 14, outline: 'none' }}
                  />
                  <button onClick={handleSend} className="btn-primary">Send</button>
                </div>
                <div style={{ marginTop: 6, fontSize: 11.5, fontFamily: 'var(--font-mono)', color: 'var(--mut)' }}>
                  to {name}{agent?.model ? ` · ${modelShort(agent.model)}` : ''}{agent?.parent_id ? ' · the lead sees this too' : ''}
                </div>
              </div>
            </div>
          )}
        </div>

        {/* Drag handle: resizes the side panel. A few px of invisible
            hit area around a thinner visible line. */}
        <div className="thread-side-handle" onMouseDown={handleResizeStart} title="Drag to resize"
          style={{ width: 9, marginLeft: -4, marginRight: -5, flexShrink: 0, cursor: 'col-resize', position: 'relative', zIndex: 1 }}>
          <div style={{ position: 'absolute', left: 4, top: 0, bottom: 0, width: 1, background: resizing ? 'var(--acc)' : 'transparent' }} />
        </div>

        <div className="thread-side" style={{ width: railWidth }}>
          <div className="ak-hscroll" role="tablist" aria-label="Agent tools" style={{ display: 'flex', gap: 2, padding: 3, background: 'var(--card2)', border: 'var(--bw) solid var(--line)', borderRadius: 'calc(var(--r-sm) + 2px)', flex: 'none' }}>
            <button role="tab" aria-selected={pane === 'transcript'} onClick={() => setPane('transcript')} className="show-phone" style={{
              flex: 1, minHeight: 40, padding: '0 10px', borderRadius: 'var(--r-sm)', fontSize: 13, whiteSpace: 'nowrap', fontWeight: pane === 'transcript' ? 600 : 500,
              background: pane === 'transcript' ? 'var(--card)' : 'transparent', color: pane === 'transcript' ? 'var(--ink)' : 'var(--mut)',
            }}>Transcript</button>
            {/* Terminal / Files / Diff up front, as in the mockup. Commands
                and Browser sit behind ⋯ and join the row while open. */}
            {(['terminal', 'files', 'diff', ...(tab === 'commands' || tab === 'browser' ? [tab] : [])] as Tab[]).map(t => (
              <button key={t} role="tab" aria-selected={tab === t} data-on-phone={pane === 'tools' && tab === t} onClick={() => { setTab(t); setPane('tools') }} className="thread-tool-tab" style={{
                flex: 1, minHeight: 40, padding: '0 10px', borderRadius: 'var(--r-sm)', fontSize: 13, whiteSpace: 'nowrap',
                textTransform: 'capitalize', fontWeight: tab === t ? 600 : 500,
                background: tab === t ? 'var(--card)' : 'transparent', color: tab === t ? 'var(--ink)' : 'var(--mut)',
                boxShadow: tab === t ? 'var(--shadow)' : undefined,
              }}>{t}</button>
            ))}
            <div style={{ position: 'relative', flex: 'none' }}>
              <button aria-label="More tools" aria-haspopup="menu" aria-expanded={moreOpen} onClick={() => setMoreOpen(o => !o)}
                style={{ minHeight: 40, minWidth: 40, padding: '0 10px', borderRadius: 'var(--r-sm)', fontSize: 15, color: 'var(--mut)', background: moreOpen ? 'var(--card)' : 'transparent' }}>⋯</button>
              {moreOpen && <div aria-hidden="true" onClick={() => setMoreOpen(false)} style={{ position: 'fixed', inset: 0, zIndex: 19 }} />}
              {moreOpen && (
                <div role="menu"
                  style={{ position: 'fixed', zIndex: 20, marginTop: 4, minWidth: 150, background: 'var(--card)', border: 'var(--bw) solid var(--line2)', borderRadius: 'var(--r-sm)', boxShadow: 'var(--shadow)', padding: 4, transform: 'translateX(calc(-100% + 40px))' }}>
                  {([['commands', 'Commands'], ['browser', 'Browser']] as [Tab, string][]).map(([t, label]) => (
                    <button key={t} role="menuitem" onClick={() => { setTab(t); setPane('tools'); setMoreOpen(false) }}
                      style={{ display: 'block', width: '100%', textAlign: 'left', minHeight: 40, padding: '0 10px', borderRadius: 'var(--r-sm)', fontSize: 13, color: 'var(--ink)', fontWeight: tab === t ? 600 : 500 }}>{label}</button>
                  ))}
                  <button role="menuitem" onClick={() => { setPromptOpen(true); setMoreOpen(false) }}
                    style={{ display: 'block', width: '100%', textAlign: 'left', minHeight: 40, padding: '0 10px', borderRadius: 'var(--r-sm)', fontSize: 13, color: 'var(--ink)', fontWeight: 500, borderTop: 'var(--bw) solid var(--line)' }}>Prompt</button>
                </div>
              )}
            </div>
          </div>
          <div className="thread-side-body" style={{ flex: 1, minHeight: 0, position: 'relative', borderRadius: 'var(--r-sm)', overflow: 'hidden', background: 'var(--card2)' }}>
            {/* The terminal stays mounted (just hidden): its websocket
                carries real shell state that switching tabs shouldn't lose. */}
            <div style={{ position: 'absolute', inset: 0, display: tab === 'terminal' ? 'block' : 'none' }}>
              <TerminalPanel agentId={id} active={tab === 'terminal'} />
            </div>
            {tab !== 'terminal' && (
              <div style={{ position: 'absolute', inset: 0, overflowY: 'auto', background: 'var(--card)' }}>
                {tab === 'files' && <FilesPanel files={files} agentId={id} />}
                {tab === 'diff' && <DiffPanel taskId={agent?.task_id ?? null} active={tab === 'diff'} />}
                {tab === 'commands' && <CommandLogPanel commands={commands} />}
                {tab === 'browser' && (
                  <BrowserPanel
                    tabs={browserTabs}
                    activeTabId={activeBrowserTabId}
                    onSelectTab={setActiveBrowserTabId}
                    onCloseTab={closeBrowserTab}
                    onNewTab={newBrowserTab}
                    onUrlChange={updateBrowserTabUrl}
                    container={agent?.container ?? null}
                    onPreviewPort={async port => {
                      const mapping = await previewAgentPort(id, port)
                      openInNewBrowserTab(mapping.url)
                    }}
                  />
                )}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}

function hhmm(ts: number): string {
  const d = new Date(ts * (ts < 1e12 ? 1000 : 1))
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

function modelShort(model: string): string {
  return model.split('/').pop()!.split('-00001-of-')[0].replace(/\.gguf$/, '')
}

function toggle(s: Set<number>, id: number): Set<number> {
  const next = new Set(s)
  if (next.has(id)) next.delete(id); else next.add(id)
  return next
}

function formatUptime(seconds: number): string {
  if (seconds < 60) return `${Math.floor(seconds)}s`
  const m = Math.floor(seconds / 60)
  if (m < 60) return `${m}m`
  return `${Math.floor(m / 60)}h ${m % 60}m`
}

export default AgentThread
