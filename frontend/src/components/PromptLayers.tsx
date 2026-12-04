import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Dialog } from './primitives'
import { fetchAgentPrompt, type PromptLayer } from '../lib/api'

const SOURCE_LABEL: Record<string, string> = {
  'built-in': 'built-in',
  edited: 'edited',
  settings: 'Settings → Prompts',
  workspace: 'workspace settings',
  session: 'this session',
  generated: 'generated',
  example: 'example',
}

/** An assembled system prompt, one labelled block per layer, in the
 * order the agent reads them. */
export function PromptLayers({ layers }: { layers: PromptLayer[] }) {
  const [copied, setCopied] = useState(false)
  const full = layers.map(l => l.text).join('\n\n')
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(full)
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch { /* clipboard blocked: nothing to do */ }
  }

  if (layers.length === 0) {
    return <div style={{ fontSize: 13, color: 'var(--mut)', padding: '8px 0' }}>This prompt is empty.</div>
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <span style={{ fontSize: 12, color: 'var(--mut)', flex: 1 }}>
          {layers.length} part{layers.length === 1 ? '' : 's'} · {full.length.toLocaleString()} characters
        </span>
        <button className="btn-ghost btn-small" onClick={copy} style={{ color: 'var(--acc)' }}>{copied ? 'Copied' : 'Copy all'}</button>
      </div>
      {layers.map((l, i) => (
        <section key={`${l.key}-${i}`} aria-label={l.label} style={{ border: 'var(--bw) solid var(--line)', borderRadius: 'var(--r-sm)', overflow: 'hidden' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '6px 10px', background: 'var(--card2)', borderBottom: 'var(--bw) solid var(--line)' }}>
            <span style={{ fontSize: 11.5, fontFamily: 'var(--font-mono)', color: 'var(--mut)' }}>{i + 1}</span>
            <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink)', flex: 1, minWidth: 0 }}>{l.label}</span>
            <span style={{
              fontSize: 11.5, fontWeight: 600, padding: '2px 7px', borderRadius: 'var(--r-sm)', whiteSpace: 'nowrap',
              background: l.source === 'edited' ? 'var(--acc-soft)' : 'var(--card)',
              color: l.source === 'edited' ? 'var(--acc)' : 'var(--ink2)',
            }}>{SOURCE_LABEL[l.source] ?? l.source}</span>
          </div>
          <pre style={{
            margin: 0, padding: '8px 10px', fontFamily: 'var(--font-mono)', fontSize: 12, lineHeight: 1.5,
            color: l.source === 'example' ? 'var(--mut)' : 'var(--ink2)', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere',
            maxHeight: 260, overflowY: 'auto',
          }}>{l.text}</pre>
        </section>
      ))}
    </div>
  )
}

/** The ⋯ → Prompt dialog on an agent or the lead: what it's working
 * from right now. Edits reach it on its next turn. */
export function AgentPromptDialog({ agentId, open, onClose }: { agentId: string | null; open: boolean; onClose: () => void }) {
  const [layers, setLayers] = useState<PromptLayer[] | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    if (!open || !agentId) return
    setLayers(null)
    setError('')
    fetchAgentPrompt(agentId).then(d => setLayers(d.layers)).catch(e => setError(e instanceof Error ? e.message : 'Could not load the prompt'))
  }, [open, agentId])

  return (
    <Dialog open={open} onClose={onClose} width={720}>
      <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, marginBottom: 4 }}>
        <div style={{ fontSize: 16, fontWeight: 'var(--head-weight)', fontFamily: 'var(--font-head)', flex: 1 }}>Prompt</div>
        <Link to="/settings/prompts" onClick={onClose} style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--acc)', textDecoration: 'none' }}>Edit in Settings</Link>
        <button onClick={onClose} aria-label="Close" className="btn-ghost btn-small" style={{ color: 'var(--mut)' }}>✕</button>
      </div>
      <div style={{ fontSize: 12.5, color: 'var(--mut)', marginBottom: 12 }}>
        What this agent is told before your messages. Changes to the built-in text or your instructions reach it on its next turn.
      </div>
      {error && <div role="alert" style={{ fontSize: 13, color: 'var(--err)' }}>{error}</div>}
      {!error && layers === null && <div style={{ fontSize: 13, color: 'var(--mut)' }}>Loading…</div>}
      {layers && <PromptLayers layers={layers} />}
    </Dialog>
  )
}
