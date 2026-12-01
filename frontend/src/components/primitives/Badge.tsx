import type { ReactNode } from 'react'

export type Tone = 'ok' | 'acc' | 'warn' | 'err' | 'mut'

const TONES: Record<Tone, { fg: string; bg: string }> = {
  ok: { fg: 'var(--ok)', bg: 'var(--ok-soft)' },
  acc: { fg: 'var(--acc)', bg: 'var(--acc-soft)' },
  warn: { fg: 'var(--warn-ink)', bg: 'var(--warn-soft)' },
  err: { fg: 'var(--err)', bg: 'color-mix(in srgb, var(--err) 14%, var(--card))' },
  mut: { fg: 'var(--mut)', bg: 'var(--card2)' },
}

/** The design lab's badge: a small tinted label for states, models and
 * priorities. The glyph goes in the text ("● running", "▲ needs you")
 * so the state never rests on colour alone. */
function Badge({ tone = 'mut', children, title }: { tone?: Tone; children: ReactNode; title?: string }) {
  const t = TONES[tone]
  return (
    <span title={title} style={{
      display: 'inline-flex', alignItems: 'center', gap: 4, padding: '2px 8px', borderRadius: 'var(--r-sm)',
      background: t.bg, color: t.fg, fontSize: 11.5, fontWeight: 600, lineHeight: '18px', whiteSpace: 'nowrap',
    }}>{children}</span>
  )
}

export default Badge
