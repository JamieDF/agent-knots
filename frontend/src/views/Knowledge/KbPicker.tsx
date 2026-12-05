import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Toggle } from '../../components/primitives'
import { fetchKnowledgeBases, saveKbAttachments, type KbAttachment, type KnowledgeBase } from '../../lib/api'

/** Knowledge bases attached to one workspace or one workflow role, as
 * switches. Used in workspace settings and on each role in Workflows;
 * the same attachments show under "Where it applies" on the Knowledge
 * page. */
export function KbPicker({ target }: { target: { kind: 'workspace'; workspace: string } | { kind: 'role'; role: string } }) {
  const [kbs, setKbs] = useState<KnowledgeBase[] | null>(null)
  const [error, setError] = useState('')
  useEffect(() => { fetchKnowledgeBases().then(d => setKbs(d.knowledge_bases)).catch(() => setKbs([])) }, [])
  const matches = (a: KbAttachment) => target.kind === 'workspace'
    ? a.target === 'workspace' && a.workspace === target.workspace
    : a.target === 'role' && a.role === target.role
  const toggle = async (kb: KnowledgeBase, on: boolean) => {
    const rest = kb.attachments.filter(a => !matches(a))
    const next: KbAttachment[] = on
      ? [...rest, target.kind === 'workspace'
        ? { target: 'workspace', workspace: target.workspace, role: '', mode: 'hints' }
        : { target: 'role', workspace: '', role: target.role, mode: 'hints' }]
      : rest
    try {
      const saved = await saveKbAttachments(kb.id, next)
      setKbs(list => list?.map(k => k.id === kb.id ? { ...k, attachments: saved } : k) ?? null)
      setError('')
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not save') }
  }
  if (!kbs) return null
  if (kbs.length === 0) {
    return <div style={{ fontSize: 12.5, color: 'var(--mut)' }}>No knowledge bases yet. <Link to="/knowledge/new">Make one</Link> to give agents your docs.</div>
  }
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      {kbs.map(kb => {
        const on = kb.attachments.some(matches)
        const everywhere = kb.attachments.some(a => a.target === 'everywhere')
        return (
          <label key={kb.id} style={{ display: 'flex', alignItems: 'center', gap: 10, fontSize: 13.5, color: 'var(--ink)' }}>
            <Toggle small checked={on} label={`Use ${kb.name}`} onChange={v => toggle(kb, v)} />
            <span style={{ flex: 1, minWidth: 0 }}>{kb.name}</span>
            {everywhere && <span style={{ fontSize: 12, color: 'var(--mut)' }}>already everywhere</span>}
          </label>
        )
      })}
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 12.5 }}>{error}</div>}
    </div>
  )
}
