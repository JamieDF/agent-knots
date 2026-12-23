import { forwardRef, type ReactNode } from 'react'

type Scale = 'narrow' | 'normal' | 'wide' | 'full'

// Each scale is a multiplier on the base --content-width CSS variable.
// Kept tight (±5%) so switching tabs doesn't jarringly resize — the
// Board gets a touch more room for its kanban columns, focused screens
// a touch less, but they're all visibly the same column. 'full' removes
// the cap entirely for the multi-column board view.
const SCALE_MULTIPLIER: Record<Scale, number> = {
  narrow: 0.95,
  normal: 1.0,
  wide: 1.08,
  full: 0, // 0 = no max-width cap, fills available space
}

interface Props {
  children: ReactNode
  scale?: Scale
  fill?: boolean
}

/** The dotted-grid "desk" background + page scaffold used by every
 * screen. Pages start at the left edge after a gutter, as in the design
 * lab, rather than sitting in a centred column. Width is driven by the --content-width CSS
 * variable (responsive + customizable) times a per-view scale factor.
 * Forwards a ref to the scrollable outer div so pages with in-page
 * navigation (Settings) can scroll-spy / scrollIntoView within it. */
const DeskLayout = forwardRef<HTMLDivElement, Props>(function DeskLayout({ children, scale = 'normal', fill = false }, ref) {
  const maxWidth = SCALE_MULTIPLIER[scale] === 0 ? 'none' : `calc(var(--content-width) * ${SCALE_MULTIPLIER[scale]})`
  return (
    <div
      ref={ref}
      style={{
        flex: 1,
        overflowY: 'auto',
        background: `
          radial-gradient(var(--dot) 1px, transparent 1px)
        `,
        backgroundSize: '22px 22px',
        backgroundColor: 'var(--bg)',
      }}
    >
      <div
        style={{
          maxWidth,
          padding: 'var(--page-pad-y) var(--page-pad-x) 60px',
          ...(fill ? { display: 'flex', flexDirection: 'column', height: '100%', boxSizing: 'border-box' } : {}),
        }}
      >
        {children}
      </div>
    </div>
  )
})

export default DeskLayout
