/** Status → color/glyph map covering draft · open · planned ·
 * in_progress · blocked · review · done · abandoned. Single source of
 * truth — don't hand-roll per-view status color dicts (Board.tsx and
 * TaskDetail.tsx used to each have their own, slightly inconsistent,
 * copy of this). */

export interface StatusStyle {
  color: string
  glyph: string
  label: string
}

export const STATUS_STYLES: Record<string, StatusStyle> = {
  draft: { color: 'var(--mut)', glyph: '○', label: 'Draft' },
  open: { color: 'var(--ink2)', glyph: '◌', label: 'Open' },
  planned: { color: 'var(--acc)', glyph: '◔', label: 'Planned' },
  in_progress: { color: 'var(--ok)', glyph: '●', label: 'In progress' },
  blocked: { color: 'var(--warn-ink)', glyph: '⚠', label: 'Blocked' },
  review: { color: 'var(--acc)', glyph: '◉', label: 'Review' },
  done: { color: 'var(--ok)', glyph: '✓', label: 'Done' },
  abandoned: { color: 'var(--mut)', glyph: '✕', label: 'Abandoned' },
}

export function statusStyle(status: string): StatusStyle {
  return STATUS_STYLES[status] ?? { color: 'var(--mut)', glyph: '○', label: status }
}

/** The design lab's badge for a task status: text (with a glyph where
 * the state needs attention) and a tone. */
export function statusBadge(status: string, waitingOnYou = false): [string, 'ok' | 'acc' | 'warn' | 'err' | 'mut'] {
  if (waitingOnYou) return ['▲ Waiting on you', 'warn']
  switch (status) {
    case 'open': return ['Open', 'acc']
    case 'planned': return ['Planned', 'acc']
    case 'in_progress': return ['In progress', 'acc']
    case 'blocked': return ['▲ Blocked', 'warn']
    case 'review': return ['Review', 'warn']
    case 'done': return ['✓ Done', 'ok']
    case 'abandoned': return ['Abandoned', 'mut']
    case 'draft': return ['Draft', 'mut']
    default: return [statusStyle(status).label, 'mut']
  }
}

/** Priority as a badge: high and urgent get the warning tone and a ▲. */
export function priorityBadge(priority: string): [string, 'warn' | 'mut'] {
  const label = priority ? priority[0].toUpperCase() + priority.slice(1) : 'Medium'
  return priority === 'high' || priority === 'urgent' ? [`▲ ${label}`, 'warn'] : [label, 'mut']
}
