import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Card } from '../../components/primitives'
import { fetchMemoryMap, type MemoryKind, type MemoryMap } from '../../lib/api'
import { KIND_LABEL, KINDS, KindBadge, hint } from './shared'

const KIND_COLOUR: Record<MemoryKind, string> = { preference: 'var(--acc)', fact: 'var(--mut)', howto: 'var(--ok)', lesson: 'var(--warn)' }

/** Every embedded memory placed by meaning (the first two principal
 * components of the vectors): related memories cluster and duplicates
 * overlap. Click a dot to open it. */
export function MapTab() {
  const [data, setData] = useState<MemoryMap | null>(null)
  const [error, setError] = useState('')
  const [hover, setHover] = useState<MemoryMap['points'][number] | null>(null)
  const [width, setWidth] = useState(800)
  const box = useRef<HTMLDivElement>(null)
  const navigate = useNavigate()
  useEffect(() => { fetchMemoryMap().then(setData).catch(e => setError(e instanceof Error ? e.message : 'Could not load')) }, [])
  useEffect(() => {
    const el = box.current
    if (!el) return
    const ro = new ResizeObserver(() => setWidth(el.clientWidth))
    ro.observe(el)
    return () => ro.disconnect()
  }, [data])

  if (!data) return <Card>{error ? <span role="alert" style={{ color: 'var(--err)' }}>{error}</span> : 'Loading…'}</Card>
  if (data.points.length < 2) {
    return <Card><div style={hint}>The map needs at least two memories with embeddings. Set an embedding endpoint in Settings → Memory, then use Re-embed memories.</div></Card>
  }
  const W = Math.max(280, width), H = Math.round(Math.min(480, Math.max(280, W * 0.55))), pad = 18
  const pos = (p: { x: number; y: number }) => [pad + p.x * (W - 2 * pad), pad + p.y * (H - 2 * pad)]
  const byId = Object.fromEntries(data.points.map(p => [p.id, p]))

  return (
    <Card large>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px 12px', alignItems: 'center', marginBottom: 8, ...hint, fontSize: 13 }}>
        Colour: {KINDS.map(k => <span key={k} style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}><span style={{ width: 10, height: 10, borderRadius: 5, background: KIND_COLOUR[k] }} />{KIND_LABEL[k]}</span>)}
        {data.without_vectors > 0 && <span style={{ marginLeft: 'auto' }}>{data.without_vectors} without a vector aren't shown.</span>}
      </div>
      <div ref={box} style={{ position: 'relative', overflow: 'hidden' }}>
        <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Map of ${data.points.length} memories`} style={{ display: 'block' }}>
          {data.likely_duplicates.map(([a, b]) => {
            if (!byId[a] || !byId[b]) return null
            const [x1, y1] = pos(byId[a]), [x2, y2] = pos(byId[b])
            return <line key={`${a}-${b}`} x1={x1} y1={y1} x2={x2} y2={y2} stroke="var(--err)" strokeDasharray="3 3" />
          })}
          {data.points.map(p => {
            const [x, y] = pos(p)
            return (
              <circle key={p.id} cx={x} cy={y} r={hover?.id === p.id ? 9 : 6} fill={KIND_COLOUR[p.kind]}
                fillOpacity={p.state === 'archived' ? 0.35 : 0.85} style={{ cursor: 'pointer' }}
                onMouseEnter={() => setHover(p)} onMouseLeave={() => setHover(null)}
                onClick={() => navigate(`/memory/${encodeURIComponent(p.id)}`)}>
                <title>{`${p.id}: ${p.hint}`}</title>
              </circle>
            )
          })}
        </svg>
      </div>
      <div style={{ minHeight: 24, marginTop: 6, fontSize: 13, color: 'var(--ink)', display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
        {hover ? <><KindBadge kind={hover.kind} /><b>{hover.id}</b> {hover.hint}</> : <span style={hint}>Each dot is a memory, placed by meaning. Dashed red lines join likely duplicates; the nightly tidy merges them. Click a dot to open it.</span>}
      </div>
    </Card>
  )
}
