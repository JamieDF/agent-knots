import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { subscribeToAgent, type SSEEvent } from '../../lib/sse'
import { answerAgent } from '../../lib/api'
import Markdown from '../../components/Markdown'
import { Badge } from '../../components/primitives'
import { type EventItem, reduceEvent } from './types'

export function EventRow({ evt, collapsed, onToggleCollapse, delegateOpen, onToggleDelegate, onOpenPreview, agentId, sessionEnded, agentName = 'agent', isLead }: {
  evt: EventItem
  agentName?: string
  /** The lead's own chat: its mark is the filled "K" square. */
  isLead?: boolean
  collapsed: boolean
  onToggleCollapse: () => void
  delegateOpen: boolean
  onToggleDelegate: () => void
  onOpenPreview: (url: string) => void
  agentId?: string
  sessionEnded?: boolean
}) {
  const ts = new Date(evt.timestamp * 1000)
  const tsStr = `${String(ts.getHours()).padStart(2, '0')}:${String(ts.getMinutes()).padStart(2, '0')}`

  if (evt.type === 'message') {
    return (
      <AgentMessage name={agentName} ts={tsStr} lead={isLead}>
        <Markdown onLinkClick={onOpenPreview}>{evt.message}</Markdown>
      </AgentMessage>
    )
  }

  if (evt.type === 'thinking') {
    return (
      <div onClick={onToggleCollapse} style={{ padding: '4px 0', cursor: 'pointer' }}>
        <span style={{ fontSize: 12.5, fontStyle: 'italic', color: 'var(--mut)' }}>
          {collapsed ? '⋯ thinking — click to expand' : `⋯ ${evt.message}`}
        </span>
      </div>
    )
  }

  if (evt.type === 'tool_call' && evt.tool_call) {
    return <ToolRow name={evt.tool_call.name} args={evt.tool_call.args} result={evt.result} />
  }

  if (evt.type === 'auto_log') {
    return <div style={{ fontSize: 10.5, fontFamily: 'var(--font-mono)', color: 'var(--mut2)', padding: '2px 0 2px 36px' }}>↳ {evt.message}</div>
  }

  if (evt.type === 'steer') {
    return (
      <div style={{ fontSize: 12, fontStyle: 'italic', color: 'var(--acc)', background: 'var(--acc-soft)', padding: '6px 10px', margin: '4px 0 4px 36px', borderRadius: 'var(--r-sm)' }}>
        ⌁ {evt.message}
      </div>
    )
  }

  if (evt.type === 'delegate') {
    const subId = evt.data?.sub_session_id as string | undefined
    const subTitle = evt.data?.title as string | undefined
    return (
      <div style={{ margin: '8px 0', border: 'var(--bw) solid var(--line)', borderRadius: 'var(--r)', overflow: 'hidden' }}>
        <div onClick={onToggleDelegate} style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '8px 12px', cursor: 'pointer', background: 'var(--card2)' }}>
          <span style={{ fontSize: 10 }}>{delegateOpen ? '▾' : '▸'}</span>
          <span style={{ fontSize: 9.5, fontWeight: 700, letterSpacing: '0.04em', color: 'var(--acc)' }}>SUB-AGENT</span>
          <span style={{ fontSize: 12, color: 'var(--ink2)' }}>{subTitle || evt.message}</span>
          {subId && <span style={{ fontSize: 10, fontFamily: 'var(--font-mono)', color: 'var(--mut)', marginLeft: 'auto' }}>{subId}</span>}
        </div>
        {delegateOpen && subId && <DelegateSubThread sessionId={subId} />}
      </div>
    )
  }

  if (evt.type === 'compacted') {
    return <CompactedRow evt={evt} />
  }

  if (evt.type === 'checkpoint') {
    return (
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, margin: '10px 0', paddingTop: 10, borderTop: 'var(--bw) dashed var(--line2)' }}>
        {/* Reverting never restored anything (no snapshot exists), so
            there's no "revert to here" button; old checkpoints just show. */}
        <span style={{ fontSize: 11, fontFamily: 'var(--font-mono)', color: 'var(--mut)' }}>⚑ checkpoint · {evt.message}</span>
      </div>
    )
  }

  if (evt.type === 'blocker' || evt.type === 'ask') {
    const options: string[] | undefined = evt.data?.options as string[] | undefined
    const live = !!agentId && !sessionEnded
    return <BlockerCard evt={evt} agentId={agentId} options={options} live={live} tsStr={tsStr} onOpenPreview={onOpenPreview} />
  }

  if (evt.type === 'user') {
    return (
      <Bubble align="right" bg="var(--acc-soft)" ts={tsStr}>
        <Markdown onLinkClick={onOpenPreview}>{evt.message}</Markdown>
      </Bubble>
    )
  }

  if (evt.type === 'error') {
    return (
      <Bubble align="left" ts={tsStr}>
        <span style={{ fontSize: 13, color: 'var(--err)' }}>{evt.error || evt.message}</span>
      </Bubble>
    )
  }

  if (evt.type === 'memory' && evt.data?.kind === 'kb_hints') {
    const docs = (evt.data?.docs as { id: string; heading: string; kb: string; kb_id: string }[] | undefined) ?? []
    return (
      <div style={{ fontSize: 11.5, color: 'var(--mut)', padding: '2px 0 2px 36px', display: 'flex', flexWrap: 'wrap', gap: '2px 8px', alignItems: 'baseline' }}>
        <span style={{ color: 'var(--acc)', fontWeight: 600 }}>❖ {evt.message}</span>
        {docs.map(d => (
          <Link key={d.id} to={`/knowledge/${encodeURIComponent(d.kb_id)}/chunk/${d.id.split('#')[1]}`} title={`${d.heading} (${d.kb})`} style={{ color: 'var(--mut)', maxWidth: 320, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {d.heading}
          </Link>
        ))}
      </div>
    )
  }

  if (evt.type === 'memory') {
    const mems = (evt.data?.memories as { id: string; hint: string }[] | undefined) ?? []
    const saved = evt.data?.kind === 'saved'
    return (
      <div style={{ fontSize: 11.5, color: 'var(--mut)', padding: '2px 0 2px 36px', display: 'flex', flexWrap: 'wrap', gap: '2px 8px', alignItems: 'baseline' }}>
        <span style={{ color: 'var(--acc)', fontWeight: 600 }}>✦ {saved ? evt.message.split(':')[0] : evt.message}</span>
        {mems.map(m => (
          <Link key={m.id} to={`/memory/${encodeURIComponent(m.id)}`} title={m.hint} style={{ color: 'var(--mut)', maxWidth: 320, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            <span style={{ fontFamily: 'var(--font-mono)' }}>{m.id}</span> {m.hint}
          </Link>
        ))}
      </div>
    )
  }

  if (evt.type === 'ended') {
    return <div style={{ textAlign: 'center', fontSize: 11.5, color: 'var(--mut)', padding: '12px 0', borderTop: 'var(--bw) solid var(--line)', margin: '8px 0' }}>session ended</div>
  }

  // state_change / default: a quiet centred system line, as in the lab.
  return <div style={{ textAlign: 'center', fontSize: 11.5, fontFamily: 'var(--font-mono)', color: 'var(--mut)', padding: '4px 0' }}>{evt.message}</div>
}

/** The lab's agent message: an initial, the agent's name and the time,
 * then the text, with no bubble. */
export function AgentMessage({ name, ts, lead, children }: { name: string; ts: string; lead?: boolean; children: React.ReactNode }) {
  return (
    <div style={{ display: 'flex', gap: 12, alignItems: 'flex-start', margin: '14px 0' }}>
      <span aria-hidden="true" style={lead ? {
        width: 28, height: 28, flex: 'none', borderRadius: 'var(--r-sm)', display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
        background: 'var(--acc)', color: 'var(--acc-ink)', fontWeight: 700, fontSize: 13,
      } : {
        width: 30, height: 30, flex: 'none', borderRadius: '50%', display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
        background: 'var(--card)', border: 'var(--bw) solid var(--line)', fontFamily: 'var(--font-mono)', fontWeight: 700, fontSize: 13, color: 'var(--ink)',
      }}>{lead ? 'K' : name.charAt(0)}</span>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ display: 'flex', gap: 8, alignItems: 'baseline', marginBottom: 4 }}>
          <span style={{ fontWeight: 700, color: 'var(--ink)', fontFamily: lead ? undefined : 'var(--font-mono)', fontSize: lead ? 14 : 13 }}>{name}</span>
          <span style={{ fontSize: 11.5, fontFamily: 'var(--font-mono)', color: 'var(--mut)' }}>{ts}</span>
        </div>
        <div style={{ fontSize: 14, lineHeight: 1.55, color: 'var(--ink)' }}>{children}</div>
      </div>
    </div>
  )
}

// The argument most worth showing on one line, per common tool shape.
const MAIN_ARG = ['command', 'cmd', 'path', 'file_path', 'file', 'url', 'query', 'pattern', 'title', 'task_id', 'name']

/** One tool call as a compact card: "$ name", its main argument, and
 * ok / failed / running. Output shows only when the call failed; click
 * to see it otherwise. */
function ToolRow({ name, args, result }: { name: string; args: Record<string, unknown>; result?: EventItem['result'] }) {
  const [open, setOpen] = useState(false)
  const key = MAIN_ARG.find(k => typeof args[k] === 'string' && args[k])
  const summary = key ? String(args[key])
    : Object.entries(args).map(([k, v]) => `${k}=${truncate(typeof v === 'string' ? v : JSON.stringify(v), 60)}`).join(', ')
  const failed = !!result?.tool_result?.error
  const output = result?.message ?? ''
  const showOutput = output && (failed || open)
  return (
    <div data-testid="tool-card" style={{ margin: '8px 0 8px 42px', background: 'var(--card)', border: 'var(--bw) solid var(--line)', borderRadius: 'var(--r)', padding: 10 }}>
      <button onClick={() => setOpen(o => !o)} aria-expanded={open} title={output ? (open ? 'Hide output' : 'Show output') : undefined}
        style={{ display: 'flex', gap: 8, alignItems: 'center', width: '100%', minHeight: 28, textAlign: 'left', cursor: output ? 'pointer' : 'default' }}>
        <Badge tone="mut">$ {name}</Badge>
        <span style={{ flex: 1, minWidth: 0, fontFamily: 'var(--font-mono)', fontSize: 12.5, color: 'var(--ink)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={summary}>{summary}</span>
        {!result ? <Badge tone="acc">● running</Badge> : failed ? <Badge tone="err">✕ failed</Badge> : <Badge tone="ok">ok</Badge>}
      </button>
      {showOutput && (
        <pre style={{ margin: '8px 0 0', padding: '8px 10px', background: 'var(--card2)', color: failed ? 'var(--err)' : 'var(--ink)', borderRadius: 'var(--r-sm)', fontFamily: 'var(--font-mono)', fontSize: 11.5, whiteSpace: 'pre-wrap', lineHeight: 1.5, maxHeight: 260, overflow: 'auto' }}>
          {truncate(output, 4000)}
        </pre>
      )}
    </div>
  )
}

/** Interactive blocker card — the agent asked a question via ask_user().
 * When the session is live, shows quick-choice chips (if options were
 * provided) and an answer input. On submit, calls the /api/agent/{id}/answer
 * endpoint to unblock the agent. */
function BlockerCard({ evt, agentId, options, live, tsStr, onOpenPreview }: {
  evt: EventItem
  agentId?: string
  options?: string[]
  live: boolean
  tsStr: string
  onOpenPreview: (url: string) => void
}) {
  const [answer, setAnswer] = useState('')
  const [submitted, setSubmitted] = useState(false)
  const [sending, setSending] = useState(false)

  const handleAnswer = async (text: string) => {
    if (!agentId || !text.trim() || sending) return
    setSending(true)
    try {
      await answerAgent(agentId, text.trim())
      setSubmitted(true)
    } catch {
      setSending(false)
    }
  }

  const handleChip = (opt: string) => {
    setAnswer(opt)
    handleAnswer(opt)
  }

  if (submitted) {
    return (
      <div style={{ alignSelf: 'flex-start', maxWidth: '88%', display: 'flex', flexDirection: 'column' }}>
        <div style={{
          padding: '10px 14px', borderRadius: 'var(--r)',
          background: 'var(--card2)', border: 'var(--bw) solid var(--line)',
          borderLeft: '3px solid var(--acc)',
        }}>
          <Markdown onLinkClick={onOpenPreview}>{evt.message}</Markdown>
          <div style={{ marginTop: 8, padding: '6px 10px', borderRadius: 'var(--r-sm)', background: 'var(--ok-soft)', fontSize: 12, color: 'var(--ok)', fontWeight: 600 }}>
            ✓ Answered — {answer}
          </div>
        </div>
        <div style={{ fontSize: 10, fontFamily: 'var(--font-mono)', color: 'var(--mut2)', marginTop: 3, padding: '0 3px' }}>{tsStr}</div>
      </div>
    )
  }

  return (
    <div style={{ alignSelf: 'flex-start', maxWidth: '88%', display: 'flex', flexDirection: 'column' }}>
      {/* Question body */}
      <div style={{
        padding: '12px 16px',
        borderRadius: live ? '12px 12px 0 0' : 12,
        background: 'var(--card2)', border: 'var(--bw) solid var(--line)',
        borderLeft: '3px solid var(--acc)',
        borderBottom: live ? 'none' : undefined,
      }}>
        <Markdown onLinkClick={onOpenPreview}>{evt.message}</Markdown>
      </div>

      {/* Answer bar — only when session is live */}
      {live && (
        <div style={{
          padding: '10px 14px 12px',
          borderRadius: '0 0 12px 12px',
          border: 'var(--bw) solid var(--line)',
          borderLeft: '3px solid var(--acc)',
          borderTop: 'var(--bw) solid var(--line)',
          background: 'var(--card)',
        }}>
          {options && options.length > 0 && (
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 10 }}>
              {options.map((opt, i) => (
                <button
                  key={i}
                  onClick={() => handleChip(opt)}
                  disabled={sending}
                  style={{
                    padding: '5px 12px', borderRadius: 'var(--r-sm)', fontSize: 12, fontWeight: 600,
                    border: 'var(--bw) solid var(--line2)', background: 'var(--card2)',
                    color: 'var(--ink2)', cursor: 'pointer', fontFamily: 'inherit',
                    opacity: sending ? 0.6 : 1,
                  }}
                >
                  {opt}
                </button>
              ))}
            </div>
          )}
          <div style={{ display: 'flex', gap: 8 }}>
            <input
              value={answer}
              onChange={e => setAnswer(e.target.value)}
              onKeyDown={e => { if (e.key === 'Enter') handleAnswer(answer) }}
              placeholder="Type your answer…"
              disabled={sending}
              style={{
                flex: 1, padding: '7px 10px', borderRadius: 'var(--r-sm)',
                border: 'var(--bw) solid var(--line2)', background: 'var(--card2)',
                color: 'var(--ink)', fontSize: 12.5, outline: 'none',
                fontFamily: 'inherit', opacity: sending ? 0.6 : 1,
              }}
            />
            <button
              onClick={() => handleAnswer(answer)}
              disabled={sending || !answer.trim()}
              style={{
                padding: '7px 16px', borderRadius: 'var(--r-sm)', fontSize: 12, fontWeight: 700,
                background: 'var(--acc)', color: 'var(--acc-ink)', border: 'none',
                cursor: 'pointer', fontFamily: 'inherit', whiteSpace: 'nowrap',
                opacity: sending || !answer.trim() ? 0.6 : 1,
              }}
            >
              Answer
            </button>
          </div>
        </div>
      )}

      {/* Timestamp below the card */}
      <div style={{ fontSize: 10, fontFamily: 'var(--font-mono)', color: 'var(--mut2)', marginTop: 3, padding: '0 3px' }}>{tsStr}</div>
    </div>
  )
}

/** Chat-turn layout: agent on the left, human ("user" events) on the
 * right, like any real chat — no avatar, just alignment + a small
 * timestamp under the bubble. */
function Bubble({ align, bg, ts, children }: { align: 'left' | 'right'; bg?: string; ts: string; children: React.ReactNode }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', alignItems: align === 'right' ? 'flex-end' : 'flex-start', padding: '4px 0' }}>
      <div style={{ maxWidth: '78%', padding: bg ? '8px 12px' : 0, borderRadius: 'var(--r)', background: bg }}>
        {children}
      </div>
      <div style={{ fontSize: 10, fontFamily: 'var(--font-mono)', color: 'var(--mut2)', marginTop: 3, padding: bg ? '0 3px' : 0 }}>{ts}</div>
    </div>
  )
}

function truncate(s: string, n: number): string {
  return s.length > n ? s.slice(0, n - 3) + '...' : s
}

/** Delegation cards expand into their own live mini-thread by opening a
 * separate SSE subscription to the sub-session — no server-side event
 * nesting, reusing the same infra as the top-level thread. */
function DelegateSubThread({ sessionId }: { sessionId: string }) {
  const [events, setEvents] = useState<EventItem[]>([])
  const counterRef = useRef(0)

  useEffect(() => {
    const es = subscribeToAgent(sessionId, (evt: SSEEvent) => {
      // Take the id now: the updater runs later, after a burst of
      // events may have moved the counter on, and ids must be unique.
      const nextId = ++counterRef.current
      setEvents(prev => reduceEvent(prev, evt, nextId, 100))
    })
    return () => es.close()
  }, [sessionId])

  return (
    <div style={{ padding: '8px 12px 8px 24px', borderTop: 'var(--bw) solid var(--line)' }}>
      {events.length === 0 && <div style={{ fontSize: 11.5, color: 'var(--mut)' }}>Waiting for sub-agent events…</div>}
      {events.map(evt => (
        <div key={evt.id} style={{ fontSize: 11.5, color: 'var(--ink2)', padding: '3px 0' }}>
          {evt.type === 'message' || evt.type === 'thinking' ? evt.message : `[${evt.type}] ${evt.message || ''}`}
        </div>
      ))}
    </div>
  )
}

/** The conversation was compacted: older messages replaced by a summary.
 * The summary the agent now works from opens on click. */
function CompactedRow({ evt }: { evt: EventItem }) {
  const [open, setOpen] = useState(false)
  const summary = (evt.data?.summary as string | undefined) ?? ''
  const label = evt.data?.kind === 'notice' ? 'notice ·' : '⇣ compacted ·'
  return (
    <div style={{ margin: '10px 0', paddingTop: 10, borderTop: 'var(--bw) dashed var(--line2)' }}>
      <button onClick={() => setOpen(o => !o)} aria-expanded={open} disabled={!summary}
        style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 11, fontFamily: 'var(--font-mono)', color: 'var(--mut)', textAlign: 'left' }}>
        {summary && <span style={{ fontSize: 10 }}>{open ? '▾' : '▸'}</span>}
        <span>{label} {evt.message}</span>
      </button>
      {open && summary && (
        <div style={{ marginTop: 8, padding: '8px 12px', background: 'var(--card2)', borderRadius: 'var(--r-sm)', fontSize: 12.5 }}>
          <Markdown>{summary}</Markdown>
        </div>
      )}
    </div>
  )
}
