/** A unified diff, minus git's header lines: added lines green, removed
 * red, hunk headers quiet. Shared by Review and the agent page's Diff tab. */
function DiffView({ text }: { text?: string }) {
  if (text === undefined) return <div style={{ fontSize: 12.5, color: 'var(--mut)' }}>Loading the diff…</div>
  const lines = text.replace(/\n+$/, '').split('\n').filter(l => !/^(diff --git|index |--- |\+\+\+ |(new|deleted) file mode |old mode |new mode |similarity index |rename (from|to) )/.test(l))
  return (
    <div style={{ border: '1px solid var(--line)', borderRadius: 'var(--r-sm)', overflow: 'auto', fontFamily: 'var(--font-mono)', fontSize: 12, lineHeight: 1.7 }}>
      {lines.map((l, i) => {
        const kind = l.startsWith('@@') ? 'h' : l[0] === '+' ? '+' : l[0] === '-' ? '-' : ' '
        const bg = kind === '+' ? 'var(--ok-soft)' : kind === '-' ? 'color-mix(in srgb, var(--err) 12%, var(--card))' : kind === 'h' ? 'var(--card2)' : 'var(--card)'
        return (
          <div key={i} style={{ display: 'flex', background: bg, minWidth: 'fit-content' }}>
            <span aria-hidden="true" style={{ width: 24, flex: 'none', textAlign: 'center', color: 'var(--mut)' }}>{kind === 'h' ? '' : kind}</span>
            <span style={{ whiteSpace: 'pre', color: kind === 'h' ? 'var(--mut)' : 'var(--ink)', paddingRight: 12 }}>{kind === 'h' ? l : l.slice(1) || ' '}</span>
          </div>
        )
      })}
    </div>
  )
}

export default DiffView
