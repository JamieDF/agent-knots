/** The lab's segmented control: a row of options, one chosen, used for
 * filters ("All 6 · Needs you 1 · Running 2"). Scrolls sideways when it
 * doesn't fit. */
function Seg<T extends string>({ options, value, onChange, label }: {
  options: { value: T; label: string }[]; value: T; onChange: (v: T) => void; label: string
}) {
  return (
    <div role="radiogroup" aria-label={label} className="ak-hscroll" style={{
      display: 'inline-flex', gap: 2, padding: 3, maxWidth: '100%',
      background: 'var(--card)', border: 'var(--bw) solid var(--line)', borderRadius: 'calc(var(--r-sm) + 2px)',
    }}>
      {options.map(o => {
        const on = o.value === value
        return (
          <button key={o.value} role="radio" aria-checked={on} onClick={() => onChange(o.value)} style={{
            // flex none: without it the buttons shrink below their labels on a
            // narrow screen and the labels run into each other, instead of
            // the row scrolling sideways.
            flex: 'none', minHeight: 44, minWidth: 44, padding: '0 12px', borderRadius: 'var(--r-sm)', whiteSpace: 'nowrap',
            fontSize: 13, fontWeight: on ? 600 : 500,
            background: on ? 'var(--card2)' : 'transparent', color: on ? 'var(--ink)' : 'var(--mut)',
            boxShadow: on ? 'var(--shadow)' : undefined,
          }}>{o.label}</button>
        )
      })}
    </div>
  )
}

export default Seg
