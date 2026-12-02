/** A thin bar with "a/b" beside it, as the lab draws step and criteria progress. */
function Progress({ done, total, width = 88 }: { done: number; total: number; width?: number }) {
  const pct = total ? Math.round((done / total) * 100) : 0
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, whiteSpace: 'nowrap' }}>
      <span aria-hidden="true" style={{ display: 'inline-block', width, height: 6, borderRadius: 3, background: 'var(--card2)', overflow: 'hidden', flex: 'none' }}>
        <span style={{ display: 'block', width: `${pct}%`, height: 6, background: 'var(--acc)' }} />
      </span>
      <span style={{ fontFamily: 'var(--font-mono)', fontSize: 11.5, color: 'var(--mut)' }}>{done}/{total}</span>
    </span>
  )
}

export default Progress
