import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Card, inputStyle } from '../../components/primitives'
import {
  fetchMemoryEntity, fetchMemoryGraph, mergeMemoryEntity, renameMemoryEntity,
  type MemoryEdge, type MemoryEntity,
} from '../../lib/api'
import { hint, mono } from './shared'

const TYPE_COLOUR: Record<string, string> = {
  repo: 'var(--acc)', workspace: 'var(--acc)', area: 'var(--acc)', tool: 'var(--ok)', library: 'var(--ok)', service: 'var(--ok)',
  person: 'var(--warn)', task: 'var(--mut)', file: 'var(--mut)',
}
const linkButton: React.CSSProperties = { background: 'none', border: 0, padding: 0, margin: 0, minHeight: 0, minWidth: 0, font: 'inherit', color: 'inherit', cursor: 'pointer', textDecoration: 'underline', textDecorationColor: 'var(--line2)', textUnderlineOffset: 3 }
const label: React.CSSProperties = { fontSize: 12, fontWeight: 700, color: 'var(--mut)', margin: '10px 0 6px' }

/** A small force layout, run once: nodes repel, edges pull. */
function layout(nodes: MemoryEntity[], edges: MemoryEdge[], W: number, H: number, center: string) {
  const pos: Record<string, { x: number; y: number; vx: number; vy: number }> = {}
  nodes.forEach((n, i) => {
    const a = (i / Math.max(1, nodes.length)) * Math.PI * 2
    pos[n.id] = n.id === center ? { x: W / 2, y: H / 2, vx: 0, vy: 0 } : { x: W / 2 + Math.cos(a) * W * 0.3, y: H / 2 + Math.sin(a) * H * 0.3, vx: 0, vy: 0 }
  })
  const k = Math.sqrt((W * H) / Math.max(1, nodes.length)) * 0.6
  for (let it = 0; it < 300; it++) {
    for (const a of nodes) for (const b of nodes) {
      if (a === b) continue
      const p = pos[a.id], q = pos[b.id]
      const dx = p.x - q.x, dy = p.y - q.y, d = Math.max(1, Math.hypot(dx, dy))
      const f = (k * k) / d / 60
      p.vx += (dx / d) * f; p.vy += (dy / d) * f
    }
    for (const e of edges) {
      const p = pos[e.src], q = pos[e.dst]
      if (!p || !q) continue
      const dx = q.x - p.x, dy = q.y - p.y, d = Math.max(1, Math.hypot(dx, dy))
      const f = (d * d) / k / 60
      p.vx += (dx / d) * f; p.vy += (dy / d) * f; q.vx -= (dx / d) * f; q.vy -= (dy / d) * f
    }
    for (const n of nodes) {
      const p = pos[n.id]
      if (n.id === center) { p.vx = p.vy = 0; continue }
      p.vx += (W / 2 - p.x) * 0.002; p.vy += (H / 2 - p.y) * 0.002
      p.x = Math.min(W - 40, Math.max(40, p.x + Math.max(-8, Math.min(8, p.vx))))
      p.y = Math.min(H - 30, Math.max(24, p.y + Math.max(-8, Math.min(8, p.vy))))
      p.vx *= 0.6; p.vy *= 0.6
    }
  }
  return pos
}

function EntityPanel({ id, onChanged, onOpen }: { id: string; onChanged: () => void; onOpen: (id: string) => void }) {
  const [d, setD] = useState<Awaited<ReturnType<typeof fetchMemoryEntity>> | null>(null)
  const [mode, setMode] = useState<'' | 'merge' | 'rename'>('')
  const [text, setText] = useState('')
  const [error, setError] = useState('')
  const load = useCallback(() => { fetchMemoryEntity(id).then(setD).catch(e => setError(e instanceof Error ? e.message : 'Could not load')) }, [id])
  useEffect(load, [load])
  if (!d) return <Card>{error || 'Loading…'}</Card>
  const e = d.entity
  const submit = async () => {
    setError('')
    try {
      if (mode === 'merge') { const r = await mergeMemoryEntity(e.id, text.trim()); onOpen(r.entity.id) } else await renameMemoryEntity(e.id, text.trim())
      setMode(''); load(); onChanged()
    } catch (err) { setError(err instanceof Error ? err.message : 'That didn’t work') }
  }
  const others = d.aliases.filter(a => a !== e.name.toLowerCase())
  return (
    <Card large>
      <div style={hint}>{e.type} · in {e.mentions} memor{e.mentions === 1 ? 'y' : 'ies'}{others.length ? ` · aliases: ${others.join(', ')}` : ''}</div>
      <div style={{ fontSize: 20, fontWeight: 700, color: 'var(--ink)', margin: '2px 0 4px', overflowWrap: 'anywhere' }}>{e.name}</div>
      <div style={label}>Relations</div>
      {d.relations.length === 0 && <div style={hint}>None yet.</div>}
      {d.relations.map(r => (
        <div key={r.id} style={{ padding: '5px 0', borderTop: 'var(--bw) solid var(--line)', fontSize: 13.5, color: r.valid_until ? 'var(--mut)' : 'var(--ink)' }}>
          <button style={linkButton} onClick={() => onOpen(r.src)}>{r.src_name}</button>
          {' '}<span style={{ color: 'var(--mut)' }}>{r.rel}</span>{' '}
          <button style={linkButton} onClick={() => onOpen(r.dst)}>{r.dst_name}</button>
          {r.valid_until && <span style={hint}> · no longer true since {new Date(r.valid_until * 1000).toLocaleDateString()}</span>}
          {r.contested && <span style={{ ...hint, color: 'var(--warn)' }}> · contested</span>}
        </div>
      ))}
      <div style={label}>Memories about it · {d.memories.length}</div>
      {d.memories.slice(0, 12).map(m => (
        <Link key={m.id} to={`/memory/${encodeURIComponent(m.id)}`} style={{ display: 'block', padding: '4px 0', fontSize: 13.5, color: 'var(--ink)', textDecoration: 'none', overflowWrap: 'anywhere' }}>
          <span style={{ ...mono, marginRight: 6 }}>{m.id}</span>{m.hint}
        </Link>
      ))}
      {mode ? (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 10 }}>
          <input aria-label={mode === 'merge' ? 'Merge into' : 'New name'} autoFocus value={text} onChange={ev => setText(ev.target.value)}
            placeholder={mode === 'merge' ? 'The other entity’s name' : 'New name'} style={{ ...inputStyle, flex: '1 1 160px', minHeight: 36 }} />
          <button className="btn-primary btn-small" disabled={!text.trim()} onClick={submit}>{mode === 'merge' ? 'Merge' : 'Rename'}</button>
          <button className="btn-ghost btn-small" onClick={() => setMode('')}>Cancel</button>
        </div>
      ) : (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 10 }}>
          <button className="btn-secondary btn-small" onClick={() => { setMode('merge'); setText('') }}>Merge with…</button>
          <button className="btn-secondary btn-small" onClick={() => { setMode('rename'); setText(e.name) }}>Rename</button>
        </div>
      )}
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, marginTop: 6 }}>{error}</div>}
    </Card>
  )
}

/** The knowledge graph: entities and dated relations. Dashed lines are
 * no longer true; amber ones are contested while a conflict settles. */
export function GraphTab({ entity, onEntity }: { entity: string; onEntity: (id: string) => void }) {
  const [g, setG] = useState<Awaited<ReturnType<typeof fetchMemoryGraph>> | null>(null)
  const [error, setError] = useState('')
  const [width, setWidth] = useState(700)
  const [reload, setReload] = useState(0)
  const box = useRef<HTMLDivElement>(null)
  useEffect(() => { fetchMemoryGraph(entity).then(setG).catch(e => setError(e instanceof Error ? e.message : 'Could not load')) }, [entity, reload])
  useEffect(() => {
    const el = box.current
    if (!el) return
    const ro = new ResizeObserver(() => setWidth(el.clientWidth))
    ro.observe(el)
    return () => ro.disconnect()
  }, [g])
  const W = Math.max(280, width), H = Math.round(Math.min(460, Math.max(320, W < 520 ? W * 1.15 : W * 0.62)))
  const pos = useMemo(() => g ? layout(g.nodes, g.edges, W, H, g.center) : {}, [g, W, H])

  if (!g) return <Card>{error ? <span role="alert" style={{ color: 'var(--err)' }}>{error}</span> : 'Loading…'}</Card>
  if (g.nodes.length === 0) {
    return <Card><div style={hint}>No entities yet. They come from what memories are about: their workspace, task and files, and the things the curator names when it reads sessions.</div></Card>
  }
  const centerName = g.nodes.find(n => n.id === g.center)?.name
  const graph = (
    <Card large>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px 14px', ...hint, fontSize: 13, marginBottom: 6 }}>
        <span>{g.nodes.length} of {g.total} entities{centerName ? <> around <b style={{ color: 'var(--ink)' }}>{centerName}</b></> : ', the most mentioned'}</span>
        {g.center && <button className="btn-ghost btn-small" style={{ minHeight: 0, padding: 0 }} onClick={() => onEntity('')}>Show the most mentioned</button>}
        <span style={{ marginLeft: 'auto' }}>Dashed: no longer true</span>
      </div>
      <div ref={box} style={{ overflow: 'hidden' }}>
        <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Knowledge graph" style={{ display: 'block' }}>
          {g.edges.map(e => {
            const p = pos[e.src], q = pos[e.dst]
            if (!p || !q) return null
            const ended = e.valid_until !== null
            return (
              <g key={e.id}>
                <line x1={p.x} y1={p.y} x2={q.x} y2={q.y} stroke={e.contested ? 'var(--warn)' : ended ? 'var(--mut2)' : 'var(--line2)'} strokeWidth={1.5} strokeDasharray={ended ? '4 4' : undefined} />
                <text x={(p.x + q.x) / 2} y={(p.y + q.y) / 2 - 4} textAnchor="middle" fontSize={11.5} fill="var(--mut)" style={{ paintOrder: 'stroke', stroke: 'var(--card)', strokeWidth: 4 }}>{e.rel}</text>
              </g>
            )
          })}
          {g.nodes.map(n => {
            const p = pos[n.id]
            if (!p) return null
            const r = Math.min(16, 7 + Math.sqrt(n.mentions) * 2)
            return (
              <g key={n.id} style={{ cursor: 'pointer' }} onClick={() => onEntity(n.id)}>
                <circle cx={p.x} cy={p.y} r={r} fill={TYPE_COLOUR[n.type] ?? 'var(--mut)'} stroke={n.id === g.center ? 'var(--ink)' : 'none'} strokeWidth={3} />
                <text x={p.x} y={p.y + r + 14} textAnchor="middle" fontSize={12.5} fontWeight={600} fill="var(--ink)" style={{ paintOrder: 'stroke', stroke: 'var(--card)', strokeWidth: 4 }}>
                  {n.name.length > 24 ? `${n.name.slice(0, 23)}…` : n.name}
                </text>
                <title>{`${n.name} (${n.type})`}</title>
              </g>
            )
          })}
        </svg>
      </div>
    </Card>
  )
  return (
    <div className="memory-split">
      {graph}
      {entity ? <EntityPanel key={entity} id={entity} onOpen={onEntity} onChanged={() => setReload(r => r + 1)} />
        : <Card><div style={hint}>Click an entity to see its relations, aliases and the memories about it.</div></Card>}
    </div>
  )
}
